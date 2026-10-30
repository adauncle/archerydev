# 会话管理「事务信息」tab —— 对齐 DBA 日常事务查询口径

- 日期：2026-10-30
- 模块：`sql`（上游会话管理 / db_diagnostic）
- 关联上一轮：`docs/changelogs/2026-10-30_db-diagnostic-trx-lock-display-fix.md`（commit `46f2609`）
- 状态：**已完成 134 dev 真跑验证，并已发布到 110 prod**（发布记录见 §7）

---

## 1. 背景

上一轮把上游「事务信息」tab 从「永远空表」修成了「能正确显示长事务」。本轮是产品负责人提出
「把我日常查事务的语句搬进平台」—— 目标是让这个 tab 的**口径和字段**与 DBA 日常排查事务的习惯一致。

产品负责人日常使用的语句（原文）：

```sql
SELECT
	p.HOST, p.USER, it.trx_state,
	CURRENT_TIMESTAMP - it.trx_started AS RUN_TIME,
	CONCAT ('kill ', it.trx_mysql_thread_id, " ;") as Killtrx,
	t.THREAD_OS_ID as 'OS线程号',
	esc.ROWS_EXAMINED, esc.sql_text,
	it.trx_operation_state, it.trx_weight, it.trx_concurrency_tickets,
	esc.event_name, it.trx_query,
	it.trx_mysql_thread_id blocking_trx_id, it.trx_started, NOW()
FROM
	information_schema.INNODB_TRX it,
	PERFORMANCE_SCHEMA.events_statements_current esc,
	PERFORMANCE_SCHEMA.threads t,
	information_schema.PROCESSLIST p
WHERE it.trx_mysql_thread_id = t.processlist_id
	AND it.trx_mysql_thread_id = p.id
	AND esc.thread_id = t.thread_id
ORDER BY esc.timer_wait desc;
```

## 2. 134 dev 实测核准（先量事实，再改代码）

探测脚本 `scripts/_probe_trx_fields.py` / `scripts/_probe_trx_compare.py`，
目标：134 dev（MySQL **8.0.22**），并在 `_dd_hold.py` 造的四种现场下测口径差异。

### 2.1 字段存在性（8.0.22 实测）

| 来源 | 需要的列 | 结论 |
|------|----------|------|
| `information_schema.INNODB_TRX` | `trx_id` / `trx_state` / `trx_started` / `trx_mysql_thread_id` / `trx_query` / `trx_operation_state` / `trx_weight` / `trx_concurrency_tickets` / `trx_tables_locked` / `trx_rows_locked` / `trx_rows_modified` / `trx_is_read_only` / `trx_isolation_level` / `trx_wait_started` | **全部存在** |
| `performance_schema.events_statements_current` | `THREAD_ID` / `EVENT_NAME` / `SQL_TEXT` / `ROWS_EXAMINED` / `ROWS_AFFECTED` / `TIMER_WAIT` | **全部存在** |
| `performance_schema.threads` | `THREAD_ID` / `PROCESSLIST_ID` / `THREAD_OS_ID` | **全部存在** |

> 注意：`events_statements_current` 在 8.0 里**没有** `SQL_STATE` 列（是 `RETURNED_SQLSTATE`），
> 实现里不要引用 `SQL_STATE`。

### 2.2 INNER JOIN 会不会漏事务？—— 实测**不会**（推翻实现前的假设）

造 C1（Query 型长事务）/ C2（Sleep 型长事务）/ A（持锁方）/ B（等锁方）四个现场后对比：

```
用户 INNER JOIN 口径           -> 4 行
LEFT JOIN 口径                 -> 4 行
被 INNER JOIN 丢掉的线程        -> []（空）
```

原因：MySQL 8.0 的 `events_statements_current` 对**每个有 PROCESSLIST_ID 的线程都保留一行**，
空闲（Sleep）线程也保留它**最后执行的那条语句**（实测 C2 的 `SQL_TEXT` = `UPDATE ddtest.t1 SET v = v WHERE id = 4`）。
等锁事务 B 正在跑被阻塞的 UPDATE，也有 current 行。

**但仍要改成 LEFT JOIN**：5.7 的该行为未在生产验证，且 `Daemon` 线程实测就**没有** esc 行
（`EVENT_ID` 为 NULL）。LEFT JOIN 在 8.0 上结果与 INNER 完全一致，跨版本零风险。

