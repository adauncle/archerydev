# 会话管理「事务信息」tab 补齐列排序

- 日期：2026-10-30
- 模块：`sql`（上游会话管理 / db_diagnostic 前端）
- 关联：`docs/changelogs/2026-10-30_db-diagnostic-trx-batch-kill.md`（第三轮：批量终止会话）
- 状态：**已完成**（134 dev 真跑 + 浏览器验收 + 全仓回归全过）
- 改动范围：**纯前端**（`sql/templates/dbdiagnostic.html`），后端零改动

---

## 1. 需求

产品负责人提出：「事务已持续和当前语句耗时(秒)增加一个排序。和进程状态保持一致」。

现场截图确认：「事务信息」tab 的表头点不动 —— 点「事务已持续(秒)」和「当前语句耗时(秒)」
都没有任何排序反应；而隔壁「进程状态」tab 的列是可以点表头排序的。

## 2. 根因：表格级 `sortable: false` 是总开关，把列级声明全部废掉了

### 2.1 源码依据（本仓库 bootstrap-table 1.22.4）

表头渲染时给 `.th-inner` 加 `sortable` 样式类的条件：

```js
// common/static/bootstrap-table/js/bootstrap-table.min.js  initHeader
s.push(sprintf('<div class="th-inner %s">',
    e.options.sortable && t.sortable
        ? "sortable sortable-center both"
        : ""));
```

点击表头触发排序的条件（同一个文件，initHeader 末尾）：

```js
this.$container.off("click", ".th-inner").on("click", ".th-inner", function (i) {
    var n = t(i.currentTarget);
    if (e.options.detailView && !n.parent().hasClass("bs-checkbox") && ...) return !1;
    e.options.sortable && n.parent().data().sortable && e.onSort(i)
})
```

→ **必须「表格级 `sortable`」与「列级 `sortable`」同时为真，表头才可排序。**
两者是「与」关系，不是「或」。

### 2.2 「事务信息」tab 的实际状态

表格级（`get_trx_list()`）：

```js
sortable: false,                     // ← 总开关关着
```

列级却已经有 5 列声明了 `sortable: true`：

| 列 | field | 行号 |
|----|-------|------|
| 事务已持续(秒) | `trx_duration` | 682 |
| 事务状态 | `trx_state` | 686 |
| 事务开始时间 | `trx_started` | 706 |
| 连接已持续(秒) | `thread_time` | 731 |
| 当前语句耗时(秒) | `timer_wait_sec` | 735 |

→ **这 5 列的列级声明全部是死代码**：表格级总开关一关，列级写了也没用。
这正是「点了没反应」的原因。

### 2.3 「进程状态」tab 的做法（作为对齐基准）

表格级：

```js
sortable: true,                     // 总开关开
sortOrder: "desc",                  // 默认排序方向
sortName: 'time',                   // 默认排序列
```

列级在 `common/static/dbdiagnostic/js/db_info.js` 里**逐列显式声明**：

```js
{ title: '', field: 'checkbox', checkbox: true },        // 勾选框列：未声明 sortable
{ title: 'PId', field: 'pid', sortable: true },
{ title: '阻塞PID', field: 'block_pids', sortable: false }, // ← 唯一显式关掉的
{ title: '数据库', field: 'datname', sortable: true },
...
```

→ **「总开关 + 逐列显式声明」= 本轮要对齐的目标形态。**

### 2.4 顺带查清的两个坑

1. **勾选框列必须显式 `sortable: false`**
   源码里 checkbox 列的 th 会带 `bs-checkbox` class，且它的 `.th-inner` 里装的是「全选」控件。
   点击处理函数对 `bs-checkbox` 的 th **不走提前返回**，会继续往下走到 `onSort` 分支。
   → 若列级 `sortable` 为真，点一下「全选」框会顺带触发一次排序，界面会莫名其妙地跳一下。
   上游进程状态的勾选框列没声明 `sortable`，靠的是「列级默认 false」兜住；
   本轮显式写 `false`，不依赖默认值，更稳。

