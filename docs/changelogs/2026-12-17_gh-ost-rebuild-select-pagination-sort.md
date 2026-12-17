# 碎片回收选表页：分页（每页 50 张）+ 四列可排序

> 日期：2026-12-17
> 类型：feat（列表能力增强）；同时修正一个 8/25 遗留的排序口径缺陷
> 影响模块：`sql/extensions/ddl_gh_ost/views.py`（`rebuild_list`）、`sql/extensions/ddl_gh_ost/templates/ddl_gh_ost/rebuild_select.html`
> 关联：`docs/changelogs/2026-08-25_v0405-rebuild-select-mockup.html`（8/25 改碎片率算法 + 改展示列口径的那次页面改动）

---

## 1. 症状

选表页 `/gh_ost/rebuild/select/` 第 2 步「Top 碎片表」：

- 200 张表**一次性全部铺开**渲染成 200 行，页面很长；看不到「一共多少张」「现在看的是第几张」，
  想找某张表只能靠浏览器 Ctrl+F；
- 四列（库.表 / DATA_FREE / 总大小 / 碎片率）都是**死列**，表头点不动，没有排序；
- 卡片标题写死「按 DATA_FREE 倒序」，但**实际排序用的数跟展示列展示的数不是同一个**
  （详见 §2.2）—— 也就是说，即便把排序加上去，页面顺序也会和箭头方向对不上。

## 2. 根因

### 2.1 功能缺

- 后端 `rebuild_list` 的 SQL 是固定串：`ORDER BY t.DATA_FREE DESC LIMIT 200`，
  不接受任何排序参数；
- 前端 `renderTables()` 把 `state.filtered` **全量**渲染成 `<tr>`，没有任何分页概念。

### 2.2 排序键与展示列不同口径（8/25 遗留缺陷）

8/25 那次把展示列的「DATA_FREE」改成了**真实可清理空间**：

```
真实 free = ibd_size - DATA_LENGTH - INDEX_LENGTH      (ibd_size 来自 INNODB_TABLESPACES.FILE_SIZE)
```

但 SQL 里的 `ORDER BY` 仍然是 8/25 之前的 `t.DATA_FREE` —— 那是
`INFORMATION_SCHEMA.TABLES` 的原始字段，取值是 tablespace **预分配痕迹**
（实测取值常是 4194304 / 5242880 这类 4MB / 5MB 整数倍），跟真实 free **不是同一个数**
（时大时小）。

134 dev 实测（instance id=1，323 张 InnoDB BASE TABLE）：

| 口径 | TOP200 成员重合度 |
|---|---|
| 原始 `t.DATA_FREE` vs 真实 free | **163 / 200 张相同** |
| 原始 `t.DATA_FREE` vs 总大小 | 118 / 200 张相同 |
| 真实 free vs 总大小 | 138 / 200 张相同 |

具体到两张表：

- `archery_prod.django_q_task` —— 真实 free **18.62MB**（全库最大），但原始字段只报 4194304，
  在原排序里**排第 11 位**；
- `archery_prod.workflow_audit` —— 原始字段报 5242880（5.00MB）空闲，
  而真实 free 是 8.94MB、整张表总大小只有 0.06MB。

⇒ **排序键与展示列口径不一致**是「给这几列加排序」的**前置条件**：
不先统一口径，排序做出来是「顺序和箭头方向对不上」的半残功能。
本次一并把这个口径统一掉。

## 3. 判据与动作

| 场景 | 改前 | 改后 |
|---|---|---|
| 列表长度 | 200 行一屏铺开 | 每页 50 张，4 页 + 页码条 |
| 点表头 | 无反应 | 换列 / 同列切方向，后端重排 |
| 翻页 | —— | 前端切片，**不发新请求** |
| 换排序时的筛选条件 | —— | **保留**（不重置） |
| 换排序 / 改筛选后的页码 | —— | 回到第 1 页 |
| 展示列与排序键 | 不同口径（两个数） | 同一口径（一个数） |

## 4. 修法

### 4.1 后端（`views.py::rebuild_list`）

**排序参数走白名单**，绝不把用户输入拼进 SQL：

| 参数 | 取值 | 默认 | 非法值 |
|---|---|---|---|
| `?sort_by=` | `data_free` / `size` / `pct` / `table` | `data_free` | 回落默认 |
| `?sort_dir=` | `asc` / `desc` | `desc` | 回落默认 |

**ORDER BY 表达式与展示列同源**：