### 2.3 `trx_state` 取值

```
RUNNING   3 条
LOCK WAIT 1 条
```

`trx_operation_state`：等锁的那条是 `starting index read`，空闲的事务为 NULL。

**关键结论**：上一轮发布的口径 `WHERE trx_state = 'RUNNING'` **正好把被锁阻塞的事务（LOCK WAIT）过滤掉了** ——
而被阻塞者恰恰是 DBA 救火时第一时间要抓的对象（上游和上一轮都只留 RUNNING，等于把受害者藏起来了）。
产品负责人的日常语句**不过滤 `trx_state`**，所以能看见。这是本轮最实质的一个口径修正。

### 2.4 `TIMER_WAIT` 的单位

实测 `TIMER_WAIT = 140936970243000` 对应 `SELECT SLEEP(1800)` 已跑 140.9 秒 →
**TIMER_WAIT 的单位是皮秒（picosecond），1e12 = 1 秒**。展示必须换算，否则显示成 1.4e14。

### 2.5 `trx_query` vs `sql_text` 的互补关系

| 事务类型 | `INNODB_TRX.trx_query` | `events_statements_current.SQL_TEXT` |
|----------|------------------------|-----------------------------------|
| 正在执行语句（C1 / B） | 有值 | 有值（同一句） |
| 空闲但事务未提交（C2 / A） | **NULL** | **有值**（最后执行的那句） |

→ 两个都要留：`trx_query` 告诉你「事务此刻在干什么」，`sql_text` 告诉你「它最后干了什么」。

---

## 3. 口径差异清单（日常语句 vs 平台现状）

| # | 维度 | 日常语句 | 平台现状（上一轮发布版） | 本轮处理 |
|---|------|----------|--------------------------|----------|
| 1 | `trx_state` | 不过滤（能看到 LOCK WAIT） | `= 'RUNNING'` | **改为不过滤**，LOCK WAIT 行高亮 |
| 2 | 时间阈值 | 无 | `> 3 秒` | **改为默认 0（全量）**，仍可按需传阈值 |
| 3 | JOIN | INNER | LEFT | 保持 LEFT（2.2 已证等价，且更安全） |
| 4 | 排序 | `timer_wait DESC` | `trx_duration DESC` | 保持 `trx_duration DESC` 为默认，见 §3.1 |
| 5 | `trx_weight` / `trx_concurrency_tickets` | 有 | 无 | **新增** |
| 6 | `trx_operation_state` / `trx_query` | 有 | 有 / 无 | `trx_query` **新增** |
| 7 | `event_name` / `rows_examined` / `thread_os_id` / `timer_wait` | 有 | 无 | **新增** |
| 8 | `kill` 命令 | 有 | 无 | **新增**（`CONCAT('kill ', id, ' ;')`） |
| 9 | performance_schema 无权限 | 整条查询报废 | 独立查询 + warning | **保持并扩展**（§4） |

### 3.1 为什么默认排序用「事务已持续时长」而不是「当前语句耗时」

日常语句用 `ORDER BY esc.timer_wait DESC`，但 `timer_wait` 是**当前那一条语句的耗时**，不是事务时长。
在实测的四现场下按 `timer_wait` 排：

```
C1 (SELECT SLEEP, 持锁?否)  timer_wait = 140.94s   <- 排第 1
B  (等锁方, 被阻塞)          timer_wait = 140.93s   <- 排第 2
A  (持锁方, 空闲)           timer_wait =  0.0003s  <- 排第 3  ★ 最该 kill 的那个
C2 (空闲长事务)              timer_wait =  0.0002s  <- 排第 4
```

→ 按 `timer_wait` 排会把**「持着锁但连接空闲」的事务压到列表末尾**，而这恰恰是最该救火的一批。
因此本轮：**默认排序 = 事务已持续时长 DESC**（更安全），同时把「当前语句耗时」作为**可排序列**给出，
DBA 点表头即可切换到日常语句的排序口径。

### 3.2 「两个都叫时间」的字段必须区分开

`trx_duration`（事务已持续）与 `timer_wait_sec`（当前语句耗时）不是一回事，
`thread_time`（连接处于当前状态的秒数）更不是。三列在页面上必须用不同标题区分，避免 DBA 误读。

---

## 4. 实现方案

### 4.1 引擎层 `sql/engines/mysql.py`

