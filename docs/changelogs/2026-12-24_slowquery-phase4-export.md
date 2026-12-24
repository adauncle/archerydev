# 慢查分析 Phase 4 —— 导出整改单（xlsx / csv / markdown / html）

> 日期：2026-12-24
> 类型：功能增强（Phase 4）
> 关联设计：`docs/designs/2026-12-22_slowquery-analysis-export-design.md` §7 / §8 / §10 Phase 4
> 关联变更：`docs/changelogs/2026-12-23_slowquery-phase3-batch-topn-progress.md`
> 关联变更：`docs/changelogs/2026-12-23_slowquery-index-advisor-ddl.md`
> 验证环境：**134 dev**（唯一真跑场地）；**110 prod 零变更**

---

## 1. 背景与范围

Phase 1~3 交付后，平台已经能**看**慢日志、**看**报告、**批量**分析，但结论**出不来** ——
开发团队拿不到东西，只能在平台上一页页截图。

用户原话（设计稿 §7.1）：

> 每个 SQL 后面都会有对应优化建议/报告，方便提供给开发整改。

⇒ 本阶段补**导出**：把一个分析批次的结论导成**能直接发给开发**的整改单。

**本期做**：xlsx / csv / markdown / html 四种格式 + 导出留痕 + 导出权限分权 + 可选脱敏。
**本期不做**：导出审核流（设计稿 Q5 已拍板不做）、按等级/状态筛选导出、导出单条（只导批次）。

## 2. ★ 已拍板的口径（照抄设计稿，不重新决策）

| 项 | 口径 |
|---|---|
| 导出物主结构 | **一行一条 SQL + 后面跟着它的建议**，不是"SQL 一张表、建议另一张表" |
| **脱敏默认** | **默认不脱敏**（`CUSTOM_SLOWQUERY_EXPORT_MASK_LITERAL=False`）—— 导出物带醒目声明 + 文件名 `_unmasked` 后缀 + 导出留痕；开关改 True 即全量生效 |
| 落库 | 分析结果入库时**一律存原文**（DBA 自己看要完整），**脱敏只在导出时做** |
| 表名 / 列名 / 库名 | **保留**（整改必须知道改哪张表） |
| 权限 | 单独授权 `sql.slowquery_export`，与 `sql.slowquery_analyze` **分开**（只读 DBA 能看报告，不一定能导出） |
| 菜单 | **不新增菜单项**，在慢日志页内加（§8.1） |
| 导出留痕 | 落点 = 批次表新增 `export_log` JSONField，**逐次追加**（时间 / 导出人 / 格式 / 是否脱敏 / 导出条数 / 文件名）；留痕本身**不含 SQL 原文** |
| 文件名 | `slowquery_analysis_<instance>_<batch_id>_<yyyymmddHHMMSS>.<ext>`（ASCII，避免中文文件名在 GBK 终端的编码问题） |

## 3. 四种格式

| 格式 | 用途 | 结构 |
|---|---|---|
| **xlsx**（主） | 给开发整改 | 3 个 sheet：`整改清单` / `建议明细` / `说明` |
| csv | 轻量、贴邮件/工单 | 单表，同 `整改清单` 的列，**含完整 SQL** |
| markdown | 贴 issue / 群里 | 一条 SQL 一节：完整 SQL 代码块 + 建议列表 + 改写 SQL / 索引 DDL 代码块 |
| html | 评审、归档 | 汇总表 + 每条 SQL 一节 + 可折叠的原始报告 markdown |

### 3.1 xlsx 的 3 个 sheet

| Sheet | 一行 | 列 |
|---|---|---|
| `整改清单` | 一条 SQL | 序号 / 实例 / 库 / 等级 / 状态 / SQL 指纹 / **SQL** / 执行次数 / 平均耗时(s) / P95(s) / 平均扫描行数 / 平均返回行数 / 扫描放大比 / 建议摘要 / 建议条数 |
| `建议明细` | 一条建议 | 序号 / SQL 序号 / 规则码 / 来源 / 等级 / 标题 / 说明 / **改写建议 SQL** / **索引 DDL** |
| `说明` | 一行说明 | 批次信息 / 时间窗 / 引擎档位 / 统计口径 / **脱敏声明** |

> ★ `建议明细` 里有**索引 DDL** 列 —— Phase 3 增量（索引顾问）产出的 `ddl_sql`
> 必须能进导出物，否则"报告给了 DDL 却导不出去"是半截功能。