- `data_free` = `GREATEST(COALESCE(its.FILE_SIZE, DATA_LENGTH+INDEX_LENGTH) - DATA_LENGTH - INDEX_LENGTH, 0)`
- `size` = `(DATA_LENGTH + INDEX_LENGTH)`
- `pct` = 真实 free / `NULLIF(ibd_size, 0)` * 100
- `table` = `TABLE_SCHEMA, TABLE_NAME`（两列同方向）

**非 `table` 排序追加 `t.TABLE_SCHEMA ASC, t.TABLE_NAME ASC` 兜底** ⇒ 排序键并列时顺序稳定，
前端分页不会出现重复行或漏行。

响应回显 `sort_by` / `sort_dir`（前端与后端对得上，便于排障）。

### 4.2 前端（`rebuild_select.html`）

- `state` 扩展 `sortBy` / `sortDir` / `page` / `pageSize: 50`；
- 新增 `SORT_COLUMNS`（`table` 默认 `asc`，其余默认 `desc` —— 数值大的更该先看）；
- `loadTables(opts)`：带排序参数；`opts.resetFilter === false` 时**保留**筛选条件
  （重置筛选只在换 instance 时做）；
- `applyFilter()`：筛选变化 ⇒ `state.page = 1`；info 行文案与卡片标题里的排序说明随当前排序变；
- `renderTables()`：按 `pageSize` 切片渲染当前页；可排序表头（FA 4.6.3 的
  `fa-sort` / `fa-sort-asc` / `fa-sort-desc`，当前列高亮）；表尾分页控件；
- `renderPager()`：上一页 / 下一页 + 页码（首页、末页、当前页 ±2，中间省略号）+
  「共 N 张 / M 页，每页 50 张」「当前第 p 页（第 x-y 张）」；
  不足一页时显示「共 N 张（不足一页，不分页）」；
- `onSortClick(key)`：同列切换升降序，换列用该列默认方向；换排序 ⇒ 后端重拉（保留筛选）+ 回第 1 页；
- `populateDbFilter()`：**保留当前选中的库** —— 换排序后 TOP200 变了，db 列表也会变，
  选中的库即使不在新 TOP200 里也补一个 option 进去；
- 「全选」**语义不变**（选中全部筛选结果，不限当前页），只加 tooltip 说明。

### 4.3 为什么排序在后端、分页在前端

排序是**全库 TOP200 语义**：按「总大小」排，必须给出**全库**按总大小最大的 200 张，
而不是在「DATA_FREE 最高的 200 张」里再排一次 —— 后者会漏掉大但碎片少的表。
分页只是这 200 条内的切片，所以放前端（切页零请求），且与页面既有的前端筛选器架构一致。

## 5. 验证

### 5.1 A/B 对照（同一张页面，只换后端的 ORDER BY）

134 dev 上把改前的 `views.py`（git HEAD 版本）部署上去、**保留新模板**、重启，
用同一个浏览器脚本读**页面展示出来的 DATA_FREE 列**：

| | 改前（原始 `t.DATA_FREE`） | 改后（真实 free） |
|---|---|---|
| 展示列前 5 个值 | 10.39, 8.94, 9.72, 8.31, 8.41 | 18.62, 10.39, 9.72, 8.94, 8.44 |
| 倒序违例次数（首 50 行） | **9** | **0** |
| 全库最大真实 free（18.62MB）排第几 | **第 11 位** | **第 1 位** |
| 页面第 1 行 | 10.39MB | 18.62MB |

⇒ 改前「点表头排序」确实会做成半残功能（顺序与箭头对不上）；改后口径统一。
A/B 跑完立刻把新 `views.py` 部署回去（md5 双向 MATCH），并复跑 §5.3 全量 E2E 确认恢复。

### 5.2 后端真 HTTP（`scripts/_probe_134_rebuild_sort_http.py`）

真 `requests` 打运行中的 gunicorn（`Client().force_login()` 造真 session）：

- 默认回显 `sort_by=data_free` / `sort_dir=desc`，200 张，展示的 DATA_FREE 确实倒序；
- `data_free` / `size` / `pct` 的 asc、desc 都**严格**对应展示列单调；
- `table` 升 / 降序库.表 单调；
- 注入类参数全被白名单挡掉（`data_free; DROP TABLE x` → `data_free`；
  `DATA_FREE` → `data_free`；`1 OR 1=1` → `data_free`；
  `sort_dir=desc; DROP TABLE x` → `desc`；非法 `sort_dir` → `desc`）；
- 缺 `instance_id` → 400；instance 不存在 → 404；
- 排序稳定性：同一排序键连查两次，200 张顺序逐项一致。