**`get_long_transaction(thread_time=0, limit=500)` 重写：**

- **主查询只碰 `information_schema`**（`INNODB_TRX` LEFT JOIN `PROCESSLIST`）：
  `trx_id / trx_mysql_thread_id / trx_started / trx_duration / trx_state /
  trx_operation_state / trx_wait_started / trx_query / trx_weight /
  trx_concurrency_tickets / trx_tables_locked / trx_rows_locked / trx_rows_modified /
  trx_is_read_only / trx_isolation_level / kill_cmd / user / host / db / command / thread_time`
  - `WHERE TIMESTAMPDIFF(SECOND, trx.trx_started, NOW()) >= {min_duration}`（默认 0 = 全量）
  - `ORDER BY trx_duration DESC LIMIT {limit}`（默认 500，防止瞬时事务极多的实例撑爆页面）
  - **不过滤 `trx_state`**
- **performance_schema 部分单独查询、单独降级**（`_get_thread_statement_details`）：
  `thread_os_id / event_name / rows_examined / rows_affected / timer_wait_raw /
  timer_wait_sec / sql_text`
  - ⚠️ **绝不能进主查询的 JOIN**：无 performance_schema 权限时 JOIN 本身报 1142，整表报废
    （这正是上一轮的根因 F，本轮继续守住）
  - `TIMER_WAIT / 1000000000000` 换算成秒；**Decimal 必须转 float**——
    否则 JSON 序列化出来是字符串，前端按字符串排序会把 140 秒排到 9 秒前面
- **版本差异不靠猜**：新增 `_innodb_trx_columns()`，运行时探测
  `information_schema.COLUMNS` 里 INNODB_TRX 真实存在的列，按需拼 SELECT 列表。
  探测失败时退回「所有版本都有的最小列集」，宁可少列也不能让整条查询报 1054。
  （依据：`INNODB_TRX` 的列在 5.6/5.7/8.0 之间增删过，凭版本号判断早晚会踩坑；
  本次已在 134 dev 8.0.22 与 110 prod 元库 5.7.44 上分别实测过列清单。）

### 4.2 视图层 `sql/db_diagnostic.py`

- `innodb_trx()` 支持 POST 传 `min_duration` / `limit`（默认 0 / 500），透传引擎层 warning 不变。

### 4.3 模板层 `sql/templates/dbdiagnostic.html`

- 「事务信息」表列按日常口径重排，补齐 §3 缺失的字段；
- `trx_state = 'LOCK WAIT'` 的行标红（被阻塞，DBA 优先处理）；
- `kill_cmd` 列给出可复制的 kill 命令；
- 工具条新增「最短持续」下拉（全部 / ≥3 / ≥10 / ≥60 / ≥300 秒），默认「全部」，
  切完即时刷新表格并回传新口径；
- 提示条写清**当前口径**（全量 / 不过滤状态 / 默认排序 / 上限），
  并区分「事务已持续」与「当前语句耗时」两个时间口径；
- 空态文案随「真没有 / 查不了 / 部分降级」三态变化（沿用上一轮机制）；
- **顺带修掉一个 XSS 洞**：上一轮 `detailFormatter` 直接把 `row['info']` 拼进 HTML。
  而 `detailFormatter` 拿到的是**原始行对象**，不经过 bootstrap-table 的 `escape` ——
  一条含 `<script>` 的 SQL 就能在 DBA 浏览器里执行。
  本轮新增 `render_sql_detail()`：先 `escape_html` 再把换行替换成 `<br>`。

---

## 5. 验证结果（134 dev 真跑）

环境：134 dev，MySQL **8.0.22**（实例 `archery` @ 172.20.2.134:3306，账号 `dbops` 权限齐全），
现场由 `scripts/dev_verify/_dd_hold.py` 造出四种事务：

| 代号 | 现场 | 特征 |
|------|------|------|
| C1 | Query 型长事务 | `BEGIN` + `UPDATE` + `SELECT SLEEP(1800)`，连接 command=Query |
| C2 | Sleep 型长事务 | `BEGIN` + `UPDATE` 后连接空闲 |
| A | 持锁方 | `BEGIN` + `UPDATE id=1` 后挂着，持有行锁 |
| B | 等锁方 | `UPDATE id=1` 被 A 阻塞 → `trx_state='LOCK WAIT'` |

### 5.1 三口径对照（A/B/C）—— 核心证据