2. **数值列排序走的是数值比较，不是字典序**
   ```js
   sort: function (t, e, i, n, o, r) {
       ...
       if (this.isNumeric(t) && this.isNumeric(e))
           return (t = parseFloat(t)) < (e = parseFloat(e)) ? -1 * i : t > e ? i : 0;
       ...
       return t === e ? 0 : (..., t.localeCompare(e))
   }
   ```
   `isNumeric` = `!isNaN(parseFloat(t)) && isFinite(t)`。
   → 两行都有值时按数值比；**只要有一行是空/null，就会退回 `localeCompare` 字典序**。
   这就是上一轮把 `TIMER_WAIT / 1e12` 强制 `_to_float()` 的价值所在：
   它保证「当前语句耗时」是 number 而不是字符串，排序不会退化成字典序。

## 3. 改动方案

### 3.1 表格级：对齐「进程状态」

```js
sortable: true,                     // 总开关开（与进程状态一致）
sortName: 'trx_duration',           // 默认排序列：事务已持续（与后端 ORDER BY trx_duration DESC 一致）
sortOrder: 'desc',                  // 默认降序
```

### 3.2 列级：逐列显式声明

| 列 | sortable | 说明 |
|----|----------|------|
| 勾选框 | **false** | 点全选框不能触发排序 |
| 事务已持续(秒) | true | ★需求点名 |
| 当前语句耗时(秒) | true | ★需求点名 |
| 事务状态 / 事务开始时间 / 线程ID / user / host / db / 连接状态 / 连接已持续(秒) | true | DBA 常用维度 |
| 操作状态 / 事务权重 / 并发票数 / 事件类型 / 扫描行数 / OS线程号 / 锁定的表数 / 锁定的行数 / 修改的行数 / 隔离级别 | true | 数值或短枚举，排了有意义 |
| kill 命令 / 语句明细 / 事务当前语句 / 完整SQL | false | 长文本或派生列，排了没意义 |
| 只读事务 | false | 只有是/否两个值 |

### 3.3 提示条不能再写死排序方式

原提示条里写死了「按「事务已持续时长」降序」。一旦用户点了别的列排序，**这句话就成了假话**。

改法：把排序状态提到变量里，提示条按当前实际排序渲染：

```js
var ddTrxSortField = 'trx_duration';   // 当前排序列（与表格默认一致）
var ddTrxSortOrder = 'desc';           // 当前排序方向
var ddTrxSortLabels = { trx_duration: '事务已持续时长', timer_wait_sec: '当前语句耗时', ... };
```

并监听 bootstrap-table 的 `sort` 事件更新这两个变量后重画提示条：

```js
onSort: function (name, order) {
    ddTrxSortField = name;
    ddTrxSortOrder = order;
    render_trx_tip();
}
```

（源码依据：`trigger` 的实现是
`(n = this.options)[e.EVENTS[r]].apply(n, [].concat(s, [this]))`，
`EVENTS` 里 `"sort.bs.table": "onSort"` → 回调入参是 `(name, order, table)`。）

### 3.4 提示条渲染抽成独立函数

原来提示条的内容全写在 `responseHandler` 里，排序变化时无法单独重画。
抽成 `render_trx_tip()`，由 `responseHandler` 和 `onSort` 共用，
口径信息（min_duration / limit / 总数 / warning）存到变量里。

## 4. 验证证据

### 4.1 现场设计：两个排序维度**故意相反**

只造「顺序一致」的现场没用 —— 那样光看表格分不清是哪一列在排序。
所以 134 dev 上造了三个事务，让「事务年龄」与「语句耗时」顺序完全相反：

| 事务 | 创建时刻 | 事务已持续 | 当前语句耗时 | 连接状态 |
|------|----------|------------|--------------|----------|
| S1 | 最先 | 最长 | ~0（空闲） | Sleep |
| S2 | 中间 | 中等 | ~8 秒 | Sleep |
| S3 | 最后 | 最短 | ~25 秒 | Sleep |

实测落地的数据（`INNODB_TRX` 真实行）：

```
tid=55293  dur=161  timer_wait_sec=0.0002
tid=55294  dur=157  timer_wait_sec=8.0002
tid=55295  dur=153  timer_wait_sec=25.0003
```

→ 按「事务已持续」降序 = 55293, 55294, 55295
→ 按「当前语句耗时」降序 = 55295, 55294, 55293
**两个顺序相反**，因此可以证明两列各自独立生效。

现场脚本：`scripts/dev_verify/_dd_sort_scene.py`（可复用）

### 4.2 单测（新增 13 项，共 77 项全绿）

`tests/test_db_diagnostic_display.py` 新增 `TestTrxColumnSort` **13 项**（64 → 77）：