### 3.2 长度上限（**必须落地，否则 openpyxl 直接抛异常**）

Excel 单元格硬上限 32767 字符，慢 SQL 全文可能超：

| 位置 | 上限 | 处理 |
|---|---|---|
| xlsx `整改清单` 的 SQL 列 | 2000 字符 | 截断 + 追加 `…（已截断，完整 SQL 见平台内报告）` |
| xlsx 建议摘要列 | 500 字符 | 截断 |
| csv / markdown / html 的 SQL | **不截断** | 这三种格式没有单元格长度限制 ⇒ 给出**完整 SQL** |

## 4. 脱敏（开关打开时才生效）

脱敏**只作用于 `sql_sample`（原始样例）**，`sql_fingerprint`（已归一化，天然安全）、
表名 / 列名 / 库名**一律不动**。

替换规则（按顺序，长优先）：

| 规则 | 形态 |
|---|---|
| 邮箱 | `xxx@yyy.com` → `?` |
| 18 位身份证 | 17 位数字 + 校验位 → `?` |
| 11 位手机号 | `1[3-9]` + 9 位 → `?` |
| 长十六进制串 | `0x` + ≥8 位 hex，或 ≥16 位连续 hex（**且含数字**） → `?` |
| 连续数字 | ≥7 位连续数字 → `?`（覆盖订单号 / 卡号等业务单号） |

> **不复用 `sql/utils/data_masking.py`** —— 那个是**结果集列级**脱敏
> （绑 `DataMaskingRules` / `DataMaskingColumns` + goInception 取 select list），
> 与"SQL 文本里的字面量"是两回事，套用会得到错的东西。

## 5. 导出留痕

批次表新增 `export_log`（JSONField，默认 list）。每次导出**追加**一条：

```json
{
  "time": "2026-12-24 11:20:31",
  "operator": "dba_user",
  "operator_display": "DBA",
  "format": "xlsx",
  "masked": false,
  "item_count": 3,
  "filename": "slowquery_analysis_archery_56_20261224112031_unmasked.xlsx"
}
```

★ 留痕**不含 SQL 原文**，只有文件名与计数 ⇒ 属于"不带业务数据"的结构化元数据。
批次详情弹窗按**时间倒序**列出。

## 6. 端点与权限

| 方法 | 路径 | 权限 | 用途 |
|---|---|---|---|
| GET | `/slowquery/analysis/export/<batch_id>/<fmt>/` | `sql.slowquery_export` | 导出（`fmt` ∈ `xlsx`/`csv`/`md`/`html`） |

导出端点**额外做实例权限校验**（`user_instances`）——
能把报告带出平台，比"在平台里看一眼"敏感得多。

## 7. 改动文件

| 文件 | 改什么 |
|---|---|
| `sql/extensions/slowquery_analyzer/services/exporter.py` | **新增** —— 脱敏 + 四种格式渲染 + 文件名 |
| `sql/extensions/slowquery_analyzer/migrations/0003_export_log.py` | **新增** —— 批次表 `export_log` 字段 |
| `sql/extensions/slowquery_analyzer/models.py` | 批次表加 `export_log` 字段 |
| `sql/extensions/slowquery_analyzer/views.py` | 新增 `export` 视图（权限 + 实例校验 + 留痕） |
| `sql/extensions/slowquery_analyzer/urls.py` | 新增 export 路由 |
| `archery/settings.py` | 新增 `CUSTOM_SLOWQUERY_EXPORT_MASK_LITERAL`（默认 False） |
| `sql/templates/slowquery.html` | 批次详情弹窗加导出按钮 + 导出记录展示 |
| `tests/test_slowquery_exporter.py` | **新增** —— 单测（脱敏规则 / 4 种格式 / 长度截断 / 留痕） |

## 8. 验证

> 验收结果见 §9，踩坑记录见 §10。

## 9. 验收结果

**环境**：134 dev（`172.20.2.134`，唯一真跑场地）· MySQL 8.0.22 · Django 4.x · openpyxl 3.1.5
**110 prod**：**零变更**（未传文件、未改配置、未重启）。

### 9.1 单元测试

```
pytest tests/test_slowquery_analyzer.py tests/test_slowquery_l3.py
       tests/test_slowquery_batch.py tests/test_slowquery_rewrite_guard.py
       tests/test_slowquery_index_advisor.py tests/test_slowquery_exporter.py
       --reuse-db -q
⇒ 181 passed（152 旧 + 29 新增导出器）
```