同一时刻、同一实例、同一份现场，三种口径各查一次：

```
[日常口径] DBA 日常语句（INNER JOIN，不过滤 trx_state）   -> 4 行  [53447 53448 53449 53450]
[旧版]     上一轮已发布（trx_state='RUNNING' AND >3 秒）   -> 3 行  [53447 53448 53449]
[新版]     本轮 get_long_transaction()                    -> 4 行  [53447 53448 53449 53450]

新版漏掉的（相对日常口径）: []          <- 无漏报
旧版漏掉的（相对日常口径）: [53450]     <- ★ 漏掉的正是被行锁阻塞的那条
```

**铁证**：旧版的 `trx_state='RUNNING'` 把 B（`LOCK WAIT`）挡在了外面 —— 被阻塞的事务在平台上
根本看不见，DBA 也就无从判断「谁在等谁」。新版与日常口径行数、线程号完全一致。

### 5.2 字段落地核对（新版返回行，逐字段实测）

| 字段 | 值（实测） | 状态 |
|------|------------|------|
| `trx_state` | `LOCK WAIT` / `RUNNING` 各若干 | ✅ LOCK WAIT 在列表里 |
| `trx_operation_state` | `starting index read`（等锁那条）/ NULL（空闲那条） | ✅ |
| `trx_weight` | 2 / 3 / 2 / 2 | ✅ |
| `trx_concurrency_tickets` | 0 | ✅ |
| `trx_wait_started` | `2026-10-30 14:24:57`（仅等锁那条有值） | ✅ |
| `trx_query` | 等锁/在跑的**有值**，空闲的 **NULL** | ✅ 与 sql_text 互补 |
| `kill_cmd` | `kill 53450 ;` | ✅ 可直接复制 |
| `thread_os_id` | 8028 / 48237 / 7412 / 6932 | ✅ |
| `event_name` | `statement/sql/update` / `statement/sql/select` | ✅ |
| `rows_examined` / `rows_affected` | 0 / 1 等 | ✅ |
| `timer_wait_raw` | 113539379455000 | ✅ 原始皮秒 |
| `timer_wait_sec` | **113.5394**（float，不是字符串） | ✅ 换算正确 |
| `sql_text` | 等锁/在跑的 = 当前语句；空闲的 = **最后执行的那条** | ✅ |

### 5.3 真实 HTTP（走完整中间件栈，含 CSRF）

```
GET  /login/                 csrftoken=yes
GET  /dbdiagnostic/          http=200 bytes=88758
POST /db_diagnostic/innodb_trx/    http=200  status=0  rows=4
     scope = {'min_duration': 0, 'limit': 500, 'returned': 4}
     rows[0] = LOCK WAIT / trx_weight=2 / kill 53450 ; / timer_wait_sec=113.5394
POST /db_diagnostic/process/       http=200  status=0  rows=3    （未受影响）
POST /db_diagnostic/trxandlocks/   http=200  status=0  rows=1  held_locks=8  （未受影响）
```

口径参数生效验证：

```
min_duration=60          -> status=0 rows=4  scope={'min_duration': 60, ...}
min_duration=0&limit=2   -> status=0 rows=2  scope={'limit': 2, ...}
min_duration=abc(非法)   -> status=0 rows=4  scope={'min_duration': 0, ...}   <- 不 500
```

**JSON 数值类型专项核查**（视图层用 `ExtendJSONEncoder(bigint_as_string=True)`，若 int 被序列化成
字符串，前端 sortable 就是字典序排序 —— "9" 会排在 "100" 前面）：
实测 `trx_duration=114`（int）、`timer_wait_sec=113.5394`（float），**都是 JSON 数字**，排序正常。

### 5.4 浏览器验收（真页面，FilePanel）

- 表头 **24 列全部渲染**：事务已持续(秒) / 事务状态 / 操作状态 / 事务权重 / 并发票数 / 事务开始时间 /
  线程ID / kill 命令 / user / host / db / 连接状态 / 连接已持续(秒) / **当前语句耗时(秒)** / 事件类型 /
  扫描行数 / OS线程号 / 语句明细 / 事务当前语句 / 锁定的表数 / 锁定的行数 / 修改的行数 / 只读事务 / 隔离级别