### 5.3 浏览器 UI E2E（真 Chrome）

用 `puppeteer-core` 驱动本机 Chrome，带服务端造的 session cookie 打**真实 gunicorn**，
点真实表头 / 真实分页按钮 —— **59 项断言全部通过，0 失败**：

- 首屏 50 行、`state.pageSize = 50`、后端一次返 200 张；
- 分页条「共 200 张 / 4 页，每页 50 张」「当前第 1 页（第 1-50 张）」，第 2 / 4 页文案与行数正确，
  当前页按钮高亮；
- **翻页与跳页码都不再发 `/gh_ost/rebuild/list/` 请求**（前端切片，实测 0 次）；
- 四列排序：换列 / 同列切方向、请求参数、表头箭头（`fa-sort` / `fa-sort-asc` / `fa-sort-desc`）、
  高亮态、卡片标题文案，逐项核对；
- **排序结果第一行 = 全库最大值**（DATA_FREE 18.62MB / 总大小 189.38MB / 碎片率 99.3%），
  证明是全库 TOP200 语义而不是在旧 TOP200 里再排；
- 换排序后筛选框内容保留、`state.page` 回到 1、分页条回到第 1 页；
- 筛空 → 「无匹配表」提示；勾选跨页保留、「清空」归零；
- 无未捕获 JS 异常（`pageerror` 为空）；无本次改动相关的 `console.error`
  （唯一一条是 134 dev 的 nginx 统一加 `Cross-Origin-Opener-Policy` 头、
  `http://172.20.2.134` 不是 trustworthy origin 被 Chrome 忽略 —— **既有基线噪声**，
  `docs/changelogs/2026-08-10_dev-sync-static-fix.md` 已记录，与本次改动无关）。

### 5.4 134 dev 部署核验

| 文件 | md5（本地 == 线上） |
|---|---|
| `sql/extensions/ddl_gh_ost/views.py` | `07b80c5f1aeeb9ed7560194a2606586c` |
| `.../templates/ddl_gh_ost/rebuild_select.html` | `db0de869f3de4e5fed50f7282672c4a6` |

`systemctl restart archery-prod-gunicorn` 后：两个服务 `active`、journal 报错 **0**、
`/login/` 200、`/gh_ost/rebuild/select/` 302（未登录跳登录，正确）。
E2E 用的临时 superuser **验完即删**，库里无残留。

## 6. 影响面与边界

- 只影响碎片回收**选表页**的列表渲染与 `/gh_ost/rebuild/list/` 的排序；
- **不改**回收逻辑、不改 gh-ost 执行、不改数据模型、不改 migration；
- 排序参数的默认行为等价于改前（`data_free` + `desc`），**不传参数的调用方行为不变**；
- 换排序会**重新拉一次**列表（排序在后端），这是「全库 TOP200 语义」的必然代价；
- 翻页**不发请求**，只是前端在这 200 条里切片。

## 7. 遗留

- 「全选」仍是「选中全部筛选结果（不限当前页）」，跨页勾选在翻页后保持 —— 行为未变，
  但**用户看不到跨页已勾了哪些**（只有底部「已选 N 张表」计数）。本次未改。
- 排序参数目前是 GET query，没做「排序 + 分页」的 URL 状态持久化（刷新页面回到第 1 页）。
  本次未改。
- 浏览器 E2E 用的是 Node + `puppeteer-core`（本机 Chrome）。**这套 harness 刻意不入库** ——
  本项目是 Python / Django 技术栈，为一次页面验证引入 npm 工具链不合适；
  入库的是 Python 侧的探针（`scripts/_probe_134_rebuild_sort.py`、
  `scripts/_probe_134_rebuild_sort_http.py`、`scripts/_probe_134_e2e_session.py`、
  `scripts/_probe_134_e2e_session_cleanup.py`、
  `scripts/_patch_rebuild_sort.py`、`scripts/_patch_rebuild_sort_wording.py`、
  `scripts/_patch_rebuild_sort_wording2.py`、`scripts/_extract_head_file.py`）。

## 8. 110 prod 上线记录

> 授权：产品负责人**当轮**在对话里明确指示「推110prod」（2026-12-17）。
> 目标：`/dbdata/archery_v114_c9236a0`（Django 4.2.30 / Python 3.9.10 / MySQL 5.7.44）。
> 发布时刻：**2026-12-17 16:20:47**（gunicorn 4 worker 重启）。

### 8.1 发布过程中撞出来的 prod 专属既有故障