- 表级 `sortable: true` 已打开，且表格选项区里不再有 `sortable: false`
- `sortName: 'trx_duration'` + `sortOrder: 'desc'` 与后端 ORDER BY 一致
- `sortEmptyLast: true`（空值排最后）
- 勾选框列显式 `sortable: false`
- 需求点名的两列（`trx_duration` / `timer_wait_sec`）列级 `sortable: true`
- 常用维度列均可排序
- 长文本 / 派生列显式 `sortable: false`
- 提示条不再写死「按「事务已持续时长」降序」
- `onSort` 回调存在且更新排序状态
- 提示条渲染由 `render_trx_tip()` 统一负责
- 「进程状态」确实是本次对齐的基准形态

### 4.3 全仓回归

```
422 passed, 7 failed in 120.46s
```

- 7 个 failed 是**钉钉 OA 线既有夹具 bug**（FK 1452），与本轮无关，基线同样这 7 个
- 通过数从上一轮的 409 → **422，正好 +13 = 本轮新增的 13 项单测** → 没有带坏任何既有测试

### 4.4 134 dev 浏览器验收（全过）

| 检查项 | 结果 |
|--------|------|
| 「事务已持续(秒)」表头 | `<div class="th-inner sortable both desc">` —— **修复前只有 `th-inner`**（没有 sortable，所以点了没反应） |
| 「当前语句耗时(秒)」表头 | `<div class="th-inner sortable both">` ✓ |
| 勾选框列表头 | `<div class="th-inner ">` —— **没有 sortable，点全选框不会误触发排序** ✓ |
| 初始顺序 | 事务已持续降序：161 / 157 / 153 ✓ |
| 点「当前语句耗时(秒)」 | 切升序 → 再点切降序；降序后顺序变成 **153(25.0003) / 157(8.0002) / 161(0.0002)** —— **与年龄序完全相反** ✓ |
| 提示条 | 初始「当前按「事务已持续时长」降序（点表头可切换）」→ 切列后自动变「当前按「当前语句耗时」降序（点表头可切换）」 ✓ |
| 点勾选框表头 | 排序列 class 仍是 `sortable both asc`，**排序状态纹丝不动** ✓ |
| 表头箭头 | 当前排序列显示 ▲/▼ 方向箭头，其余可排列列显示 ⇅ —— 与「进程状态」观感一致 ✓ |
| 数值排序 | 25.0003 > 8.0002 > 0.0002 —— **数值序，不是字典序** ✓ |
| 浏览器 console | **0 error / 0 warning** ✓ |

### 4.5 现场清理（零残留）

```
INNODB_TRX rows      : 0
data_lock_waits      : 0
ddtest schema exists : ()
临时 MySQL 账号       : 0
一次性 Cookie 桥      : 已停，端口 9099 已释放
archery-prod-gunicorn : active
archery-prod-qcluster : active
gunicorn http        : 200
```

## 5. 影响面与风险

- **后端零改动**，纯前端排序
- 默认排序不变（仍是「事务已持续」降序，与后端 `ORDER BY trx_duration DESC` 一致），
  只是把排序能力从「没有」变成「有」，默认视图观感不变
- 排序是**客户端**排序（`sidePagination: "client"`），事务条数上限 500 条，量级完全没问题
- 开启排序后，「事务状态」列的 LOCK WAIT 红色标签仍然正常显示
  （排序取的是行对象的**原始值**，不是 formatter 的 HTML 输出，两者互不影响）
- 点击新列首次是**升序**、再点是降序 —— 与「进程状态」完全一致（同一个 bootstrap-table 行为）
- `sortEmptyLast: true`：读不到 performance_schema 的实例（生产上 AI 实例当前就是）
  「当前语句耗时」为空，这些行会排到最后而不是霸占榜首

## 6. 发布状态

- **134 dev**：已部署并验证通过
- **110 prod**：已于 2026-10-30 22:11 发布，发布记录见 §7

---

## 7. 110 prod 发布记录（2026-10-30 22:11）

产品负责人明确点头后执行。发布范围**仅 1 个文件**，不含 Phase 1~3 的 RaccoonX 本体。

### 7.1 发布范围

| 文件 | 变更 |
|------|------|
| `sql/templates/dbdiagnostic.html` | +136 / -43 行：表格级 `sortable: true` + `sortName` / `sortOrder` / `sortEmptyLast`；逐列显式 `sortable`；提示条改为跟随实际排序渲染 |