- `LOCK WAIT` 行显示**红色标签** `LOCK WAIT（被阻塞）` ✅
- 蓝色口径提示条按**服务端回传的真实口径**渲染：
  「共 4 个事务。口径：列出全部事务（不限时长）；包含 RUNNING 与 LOCK WAIT（被行锁阻塞）两类状态；
  按「事务已持续时长」降序，最多 500 条。注意：「事务已持续」= 事务开了多久，
  「当前语句耗时」= 这一条语句跑了多久，两者不是一回事。」
- 工具条「最短持续」下拉可切（全部 / ≥3 / ≥10 / ≥60 / ≥300 秒）：
  切到「≥ 300 秒」→ 表格刷新为 0 行，提示条随之变成「只列已持续 ≥ 300 秒的事务」，
  空态文案「当前没有符合条件的事务」；切回「全部」→ 4 行恢复。**筛选链路端到端通**
- 展开行详情同时显示「事务当前语句」与「语句明细（当前 / 最近一条）」两段 SQL ✅
- 浏览器 console **0 error / 0 warning** ✅

### 5.5 单测

`tests/test_db_diagnostic_display.py`：**52 passed**（上一轮 30 项 → 本轮 52 项）。
新增覆盖：不过滤 trx_state / LOCK WAIT 行可见 / 默认无阈值 / min_duration 生效 / LIMIT 生效 /
DBA 日常字段齐全 / performance_schema 不进主查询 / TIMER_WAIT 换算 / timer_wait_sec 是 float /
info 兼容别名 / 降级不丢行 / 列清单探测失败退回最小列集 / 探测结果缓存 /
视图层回传 scope / 非法数值参数不 500 / 模板新列齐 / LOCK WAIT 标红 /
口径文案来自服务端 / 详情 SQL 自行转义。

### 5.6 现场清理

`ddtest` schema 已 DROP、`dd_limited` 账号已删、`data_lock_waits=0`、
Cookie 桥已停并删文件、本轮所有 /tmp 临时脚本已删。
残留实例列表与清理前一致（id=1 `archery` / id=2 `测试 MySQL 8.0` / id=5 `tmp_probe_inst`，
其中 id=5 是上一轮之前就存在的历史遗留坏实例，非本次产生）。

### 5.7 全仓回归

```
397 passed, 7 failed in 119.48s
```

7 个失败**全部是上一轮就存在的钉钉 OA 线夹具 bug**（`tests/test_dingtalk_person_notifier.py` 5 项 +
`tests/test_dingtalk_oa_integration.py` 2 项）：直接写 `resource_group_id=25` 却没建对应的
`ResourceGroup`，撞外键约束 `IntegrityError (1452)`。

对照上一轮基线 `375 passed / 7 failed` → 本轮 `397 passed / 7 failed`，
**通过数正好 +22 = 本轮新增单测数，失败项与基线完全相同（同一批、同一条报错）**，
说明本次改动**没有引入任何回归**。这 7 项已另立任务，不在本 changelog 范围内。

---


## 6. 影响面与风险

- **口径变化**：平台上「事务信息」从「只显示 RUNNING 且 >3 秒」变成「显示全部事务（含 LOCK WAIT），按已持续时长降序，最多 500 条」。
  事务数量多的实例上返回行数会变多 → 用 LIMIT 500 兜底，提示条会写明上限。
- **权限**：新增的 `trx_weight` / `thread_os_id` / `timer_wait` 等来自 performance_schema，
  无权限时降级为 warning，主表（INNODB_TRX + PROCESSLIST）照常显示。
- **110 prod**：本轮改动已于 2026-10-30 14:40 发布，发布记录见 §7。

---

## 7. 110 prod 发布记录（2026-10-30 14:40）

产品负责人明确点头后执行。发布范围**仅 3 个文件**，不含 Phase 1~3 的 RaccoonX 本体。

### 7.1 发布范围

| 文件 | 变更 |
|------|------|
| `sql/engines/mysql.py` | `get_long_transaction()` 重写 + `_innodb_trx_columns()` + `_get_thread_statement_details()` + `_to_float()` |
| `sql/db_diagnostic.py` | `innodb_trx()` 支持 min_duration / limit + 回传 scope；新增 `_int_param()` |
| `sql/templates/dbdiagnostic.html` | 24 列重排 + LOCK WAIT 标红 + 口径提示条 + 「最短持续」下拉 + `render_sql_detail()` |