导出器 29 项覆盖：脱敏 7 项（邮箱 / 身份证 / 手机号 / 长 hex / 长数字 / **表名列名保留** /
**短数字不误伤** / 纯字母不误伤）、文件名与格式 4 项、行数据 3 项、
xlsx 6 项（3 sheet / 列头 / **DDL 列** / **长 SQL 截断** / 摘要截断 / 声明）、
csv 3 项、markdown 3 项、html 3 项。

### 9.2 dev 真跑：★ 用 openpyxl 把 xlsx **读回来逐格核对**

探针 `scripts/_probe_134_export.py`（以应用用户 `archery` 跑）⇒ **58 / 58 通过**。

造的数据：一条含**真实字面量**的 SQL（手机号 `13800138000` / 邮箱 `ops@example.com` /
订单号 `202612240001`）+ 两条建议（其中一条带 `ADD INDEX` DDL）。

| 组 | 校验点 | 实测 |
|---|---|---|
| 导出 | 4 种格式 HTTP 200 + Content-Type 正确 | ✅ |
| | 未脱敏时文件名带 `_unmasked` | ✅ `slowquery_analysis_archery_59_..._unmasked.xlsx` |
| **xlsx 逐格核对** | 3 个 sheet 名 = `整改清单` / `建议明细` / `说明` | ✅ |
| | 列头 15 列（含 `SQL`、`扫描放大比`） | ✅ |
| | 序号=1 / 实例=archery / 库=appdb / 等级=P1 | ✅ |
| | **SQL 单元格与原文逐字一致**（未脱敏） | ✅ |
| | 执行次数=10 / 平均耗时=3.5 / P95=4.8 | ✅ |
| | 平均扫描行数=50000 / 平均返回行数=1 / **扫描放大比=50000** | ✅ |
| | 建议条数=2 / 建议摘要含最高优先建议 | ✅ |
| | 建议明细有 **索引DDL** 列且 DDL 进去了 | ✅ |
| | 说明 sheet 有未脱敏声明 + 统计口径 + "未执行任何 DDL" | ✅ |
| **脱敏 A/B** | 开关打开 ⇒ 手机号/邮箱/订单号全变 `?` | ✅ |
| | **表名 `t_noindex_demo`、列名 `biz_no` 保留** | ✅ |
| | 文件名**不带** `_unmasked`、说明 sheet 变"已脱敏" | ✅ |
| | 开关关回去 ⇒ csv 与原文**逐字一致** | ✅ |
| **权限** | 有 `sql.slowquery_export` ⇒ 200 | ✅ |
| | **没有该权限 ⇒ HTTP 403** | ✅ |
| | 未登录 ⇒ 302 | ✅ |
| **导出留痕** | 逐次追加（6 次导出 ⇒ 6 条） | ✅ |
| | 含格式 / 是否脱敏 / 导出条数 / 文件名 / 导出人 / 时间 | ✅ |
| | ★ **留痕不含 SQL 原文，也不含手机号等字面量** | ✅ |
| **无损** | 导出后条目的原始样例**一字未改**、建议数不变、报告不变 | ✅ |

### 9.3 浏览器 E2E

`slowquery_export_e2e.js`（真实登录表单 → 勾选 → 一键分析 → 批次详情 → **真的点导出按钮**）
⇒ **PASS 19 / FAIL 0**，含：

* 批次详情弹窗**真的可见**（`display:block` + 渲染盒 `1680x1050`）；
* 4 个导出按钮（Excel / CSV / Markdown / HTML）都在；
* ★ 点「Excel」**真的下载出了 .xlsx**（8659 bytes，PK zip 头合法，文件名带 `_unmasked`）；
* 点「Markdown」**真的下载出了 .md**（含「慢 SQL 整改单」+ 未脱敏声明）；
* ★ 导出后批次详情里**出现导出留痕**（2 行，含导出人 `phase03_e2e_user` 与文件名）；
* 页面无 JS 报错。

### 9.4 回归

| 套件 | 结果 |
|---|---|
| 索引顾问 E2E | PASS 17 / FAIL 0 |
| 改写产物守卫 E2E | PASS 19 / FAIL 0 |
| Phase 3 批量分析 E2E | PASS 48 / FAIL 0 |
| 慢查全量单测 | 181 passed |

### 9.5 110 prod

**零变更** —— 本次未向 110 传任何文件、未改配置、未重启服务。