**后端零改动**（`sql/engines/mysql.py`、`sql/db_diagnostic.py` 一行未动），
**静态文件一行未动**（不需要 collectstatic），
**qcluster 未重启**（本次不含异步任务改动）。

### 7.2 发布前基线核对（110 prod 非 git 仓库，必做）

```
sql/engines/mysql.py               IDENTICAL  (prod=64704 bytes  repo=64704 bytes)
sql/db_diagnostic.py                IDENTICAL  (prod=13815 bytes  repo=13815 bytes)
sql/templates/dbdiagnostic.html     IDENTICAL  (prod=70115 bytes  repo=70115 bytes)
```

（对比基准 = 仓库 `HEAD~1`，即上一轮已发布到生产的那一版。三项全一致 → 可安全整文件覆盖。）

### 7.3 备份

`/backup/trxsort_20261030/dbdiagnostic.html.bak`
（md5 `ff9b80f0`，即发布前那一版）
上一轮的 `/backup/trxkill_20261030/`、`/backup/trx_align_20261030/` 仍在位，三级回滚保险都在。

### 7.4 上传与校验

```
local  md5 = 01894e235b91674a49b31d46a97717fb
remote md5 = 01894e235b91674a49b31d46a97717fb
MD5 MATCH
```

与 134 dev 上验证过的文件是**同一份**（同一 md5）。

### 7.5 重启前预检

| 检查项 | 结果 |
|--------|------|
| 文件属主 / 权限 | `archery:archery` / `666` —— scp 覆盖后完整保留 ✓ |
| `manage.py check` | `System check identified no issues (0 silenced)` ✓ |
| 模板编译 | `get_template('dbdiagnostic.html')` OK + `engines['django'].from_string()` OK ✓ |
| 锚点命中 | **38 / 38 全 HIT**（本轮新增 13 个 + 前几轮 25 个） ✓ |
| 根因残留 | 表级 `sortable: false` 已清除；提示条写死的排序文案已清除 ✓ |
| JS 语法 | 生产机没有 node → 对**同一 md5 的本地文件**跑 `node --check` → **语法 OK** ✓ |

> 预检第一版把「提示条写死排序文案」判成残留，排查后确认是**注释里引用了旧文案**
> （改动说明），活代码里没有 —— 预检脚本改成「去掉整行注释后再查」后转绿。
> 与单测那边遇到的是同一类误报。

### 7.6 重启

`systemctl restart archery-v114-gunicorn`
→ master PID `4828`，4 个新 worker（`4836/4837/4838/4841`），9123 监听正常；
`qcluster` 保持运行未重启；`/login/` 200。

### 7.7 发布后只读验证

用 Django test client 以 superuser 身份发真实请求（**全程只读**，
不调用 `kill_session`，不造事务、不造锁等待、不建账号建表）：

- `GET /dbdiagnostic/` → **200**，服务端渲染出的 HTML 里 **23 / 23 个锚点全 HIT**
  （排序相关的 12 个 + 上一轮批量终止的 5 个 + 更早几轮的 6 个）
- **根因残留复查**：表级 `sortable: false` 与写死的排序文案，在渲染结果里都已清除 ✓
- 端点路由核对：5 个端点全部 resolve 成功
- 逐实例拉事务列表（**用 POST** —— 视图读的是 `request.POST`，用 GET 会拿到
  误导性的 status=1）：
  - **15 / 17 status=0**
  - #12 redis、#15 clickhouse → status=1「暂时不支持…类型数据库的长事务查询」—— 预期降级
  - **所有实例的 `trx_duration` / `timer_wait_sec` / `trx_mysql_thread_id` 类型都是
    int / float，不是字符串** → 前端排序会走数值比较而不是字典序 ✓

### 7.8 日志核查

重启后（22:11 起）：

```
Internal Server Error 次数: 0
Traceback 次数        : 0
5xx 出现次数         : 0
archery.log 本轮时间段 WARNING+ERROR 行数: 0
```

### 7.9 收尾与回滚

- 本轮在 110 prod 的全部临时脚本已删除（`/tmp/_rel110_sort_*`）
- 备份 `/backup/trxsort_20261030/` 在位
- **回滚命令**：

```bash
cp -p /backup/trxsort_20261030/dbdiagnostic.html.bak \
      /dbdata/archery_v114_c9236a0/sql/templates/dbdiagnostic.html
systemctl restart archery-v114-gunicorn
```