**静态文件一行未动**（模板自带 `truncateText` / `formatSqlText` / `escape_html` 兜底定义，不需要 collectstatic）。

### 7.2 发布前基线核对（110 prod 非 git 仓库，必做）

110 prod 是「v1.14.0 + 6 个 MR patch」的 scp 部署、**不是 git 仓库**，
所以整文件覆盖前必须先把生产文件拉下来跟仓库基线逐字节比对，确认生产上没有本地 patch：

```
sql/engines/mysql.py               IDENTICAL  (prod=58302 bytes  repo=58302 bytes)
sql/db_diagnostic.py                IDENTICAL  (prod=12336 bytes  repo=12336 bytes)
sql/templates/dbdiagnostic.html     IDENTICAL  (prod=57701 bytes  repo=57701 bytes)
```

（对比基准 = 仓库 `HEAD~1`，即上一轮已发布到生产的那一版。三项全一致 → 可安全整文件覆盖。）

### 7.3 备份

`/backup/trx_align_20261030/`（三个文件 md5 = `2e1ca3d8…` / `68ad79f1…` / `fcdbacd2…`）
上一轮的 `/backup/dbdiag_fix_20261030/` 仍在位，两级回滚保险都在。

### 7.4 上传与校验

scp 覆盖 + **md5 双向校验**（本地 == 远端）：

```
mysql.py            00f51dc0cb38f6ea28e53dd8dab5d16c  MATCH
db_diagnostic.py    40dc64e907f1eb1c1ab80e3500a440d3  MATCH
dbdiagnostic.html   203f348db9cbb94befaafcc7662926c6  MATCH
```

### 7.5 重启前预检

| 检查 | 结果 |
|------|------|
| 属主 / 权限 | `archery:archery 666`（scp 以 root 上传，已 chown 回原属主） |
| `py_compile`（生产 **Python 3.9.10**） | OK |
| `manage.py check` | System check identified no issues (0 silenced) |
| 模板编译 | OK，源长度 55844；9 个关键锚点全部命中（`id="trx-toolbar"` / `id="trx_min_duration"` / `render_sql_detail` / `escape_html` / `LOCK WAIT` / `kill_cmd` / `timer_wait_sec` / `res.scope` / `truncateText` 兜底） |

> 模板语法错误不会在上传时报，只会在第一次渲染时炸（那时 gunicorn 已重启、用户正在点页面），
> 所以模板编译必须提前做。

### 7.6 重启

`systemctl restart archery-v114-gunicorn` → 4 个新 worker（pid 27764 / 27767 / 27770 / 27775），
启动日志无异常。**qcluster 未重启**（本次未改任何异步任务代码）。

### 7.7 只读验证（不造长事务、不造锁等待、不建账号建表）

**引擎层逐实例对照**（16 个 MySQL 实例，全部 8.0.x：8.0.22 / 8.0.23 / 8.0.24 / 8.0.40 / 8.0.43）：

| 实例 | 旧版已发布口径 | 新版 | 备注 |
|------|---------------|------|------|
| `prod core for etc变更` | 0 行 | **1 行** | 字段齐全 |
| `prod core for etc慢日志` | 0 行 | **1 行** | timer_wait_sec=0.0003 (float) |
| `prod core for replica慢日志` | 1 行 | 1 行 | timer_wait_sec=7.3869 (float) |
| `物流-好慧运-变更` | 0 行 | **1 行** | |
| `物流-好慧运-慢日志` | 0 行 | **1 行** | **trx_weight=63**（该事务持锁权重很高，正是新字段的价值） |
| 其余 10 个实例 | 0 行 | 0 行 | 当时确实无活跃事务 |

- `performance_schema.events_statements_current` / `threads`：**除 AI 实例外全部可读**
- 新版首行 28 个字段**全部齐全**；`timer_wait_sec` 实测是 **float**（0.0002 / 0.0003 / 0.0007 / 7.3869）→ 前端数值排序正确
- `kill_cmd` 正常输出（`kill 45385397 ;`）
- 当下生产没有 LOCK WAIT 事务（瞬时业务为主），但**新版不再过滤 trx_state**，
  一旦出现被阻塞者会直接出现在列表里并标红（旧版口径永远查不出）

**真实 HTTP**（走完整中间件栈，含 CSRF）：