### 9.6 上线前要人工做的一件事

`sql.slowquery_export` 权限**默认没给任何组** ⇒ 真实用户点「导出」会 403。
需在 admin 的权限管理里把 `导出慢查分析结果` 授给需要导出的 DBA 组。

## 10. 踩坑记录

### 10.1 ★ pytest `--reuse-db` 不会重跑迁移 ⇒ 测试库缺新列，报 1054

加了 `export_log` 字段后跑全量单测，**15 个用例报**
`Unknown column 'export_log' in 'field list'`。

* **根因**：dev 的 MySQL 装了 `connection_control` 插件，pytest **必须** `--reuse-db`；
  而 `--reuse-db` **不会重跑迁移** ⇒ 测试库里没有新加的列。
* **正解**：把迁移**补到测试库**上（`ALTER TABLE test_archery.slowquery_analysis_batch ADD COLUMN ...`），
  **不要 drop 测试库重建**（"删除/重置数据库"不在职责内）。
* **顺带踩到**：测试库名**不是** `test_<库名>` —— `settings.py` 里
  `DATABASES["default"]["OPTIONS"]["TEST"]["NAME"]` **显式**定为 `test_archery`，
  而真实库叫 `archery_prod` ⇒ 找 `test_archery_prod` 会报
  `Unknown database`。**先读 settings，别按默认约定猜。**

### 10.2 ★ JSON 列的 DEFAULT 不能自己拼（转义炸了）

复制真实库的列定义时，`information_schema` 读出来的
`COLUMN_DEFAULT` 是 `_utf8mb4\'[]\'`（带反斜杠转义），拼进 ALTER 直接 1064 语法错。

⇒ **正解**：直接读 `SHOW CREATE TABLE` 的**原样**那一行，别自己拼 DEFAULT。
（真实定义是 `json NOT NULL DEFAULT (_utf8mb4'[]')`。）

### 10.3 ★ 跨库 ALTER 可以，但别自己拼列定义

MySQL 支持 `ALTER TABLE \`other_db\`.\`tbl\` ADD COLUMN ...` ⇒
**不用切库**就能给测试库补列（用应用自己的连接即可，应用用户对该测试库有权限）。

### 10.4 ★ HTML 导出里 SQL 是**转义**过的 ⇒ 断言要"解转义后比对"

第一版验收断言写成 `SAMPLE in html_text` ⇒ 假失败（`'` 被转成 `&#39;`）。
**这是正确行为**（防 XSS）⇒ 断言应写成 `SAMPLE in html.unescape(html_text)`，
并**另外**断言"转义后的形态确实在页面里"（证明 SQL 没被丢掉）。

⇒ 通用教训：**断言 HTML 内容要先问"这份产物是不是转义过的"**，
否则会把正确实现当成 bug 去"修"。

### 10.5 别复用 `sql/utils/data_masking.py`

它是**结果集列级**脱敏（绑 `DataMaskingRules` / `DataMaskingColumns` + goInception 取 select list），
与"SQL 文本里的字面量"是两回事 ⇒ 套用会得到错的东西。导出侧自己写纯正则。

### 10.6 长十六进制串不能只按 hex 字符判

`abcdefabcdefabcdef` 是 16 个 hex 字符，但**不含数字** —— 多半是英文单词的一部分，
不该被误伤 ⇒ 长 hex 规则额外要求"**至少含一个数字**"才替换。

### 10.7 脱敏规则要**长的优先**

18 位身份证与 11 位手机号都落在"≥7 位连续数字"里；若先跑数字规则，
身份证会被拆成半截。⇒ 规则顺序：邮箱 → `0x` hex → 18 位身份证 → 11 位手机号 → 长 hex → 长数字。

### 10.8 下载触发用 `location.href`，不用 `window.open`

Phase 3 已经踩过 `window.open` 在 Electron 内置浏览器返回 null 的坑。
导出响应带 `Content-Disposition: attachment` ⇒ `window.location.href = url`
既触发下载、**又不会离开当前页**。
（浏览器 E2E 里用 CDP `Page.setDownloadBehavior` 允许下载，再按文件名等文件落盘。）

### 10.9 空时间窗不要渲染成 " ~ "

批次可以没填时间窗（单条分析场景就是这样）⇒ 直接拼会显示成 `~`。
⇒ 加了个 `_time_window()` 统一处理：两个都空 ⇒ 显示「（未指定）」。