写死的 `INFORMATION_SCHEMA.INNODB_TABLESPACES`（8/25 引入）在**不暴露这张表**的目标 MySQL 上
会报 1109 —— prod 本机那个聚合实现的 MySQL 就是这种（不是本次排序改动引入的）。

影响面按 prod 访问日志实测：近 7 天 `/gh_ost/rebuild/list/` 共 22 次调用
（instance 5 → 200 ×21，instance 1 → 302 ×1），**零 500** ⇒ prod 上实际在用的实例
一直是好的，本批发布**没有修复一个「prod 整体坏」的故障**。

本批发布**顺带把 SQL 改成不依赖具体实现**（运行时探测表空间表名），两种实现都能跑，
行为只增不减。详见
`docs/changelogs/2026-12-17_gh-ost-rebuild-list-tablespace-compat.md`。

### 8.2 发布内容与核验

| 文件 | 发布前线上 md5 | 发布后线上 md5（= 本地） |
|---|---|---|
| `sql/extensions/ddl_gh_ost/views.py` | `99e0773b1712f8664b5d3ade8d11653c` | `dbfb2cf3ef72b2a89226d5ea6e61d121` |
| `.../templates/ddl_gh_ost/rebuild_select.html` | `ff3f25cc1f2810b54eb379269909c1fd` | `db0de869f3de4e5fed50f7282672c4a6` |

属主 `archery:archery`、权限 664。备份锚点（回滚 = 拷回原位 + 重启两个服务）：

```
/dbdata/archery_v114_c9236a0/_bak_rebuild_sort_20261217/sql/extensions/ddl_gh_ost/…
```

暂存区：`/dbdata/archery_v114_c9236a0/_stage_rebuild_sort_20261217/`

### 8.3 prod 上的验证（零写入，不改任何业务数据）

- 发布前预检 **25 项断言全过**（MySQL 落点 = prod 本机 Archery 元数据库，
  monkeypatch 掉 `_get_creds` 改写落点，见兼容修复的 changelog）；
- 模板在 prod 的 Django 4.2.30 上**真渲染**成功（55095 字符，含全部新 UI 元素）；
- `py_compile`（Python 3.9.10）+ `manage.py check` 均通过；
- 重启后：两个服务 `active`、journal 报错 **0**；
  `/login/` 200、`/gh_ost/rebuild/select/` 302、`/gh_ost/rebuild/list/` 302
  （未登录跳登录，正确）。

### 8.4 ⚠ 本次功能在 prod 上引发过一个回归（已修，第二次发布）

16:20:47 这批发布上线后，**真实用户当场撞出**碎片回收列表在 prod instance 5 上 500：

```
pymysql.err.InternalError: (1690, "BIGINT UNSIGNED value is out of range in '(coalesce(its.FILE_SIZE, ...")
```

根因是**本次排序改动本身**：把「真实 free = ibd − DATA_LENGTH − INDEX_LENGTH」的减法
从 Python 侧搬进 SQL 的 ORDER BY，而这三个列都是 `BIGINT UNSIGNED`，
遇到 `FILE_SIZE < DATA_LENGTH + INDEX_LENGTH` 的表就无符号下溢报错。
（instance 5 上正好有 2 张这样的表；dev 与 prod 本机各 0 张 ⇒ 两边都测不出来。）

修法：参与减法的列一律 `CAST(... AS SIGNED)`，由 `GREATEST(..., 0)` 夹负数，
与 Python 侧 `max(0, ...)` 同义。

**第二次发布：2026-12-17 16:31:54**，`views.py` md5
`dbfb2cf3ef72b2a89226d5ea6e61d121` → `177e4ae4893328679dd8f431e73bd482`
（模板未变，仍是 `db0de869f3de4e5fed50f7282672c4a6`）。

在**真正失败的那个实例**上做了 A/B：改前表达式复现 1690、该实例实测有 2 个下溢样本、
修复后视图真实路径四种排序全部 HTTP 200 且严格单调、视图真实 SQL 里已无无符号减法。

完整记录见 `docs/changelogs/2026-12-17_gh-ost-rebuild-list-unsigned-underflow-1690.md`。

### 8.5 未做的事（按红线）

- **未在 prod 建任何账号 / 写 session**；
- **未读取任何业务数据**：A/B 验证只在 instance 5 的 MySQL 上 SELECT
  `INFORMATION_SCHEMA` 的**元数据**（`FILE_SIZE` / `DATA_LENGTH` / `INDEX_LENGTH`），
  不 SELECT 业务表、不 INSERT/UPDATE/DELETE/DDL；
- **未触发任何回收任务**，未改任何 task / instance / 用户数据；
- **未删任何库表**。