```
GET  /dbdiagnostic/                 http=200 bytes=86973
POST /db_diagnostic/innodb_trx/     18 次全部 http=200
  prod core for etc变更              status=0 rows=7  scope={'min_duration':0,'limit':500,'returned':7}
      - state=RUNNING dur=0 user=hly_accesscard_rw weight=0 timer_wait_sec=0.24    kill=kill 45392610 ;
      - state=RUNNING dur=0 user=hly_accesscard_rw weight=0 timer_wait_sec=0.0002 kill=kill 45385509 ;
      - state=RUNNING dur=0 user=hly_accesscard_rw weight=0 timer_wait_sec=0.6535 kill=kill 45385397 ;
  prod core for replica慢日志        status=0 rows=1  scope={...}
  AI                                status=1  msg=该实例的账号缺少 PROCESS 权限，无法查看事务 / 锁信息。
                                             请 DBA 执行：GRANT PROCESS ON *.* TO '用户名'@'主机';…
```

口径参数生效：

```
min_duration=60   status=0 rows=0  scope={'min_duration': 60, ...}
limit=3           status=0 rows=3  scope={'limit': 3, ...}
min_duration=abc  status=0 rows=4  scope={'min_duration': 0, ...}   <- 非法值回落，不 500
```

### 7.8 日志核查

```
5xx 响应数              : 0
Internal Server Error 数 : 0
Traceback 数             : 2   ← 全部来自 AI 实例
```

那 2 条 Traceback 是引擎 `query()` 的标准 warning（会把 SQL 全文和 traceback 打出来），
来源单一：`MySQLdb.OperationalError: (1227, 'Access denied; you need … PROCESS privilege')`
—— **AI 实例（id=38，账号 `archery`@172.20.2.110）确实缺 PROCESS 权限**，属预期降级路径，
端点返回的是 HTTP 200 + 中文可执行提示，不是 500。

### 7.9 清理与最终状态

- 发布用临时脚本已全部删除（`/tmp` 无残留）
- 静态文件 `find -newermt` 检查：发布期间**一行未动**
- `gunicorn=active` / `qcluster=active`，5 个进程（1 master + 4 worker）
- 三个文件 md5 与仓库一致

### 7.10 回滚命令（一键）

```bash
cd /dbdata/archery_v114_c9236a0
cp /backup/trx_align_20261030/mysql.py           sql/engines/mysql.py
cp /backup/trx_align_20261030/db_diagnostic.py    sql/db_diagnostic.py
cp /backup/trx_align_20261030/dbdiagnostic.html  sql/templates/dbdiagnostic.html
chown archery:archery sql/engines/mysql.py sql/db_diagnostic.py sql/templates/dbdiagnostic.html
chmod 666 sql/engines/mysql.py sql/db_diagnostic.py sql/templates/dbdiagnostic.html
systemctl restart archery-v114-gunicorn
```

### 7.11 使用侧注意事项

1. **「事务信息」tab 现在默认列全部事务**（不再只显示 RUNNING 且 >3 秒）。
   生产实例上「`prod core for etc变更`」实测有 7 个活跃事务 —— 全部会列出来，按已持续时长降序。
   想只看长事务，用工具条上的「最短持续」下拉切 ≥3 / ≥10 / ≥60 / ≥300 秒。
2. **多了一列「当前语句耗时(秒)」**，它不是事务时长而是当前这一条语句的耗时，两者标题已区分开。
3. **LOCK WAIT 行标红**，出现在列表里就说明有事务被行锁堵住了 —— 这是旧版完全看不到的一类。
4. **AI 实例权限现状**（2026-10-30 15:05 复核）：
   - `GRANT PROCESS` **已由产品负责人授权并生效** → `INNODB_TRX` / `PROCESSLIST` 可读，
     「事务信息」tab 现在返回 `status=0`（此前是 `status=1` + 缺权限提示）
   - **但 `performance_schema` 的 SELECT 还没给**（`events_statements_current` / `threads` / `data_locks` 仍 1142）
     → 事务列表能出来，但**语句明细那几列是空的**，且「锁信息」tab 仍是 `status=1`
   - 补齐方式（在 AI 实例 172.20.2.118 上执行）：
     ```sql
     GRANT SELECT ON performance_schema.* TO 'archery'@'172.20.2.110';
     ```
     补完后「事务信息」的语句明细 / 事件类型 / 扫描行数 / 当前语句耗时 / OS线程号
     与「锁信息」的持有锁子表才能正常显示。


