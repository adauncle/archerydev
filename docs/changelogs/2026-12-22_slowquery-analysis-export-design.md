# 慢查日志分析与导出 —— 设计稿

> 日期：2026-12-22
> 类型：设计稿（**仅设计，无代码实现**）
> 状态：待评审
> 关联设计：`docs/designs/2026-12-22_slowquery-analysis-export-design.md`（完整版）/ `.html`（可视化速览）

---

## 1. 背景

Archery 已有慢查日志的采集与展示（`/slowquery/` 的「慢日志统计」「慢日志明细」两个 tab），
但止步于"看"，缺两件事：

1. **不能批量分析** —— 现有优化入口一次只能处理 1 条 SQL，且结果只存在浏览器 sessionStorage 里，关页面即丢；
2. **导出不带建议** —— 现有 bootstrap-table 的 `showExport` 只导 SQL 文本，拿不出给开发的整改材料。

本次出设计，目标是：**一键批量分析 → 建议落库 → 导出带建议的整改单**。

## 2. 现状勘察结论（本次实测，非推测）

### 2.1 prod（110）

| 项 | 实测值 |
|---|---|
| `mysql_slow_query_review` | 6,671 行（**在 Archery 库**，非目标实例） |
| `mysql_slow_query_review_history` | 109,857 行 |
| 慢日志 hostname 种类 | 9 种（`172.20.2.158` / `205` / `207` / `21` / `34` / `73` / `8` 等） |
| MySQL 实例数 | 15 |
| soar | `/opt/archery/bin/soar` v0.11.0，已装 |
| sqladvisor | `/opt/archery/bin/sqladvisor`，已装 |
| `soar_test_dsn` | 已配（指向 110:3306/archery） |
| openai（`openai_api_key` / `openai_base_url` / `default_chat_model`） | **全部未配** |

### 2.2 dev（134）

| 项 | 实测值 |
|---|---|
| soar / sqladvisor | **未装** |
| `mysql_slow_query_review*` 两张表 | **不存在** |
| openai | 未配 |

⇒ dev 要能跑，必须先做 Phase 0 环境补齐。

### 2.3 django-q2 语义（读 dev venv 1.9.0 源码确认）

| 事实 | 依据 | 对设计的影响 |
|---|---|---|
| `async_task` 支持 `timeout` / `ack_failure` / `hook` / `group` | `django_q/tasks.py` opt_keys | 可以给分片单独设超时 |
| `retry` **不在** opt_keys | 同上 | 不能用 `async_task(retry=0)` 控制重投（会进函数 kwargs） |
| `timeout` 是软超时：worker 线程抛 `TimeoutException`，guard 判定后 `reincarnate` 整个 worker 进程 | `django_q/cluster.py::worker` / `guard` | 超时 = 任务直接消失，**必须自己管终态** |
| redis broker 是 `rpush`/`blpop` fire-and-forget，**失败任务不自动重投** | `django_q/brokers/redis_broker.py` | worker **不能 raise**，raise 等于静默丢单 |
| `Q_CLUSTER.save_limit=0` → 成功任务落 `django_q_success` 但**永不裁剪** | `django_q/monitor.py::save_task` | 进度不能依赖 django-q 的表（顺带发现，不在本期范围） |

## 3. 设计要点

### 3.1 引擎分层（风险从低到高）

| 层 | 来源 | 连生产库 | 产出现状 |
|---|---|---|---|
| L1 | 内置规则引擎（SQL 文本 + 慢日志指标） | 否 | 零依赖，**主力** |
| L2 | soar 静态分析（不带 `online-dsn`） | 否 | prod 已装 |
| L3 | soar 在线 EXPLAIN / SqlTuning | 是 | **默认档的一部分**（已拍板） |
| L4 | LLM（OpenAI 兼容） | 出库 | **本期不做**（已拍板） |

档位：`online`（**默认**，L1+L2+L3）/ `static`（L1+L2，L3 失败时的降级目标）/ `full`（本期不提供）。

L3 成为默认档后，四道闸成为**硬要求**：① 本地改写成 `EXPLAIN <sql>` 再送执行（原 SQL 绝不直接交连接）
② 禁 `EXPLAIN ANALYZE`（MySQL 8.0.18+ 会真执行）③ 注入 `MAX_EXECUTION_TIME` + 三层超时
④ L3 失败自动降级为 L1+L2，不阻塞整批。

L1 的关键优势：输入全部来自已在 Archery 库里的慢日志表
（`fingerprint` 文本 + `Query_time_*` / `Rows_examined_*` / `full_scan_*` /
`Tmp_table_on_disk_*` / `Filesort_on_disk_*` 等指标字段），
**一次都不碰生产库**，134 dev 装完 soar 就能全量跑。

### 3.2 数据模型

新建常驻 app `sql/extensions/slowquery_analyzer/`，两张表：

- `SlowQueryAnalysisBatch` —— 批次（实例 / 库 / 时间窗 / 引擎档位 / 触发方式）
- `SlowQueryAnalysisItem` —— 单条 SQL 的分析结果（指纹 / 样例 / 指标快照 / 等级 / 建议 JSON / Markdown 报告 / 状态 / 心跳）

**不复用 `mysql_slow_query_review`** 的原因：该表 `managed=False`，结构由 pt-query-digest 的
`--review` 决定，加字段会被采集脚本或版本升级打乱；其 `reviewed_by/comments` 是人工审核语义，
与"机器产出、可版本化"的分析结果不同源。

**批次状态派生不落库**（沿用 gh-ost 侧已固化的原则：状态存两处必然打架）。

### 3.3 worker 三条纪律

1. **不 raise** —— redis broker 失败不重投，raise = 静默丢单；
2. **逐条落库** —— worker 被 guard 杀掉时只丢当前一条，已完成进度不丢；
3. **批次终态不依赖 django-q** —— `hook` / `post_execute` 在 worker 被 kill 时不触发。

另加 `heartbeat_at` + 读时 stale 兜底（默认 10 分钟无心跳 → 标 failed，可重试）。

### 3.4 导出

主交付物 xlsx，3 个 sheet：**整改清单**（一行一条 SQL + 建议摘要）/ **建议明细**（一行一条建议 + 改写 SQL）/ **说明**。
另有 csv / markdown（一条 SQL 一节的整改单）/ html（汇总报告）。

**脱敏默认关（已拍板）**：导出物默认**不脱敏**（慢日志 `sample` 含真实手机号/身份证/卡号），
靠三条措施收口 ——「说明」sheet 顶部醒目提示「本文件未脱敏」+ 文件名带 `_unmasked` 后缀 + 每次导出留痕。
脱敏能力保留在 `CUSTOM_SLOWQUERY_EXPORT_MASK_LITERAL` 开关后面，改 True 即全量生效。
分析结果**一律入库存原文**，脱敏只在导出时做。

### 3.5 权限

`sql.menu_slowquery`（已有，只读） + 新增 `sql.slowquery_analyze`（触发分析）+ `sql.slowquery_export`（导出）。
不新增菜单项，在慢日志页内加第三个 tab「分析报告」。

## 4. 落地路径

| Phase | 内容 | 验收 |
|---|---|---|
| 0 | dev 装 soar/sqladvisor、建慢日志表灌样例数据、配 soar_test_dsn | dev 能跑 L1+L2 |
| 1 | L1 规则引擎 + L2 soar 静态 + 单条分析 + 报告弹窗 | 10 条覆盖 R01~R12 的慢 SQL 逐条核对命中 |
| 2 | **L3 在线 EXPLAIN**（EXPLAIN 改写器 + 只读连接 + 三层超时 + 降级链 + 在线留痕） | 正常 SQL 拿到计划；`EXPLAIN ANALYZE` 被拒；非 SELECT 被拒；挂住则超时降级；online vs static A/B 对照 |
| 3 | 批量分析（django-q2 分片）+ 批次进度页 + 第三个 tab + **TOP N 入口** | 30 条真跑；注入一条失败 → partial 终态正确 + 重试成功；TOP N 取到的条目 = 按执行次数倒序前 N 条 |
| 4 | 导出（xlsx/csv/md/html，默认不脱敏）+ 导出权限 | xlsx 用 openpyxl 读回逐格核对；开脱敏开关再导一次，字面量必须是 `?` |
| — | L4（LLM） | **本期不做**，留位置与开关 |

**验证纪律**：134 dev 端到端真跑 + A/B 对照；采集表零改动；无残留；110 prod 只 dry-run 留证据。

## 5. 已拍板的决策（2026-12-22）

| # | 问题 | 结论 |
|---|---|---|
| Q1 | 默认引擎档位 | **`online`**（L1+L2+L3，默认连库 EXPLAIN） |
| Q2 | LLM（L4）本期做不做 | **本期不做** |
| Q3 | 导出格式优先级 | xlsx 为主 + markdown 整改单，csv / html 一并提供 |
| Q4 | 导出是否默认脱敏 | **默认不脱敏** |
| Q5 | 要不要人工审核流 | 不做；保留 `reviewed_by/comments` 字段供后续 |
| Q6 | 批量分析范围 | **勾选 + TOP N 都要** |

## 6. 写语句的严格处理（产品负责人要求，红线专章）

> 产品负责人 2026-12-22 明确要求："update/insert/delete 语句一定要严格，避免误操作直接执行"。
> 设计稿新增 §3.6 专章落实。

### 6.1 勘察发现的既有事实（决定了为什么必须这么做）

| 事实 | 出处 | 含义 |
|---|---|---|
| `conn.autocommit(True)` | `sql/engines/mysql.py:809` | 写语句落进去**立即提交**，无事务可回滚 |
| `engine.execute()` 逐条执行 + commit | `sql/engines/mysql.py:1012-1018` | 工单执行路径，分析路径绝不触碰 |
| `max_execution_time` 默认 **0（不限时）** | `sql/engines/mysql.py:805` | 在线分析必须显式传值 |
| `SqlTuning.exec_sql()` **第 163 行真执行** `self.engine.query(sql=self.sqltext)` | `sql/sql_tuning.py:163` | 守卫只是正则前缀 `^select\|^show\|^explain` |
| `optimize_sqltuning` 的 `sql_profile` 选项走 `exec_sql()` | `sql/sql_optimize.py:185-186` | **`SELECT proc()`（存储过程内可写数据）、`SELECT … INTO OUTFILE`（写服务器文件）、`SELECT … FOR UPDATE`（加行锁）都能穿过守卫产生真实副作用** |

⇒ 不能靠事务兜底、不能靠驱动层多语句限制兜底，**必须在 SQL 文本进入执行通道之前拦掉**。

### 6.2 落实方案

0. **sqlparse 实测结论**（本地 0.5.5，19 样本逐条验证，脚本 `scripts/_probe_sqlparse_classify.py`）：
   - `get_type()` 对 CTE **准确**（WITH…SELECT→SELECT、WITH…UPDATE→UPDATE）；
   - `get_type()` 对 `LOAD DATA` / `SHOW` / `CALL` / `EXPLAIN ANALYZE` 全返回 `UNKNOWN` ⇒ **不能只看 get_type()**，
     必须配合首 token 判定，`UNKNOWN` 走保守分支；
   - **MySQL 特注释 `/*!50000 UPDATE … */` 的首 token 是 `None`** —— sqlparse 把它整体当注释吞掉，
     而 MySQL 服务端**会执行**特注释里的内容 ⇒ 检测到原文含 `/*!` 直接 reject（最危险的一条）；
   - `INTO OUTFILE` / `FOR UPDATE` / `GET_LOCK()` / `SLEEP()` 的 `get_type()` **全是 SELECT** ⇒ 危险子句必须自己扫 token；
   - 多语句判据成立（`SELECT 1; UPDATE …` → parse() 返回 2 条）；字面量与注释里的关键字**不误判**。
   - **一致性原则「审计什么就送什么」**：送进 EXPLAIN 的必须是**剥离注释后**的那份 SQL，
     不是原文加前缀 —— 这样特注释内容被无害化；送出原文等于把特注释里的 UPDATE 原样交给服务端。
     固定顺序：① 原文查 `/*!` → 有则 reject → ② 剥离注释 → ③ 分类 → ④ 加 EXPLAIN 前缀 → ⑤ 送出。
1. **语句分类器**（`services/classifier.py`，用 **sqlparse** 不用正则）：
   `select` / `meta` 可连库；`write` / `ddl` / `other` 一律 **static_only 不连库**；
   多语句 / 解析失败 / 危险构造 → `reject`。
   多语句必须**拒绝**而不是丢弃（`sql_optimize.py` 现有写法是取 `[0]` 丢弃，静默丢弃会让 DBA 误以为整条都被分析）。
2. **SELECT 也要防副作用**：`INTO OUTFILE` / `INTO DUMPFILE` / `FOR UPDATE` / `LOCK IN SHARE MODE` /
   `GET_LOCK()` / `SLEEP()` / `BENCHMARK()` / 存储过程调用 → 一律 `reject`。
3. **EXPLAIN 改写器**：双重校验首 token，只加 `EXPLAIN` 前缀不改写语义；
   **禁 `EXPLAIN ANALYZE`**（8.0.18+ 会真执行）；只调 `engine.query()`，**绝不调 `engine.execute()`**。
4. **soar 侧**：`allow-online-as-test` 必须恒为 False（打开后 soar 会把线上库当测试库**实际执行改写后的 SQL**），
   加单测断言防止被改掉。
5. **不复用 `SqlTuning.exec_sql`** —— 新路径只复用 `sqlplan()` / `optimizer_switch()` / `object_statistics()`。
   既有隐患登记备查，是否单独收敛另议。
6. **条目落库新增 `analysis_scope`** 字段：`full` / `static_only` / `rejected`，导出物里写语句带 `⚠ 写语句` 标记。
7. **验收测试矩阵 14 样本**（Phase 2 必测）：UPDATE / INSERT / DELETE / REPLACE / TRUNCATE / LOAD DATA /
   多语句 / CTE 带写 / 注释藏写 / `/*!50000 */` 特注释 / 字面量里的 update / `EXPLAIN ANALYZE` /
   `INTO OUTFILE` / `GET_LOCK`+`SLEEP`。
   每个样本断言：分类正确 + 目标表 `COUNT(*)` / `CHECKSUM TABLE` / `table_rows` 三项全等 +
   `performance_schema.events_statements_history` 无写事件。

## 7. 建议与报告的实现机制（prod 实测 soar 0.11.0 后重做，v2→v3 重大修正）

> 产品负责人追问"sql 的优化建议/报告是如何实现的"。直接上 prod 实跑 soar（**不带 `online-dsn`，不连任何库**），
> 照真实输出反推设计 —— 结果**推翻重做了设计的一半**。

### 7.1 实测到的四个决定性事实

| # | 实测结论 | 对设计的影响 |
|---|---|---|
| 1 | **`soar -report-type=json` 输出结构完美**：`{md5: {RULE: {Item, Severity, Summary, Content, Case, Position}}}`，顶层 key = 查询 MD5，内层 key = 规则码 | **不用写 markdown 解析器**，解析器就是 `json.loads` + 两层遍历（几十行） |
| 2 | **`-report-type=explain-digest` 能直接吃 EXPLAIN 表格出诊断**，带 `☠️` 标记与 `scalability` 列（`O(n)`） | 不用自研 EXPLAIN 解读器；EXPLAIN 原始行仍原样留在报告附录 |
| 3 | **`dml2select` 把写语句转成等价只读 SELECT**：`UPDATE film SET title='x' WHERE length>100` → `select * from film where length>100` | **能力升级**：写语句不必退化成"只看指标"，可先转只读再 EXPLAIN —— 拿到执行计划且零副作用 |
| 4 | **soar 启发式规则共 125 条**（COL 19 / CLA 16 / ARG 12 / KEY 10 / FUN 9 / RES 9 / JOI 8 / TBL 8 / SUB 6 / ALT 4 / KWR 4 / LIT 4 / STA 4 / ALI 3 / DIS 3 / SEC 3 / LCK 2 / GRP 1） | **原设计的 12 条自研文本规则几乎全部与 soar 重复**（COL.001=SELECT \*、ARG.011=NOT IN、ARG.001=LIKE 前缀、ARG.008=OR、CLA.003=深分页、ARG.003=隐式转换、SUB.002=UNION）⇒ **自研文本规则等于重造轮子，已废弃** |

### 7.2 修正后的引擎划分

| 层 | 内容 | 变化 |
|---|---|---|
| L1 | **指标驱动**的 11 条规则（M01~M11），只做 soar 看不到的慢日志指标类建议 | **定位重构**：从"自研文本反模式"改为"指标驱动"。每条建议带真实数字（"扫描 120 万行只返回 143 行"） |
| L2 | soar 静态，**`-report-type=json`** 输出 | 解析方式从 markdown 解析改为 json.loads |
| L3 | soar 在线 EXPLAIN + **explain-digest** + **rewrite**（改写 SQL） | 新增三个产出路径 |

### 7.3 建议的统一结构与四个来源

`Suggestion` = `{rule_code, source, severity, title, detail, case, evidence, rewrite_sql, rewrite_source}`，
四个来源（L1 指标规则 / L2 soar json / L3 explain-digest / soar rewrite）产出同一结构，
存进 `SlowQueryAnalysisItem.suggestions`（JSONField）。

**等级映射**（soar 实测 Severity 范围是 **L0~L8**，不是 L1~L4）：L0/L1→P0，L2/L3→P1，L4~L8→P2。

**去重**：键 = `(等级档, 来源组, 规则码)`；L1 与 soar 同时报出 → 两条都留（互为佐证）；
与平台事实判定冲突 → 丢弃 soar 那条。

### 7.4 报告渲染

`services/reporter.py` = **纯函数、无 IO**（输入固定 → 输出固定，可单测快照）。
报告**不是**粘 soar 的 markdown，而是平台自己渲染，五段固定结构：
基本信息 / 结论速览 / 优化建议（P0→P1→P2，每条带证据 + 改写 SQL + 来源标记）/ 执行计划 / 附录。

### 7.5 实测到的两个坑

| 坑 | 实测 | 处理 |
|---|---|---|
| **rewrite 多规则同跑返回 `<nil>`** | `-rewrite-rules=or2in,unionall,having,...` 时 UNION 那条吐 `<nil>`；单独传 `unionall` 正常 | **必须逐条规则单独调用**（每条一次 soar 进程），天然得到"规则 → 改写后 SQL"映射 |
| **soar 0.11.0 有误报** | `WHERE … NOT IN (子查询) AND 条件` 被误报 `CLA.001`「最外层 SELECT 未指定 WHERE 条件」—— 但 SQL 明明有 WHERE | 三条治理：① 建议带 `source` 字段，报告里不同来源不同标记 ② 平台事实判定优先，冲突时丢弃 soar 那条 ③ 导出物每条建议带来源，人工可判 |

### 7.6 写语句处理随之升级

`write` 类不再一律 `static_only`：先经 `dml2select` 转只读 SELECT 再 EXPLAIN（`analysis_scope=dml_to_select`）；
`ddl` / `other`（CREATE / ALTER / CALL / SET）仍一律 `static_only`（DDL 转 SELECT 无等价语义，转了就是错的）。

⚠ 语义局限必须如实标注：WHERE 条件等价，但 **SET 列与 SELECT 列不等价** ⇒ 执行计划反映 WHERE 走了什么索引、扫了多少行，
**不反映 SET 列的宽度代价**，不能让开发误以为那就是 UPDATE 的真实计划。

## 8. 组件选型评估与结论（2026-12-22 实测后定案）

> 触发问题：**"soar 版本要先升级到最新吗"** / **"有没有更好的 sql 优化组件"**。

### 8.1 soar 不升级 —— 因为没有更新的 release

| 事实 | 来源 |
|---|---|
| 上游 XiaoMi/soar 的**最后一个 release 就是 v0.11.0（2019-01-21）** | release-tracker / StarRank / 版本发布时间线均标 `0.11.0 LATEST` |
| master 分支 2023-12 之后有提交但**再没打过 tag**（last commit ≈1095 天前，PR 数 0） | 主仓库状态 |
| prod 现装的就是它 | `soar -version` → `0.11.0-16-gc12ae96` |

⇒ **保持 v0.11.0**，dev 装同版本（dev/prod 行为一致）。自编译 master 不算 release，风险自担。

### 8.2 不换掉 soar，但砍掉它最危险的用法

| 方案 | 结论 |
|---|---|
| 整体换掉 soar | ❌ 没有更好的开源等价物（Bytebase 是独立平台、SQLAdvisor 无结构化输出、阿里/腾讯闭源） |
| soar 静态模式（无 dsn） | ✅ **保留为主力**：125 条规则 + 中文说明 + 改写能力，不连库零风险 |
| **soar online-dsn 模式** | ❌ **整个弃用** —— 官方文档明说会"从线上库拷贝数据表到 test-dsn 并在 test-dsn 执行 SQL"；`-cleanup-test-database` 参数的存在本身即证据；`test-dsn 需要 root 权限`（要建库表） |
| SQLAdvisor（prod 已装） | 🟡 可选补充引擎，纯静态不导表，但规则少、无 json |
| sqlglot | 🟡 暂不引入（sqlparse 实测够用：CTE 准、字面量不误判） |
| Archery 自带审核规则 | ❌ `sql/plugins/` 下无独立规则引擎，是配置化规则组，不能当建议引擎 |

### 8.3 指标源升级到 `performance_schema`（本次最大的收益）

**实测（prod 业务实例 172.20.2.205:3306，MySQL 8.0.22）**：
`performance_schema=ON`，`digests_size=10000`（已满），
`events_statements_summary_by_digest` 现有 **10,000 条** digest，
**19 个与建议直接相关的字段全部存在**，
命中量：`SUM_NO_INDEX_USED` **891** 条、`SUM_SELECT_FULL_JOIN` **89** 条、
`SUM_CREATED_TMP_DISK_TABLES` **17** 条；`sys` schema 可用（29+ 视图）。

**五个优势**：① 零采集成本（MySQL 原生，不用 pt 定时跑）② **覆盖全量 SQL**，不只是慢 SQL
③ 字段直接对应建议（含慢日志没有的 `SUM_NO_GOOD_INDEX_USED` = 有索引却没用上）
④ `DIGEST_TEXT` 就是归一化 SQL（字面量→`?`），与慢日志 fingerprint 同源、不泄露业务数据
⑤ 自带 `FIRST_SEEN`/`LAST_SEEN`/`COUNT_STAR`/`SUM_TIMER_WAIT` 时间维度。

**双源设计**：perf_schema（主，覆盖全量）+ 慢日志聚合（补，pt 特有字段 + 与慢日志页口径对齐），
两者**交叉验证** —— 两边都命中 → 置信度高；只有 perf_schema 命中 → 高频语句，优先整改。

**实测已见价值**：`UPDATE accesscard_entityaccount SET STATUS=? WHERE id=?` 执行 **3,548 万次 / 累计 190 万秒**；
一条查 `performance_schema` 的 SELECT 跑了 **927 万次** —— 这类语句**慢日志根本看不到**（单次太快，不触发 long_query_time），
但累计是巨大负载，正是本功能该抓的。

**代价与对策**：perf_schema 是实例级（online 档本来就要连）；`digests_size` 会滚动淘汰 ⇒ **当场取快照落库**，
不做事后重算；`SUM_TIMER_WAIT` 是皮秒，统一换算；需要 `SELECT` 权限（prod 的 Archery 账号实测可读）。

### 8.4 顺带登记的既有隐患（不在本期范围）

- **`sql/sql_optimize.py::optimize_soar` 同时传 `online-dsn`（生产实例）+ `test-dsn`（110 的 archery 库）**
  ⇒ 按 soar 官方文档，现有「优化工具 → 获取优化建议」每次调用都可能把生产表 COPY 到 archery 库并在那边执行 SQL。
  **本功能不继承这个行为**；是否单独收敛现有入口，另议。
- prod archery 库 59 张表中**未发现** soar 临时表 → 该路径在 prod 上未被触发或被清理过，
  **但没触发 ≠ 不会触发**，不能据此认为安全。

## 9. 评审前补齐的五个缺口（自查发现，非拍板项）

| # | 缺口 | 处理 |
|---|---|---|
| G1 | 设计稿没声明**上游文件触碰点** | 本功能必然动 4 个上游文件：`archery/settings.py`（INSTALLED_APPS + 配置项）、`archery/urls.py`（include 路由）、`sql/models.py`（`Permission.Meta.permissions` 加 2 条 —— 否则生成不出 `sql.slowquery_analyze` 这个权限码，新 app 的自动权限是 `slowquery_analyzer.add_*` 这种 CRUD 语义）、`sql/templates/slowquery.html`（第三个 tab）。每个都要加 `## CUSTOM-MODIFIED` 注释头 |
| G2 | prod 的 soar 是 **2019-01-21 的 v0.11.0**，能否解析 MySQL 8.0 语法未知 | Phase 0 增加前置验证：3 条 8.0 语法 SQL（CTE / 窗口函数 / JSON 函数）跑一遍；全失败则 L2 出局，需重估 L1 覆盖面 |
| G3 | L1 有几条规则依赖字面量形态，而 fingerprint 里字面量已被 pt 替换成 `?` | 新增 Phase 0.5：拿 prod 6,671 条真实 fingerprint 做**只读**规则命中统计；命中为 0 的规则改判据或删除，不带空转规则进 Phase 1 |
| G4 | EXPLAIN 可能打在**不是产生该慢日志的那个实例**上（proxy 后端多节点） | 新增硬校验：`SlowQueryHistory.hostname_max == Instance.host:port`，不一致即 `skipped` 并写明原因，不猜不兜底 |
| G5 | Excel 单元格硬上限 32767 字符，慢 SQL 全文会超 | 「整改清单」sheet SQL 列截断 2000 字符 + 省略标记，建议摘要列截断 500 字符 |

## 10. 真实 SQL 走查（2026-12-22 第二轮实测，回答"用 soar 分析这条 SQL 会给什么建议"）

> 触发问题：产品负责人给出一条生产上真实出现过的慢 SQL，问**"如果用 soar 分析，给出的建议是什么"**。
> 全部结论都是 prod **只读**实测（soar 静态模式不带 dsn + 一次 EXPLAIN + perf_schema 查询），未改任何数据。

### 10.1 事实基线

| 项 | 实测值 |
|---|---|
| 落点 | `hly_etc_agency.agency_commission`，50 字段，`COUNT(*)` = **98,634** 行 |
| 索引 | **只有 4 条**（`PRIMARY(id)` / `idx_user_id` / `idx_invitation_code` / `idx_data_transfer_time`）—— **`serial_no` 无索引** |
| `serial_no` 选择性 | 98,066 个不同值 / 98,634 行（去重率 **99.4%**），最高频值仅 2 行 ⇒ 教科书级"必须建索引" |
| EXPLAIN | `type=ALL` / `possible_keys=NULL` / `key=NULL` / `rows=67473` / `filtered=10.0` / `Extra=Using where` ⇒ **全表扫描** |
| 慢日志采集 | 该实例 `172.20.2.9:6446` **不在** prod 慢日志 hostname 列表内 ⇒ **慢日志 tab 里永远看不到这条 SQL** |
| perf_schema | 该实例 `WHERE \`serial_no\` = ?` 的 digest **查不到**（digest 表已满 10,000 条，滚动淘汰） |

### 10.2 soar 静态模式实际给出的东西 = 什么都没给

```
# Query: 79F6F31327BC5255
★ ★ ★ ★ ★ 100分
## OK
```

json：`{"79F6F31327BC5255": {"OK": {"Item": "OK", "Severity": "L0", ...}}}`

- **静态模式没有表结构** ⇒ 不知道有没有索引、不知道有几列 ⇒ **一个问题都发现不了**；
- 连 `COL.001`（不建议 `SELECT *`）都没报 —— 47 列全查这种问题它**看不见**；
- `rewrite` 只去掉一层冗余括号（`rmparenthesis`），无实质改写；
- ⇒ **soar 静态单独用在真实慢 SQL 上，命中率 ≈ 0**。它查的是**文本反模式**，不是慢查询根因。

### 10.3 真正说出真相的是 EXPLAIN 层

```
| 1 | SIMPLE | agency_commission | ALL | None | None | 0 | 10.00% | ☠️ O(n) | Using where |
```

- ☠️ **ALL**: 最坏的情况, 从头到尾全表扫描.
- **Using where**: WHERE 条件用于筛选出与下一个表匹配的数据然后返回给客户端…

### 10.4 三层联合后的建议清单（这就是本功能会交付的东西）

| 层 | 规则 | 级别 | 建议 |
|---|---|---|---|
| L1 | M01 全表扫描 | P0 | 平均扫行/次 ≈ 表行数（`rows=67,473`），无索引可用；建议按 WHERE 条件建索引 |
| L1 | M02 扫描放大 | P0 | 扫 67,473 行只返 1 行，放大比 ≈ **67,000** |
| L1 | 缺索引（信息补位） | P0 | 建议 `ADD INDEX idx_serial_no (serial_no)`；去重率 99.4%、最高频值仅 2 行 ⇒ 单列索引即可 |
| L3 | `type=ALL` + `☠️ O(n)` | P0 | 最坏情况，从头到尾全表扫描 |
| L3 | `Using where` | P2 | 逐行过滤，无法下推 |
| 平台补充 | 列过宽 | P1 | SELECT 了 **47 / 50 列**，建议改列清单 |

### 10.5 由此产生的三个设计级修正（已回写设计稿）

| # | 修正 | 落点 |
|---|---|---|
| **F1** | **M01 判据不能用 `SUM_NO_INDEX_USED`** —— prod 实测存在「平均扫行/次 31,896（明显全表扫描）但 `SUM_NO_INDEX_USED = 0`」的 digest；也存在「次数 9,275,563、`SUM_NO_INDEX_USED = 9,275,563`」的 digest ⇒ MySQL 只在**表上有可用索引但没用上**时才稳定计数，**表上压根没有可用索引**的场景可能不计数。⇒ M01 判据改为 `SUM_ROWS_EXAMINED / max(COUNT_STAR,1) > 100`（平均扫行/次），`SUM_NO_INDEX_USED` 只作佐证 | 设计稿 §3.2.2 / §3.8.4 / §3.8.6 |
| **F2** | **平台自身的采集查询会挤占 digest 槽位** —— 实测 Archery 自己的 `SELECT … FROM performance_schema.events_statements_summary_by_digest` 累计跑了 **9,275,563 次** / **21,346,241,015 次** ⇒ 10,000 条上限很快被轮换掉，**分析必须当场取快照** | 设计稿 §3.8.4 |
| **F3** | **慢日志采集存在覆盖缺口** —— 实例没采慢日志 ⇒ 慢日志 tab 看不到 ⇒ perf_schema 也可能已淘汰 ⇒ 平台必须给"**该实例未采集慢日志**"的明确提示，否则 DBA 会误以为"平台没记录 = 没问题" | 设计稿 §3.8.6 结论 ④ |

> 另：**soar 的 `OK` 是伪建议**（`Item=="OK"` / `Severity=="L0"`）—— 解析器必须显式丢弃，
> 否则健康 SQL 会被映射成 P0（这条在 §7.5 已记，本次再确证一次）。

### 10.6 本轮使用的只读探针脚本（刻意不入库）

```
scripts/_probe_110_soar_real_sql.py       该 SQL 的 soar markdown / json / rewrite / fingerprint / compress
scripts/_probe_110_real_sql_explain.py    定位实例 → 表结构 → 索引 → EXPLAIN → explain-digest → perf_schema
scripts/_probe_110_user_sql_digest.py     该 SQL 的 perf_schema digest 精确匹配 + serial_no 选择性
scripts/_probe_110_user_sql_digest2.py    WHERE serial_no = ? 精确匹配 + 按平均扫行/次排重查询
```

## 11. 重新优化后的设计（2026-12-22 第三轮 —— 解决 soar 伪建议问题）

> 触发问题：**"soar 给出的结果是有问题的，是伪建议。重新优化设计后，给出的设计是什么样的，
> 给出的优化建议结果是什么样的"**。

### 11.1 根因：不是"过滤没做"，是**可信度没分层**

soar 无命中时返回的**不是空对象**，而是一条伪建议
`{"OK": {"Item":"OK","Severity":"L0","Summary":"OK", ...}}`。
v7 的解析器示例**漏了过滤这一步** ⇒ 一条完全健康的 SQL 会产出 `Severity=L0 → P0` 的**伪告警**。

但更根本的问题是：**同一个 P0 标签下混着"实测事实"和"规则猜测"两类性质完全不同的东西。**
⇒ 本轮的设计改动不是加一行 `if`，而是**给建议加一个证据等级维度**。

### 11.2 六处设计改动

| # | 位置 | 改动 |
|---|---|---|
| **D1** | §3.7.1 Suggestion 结构 | 新增 **`evidence_level`** 字段：`measured`（有实测数字/执行计划/元数据支撑，**最高 P0**） vs `inferred`（规则推断，无实测数字，**最高 P1**）。配套三条规则：P0 只接受 measured；报告按证据等级分组；导出整改单时该列为必填 |
| **D2** | §3.7.3 解析器 | **伪建议过滤前置到等级映射之前**，判据是 **`Item == "OK"`**，并补 `evidence_level="inferred"` |
| **D3** | §3.7.3 能力边界 | 新增实测表：soar 静态**可靠触发**纯文本反模式（`COL.001` / `ARG.001` / `ARG.011` / `CLA.003` / `CLA.014/015` / `SUB.002` / `ALT.003/004` / `SEC.001/003`），**静默不触发**需要表结构的规则（`ARG.003` 隐式类型转换） |
| **D4** | §3.7.7 等级映射 | 补 **L0 双重语义**警告 + 等级上限表（inferred 封顶 P1）+ "measured 与 inferred 指向同一问题则合并为一条（标记实测+规则双命中）" |
| **D5** | §3.7.8 误报治理 | 治理措施从 3 条增至 **4 条**（新增"证据等级 + 等级上限"）；补"soar 静默不触发"这一类（非误报，是该报没报） |
| **D6** | §3.5 档位 + §3.7.9 报告 | 档位表补**三层覆盖范围对照**（谁回答什么、谁不能回答什么）；报告模板删掉 **soar 的 ★ 评分**（它给全表扫描打 100 分，放进报告会直接误导）；章节由「优化建议」拆为 **「待整改项(measured)」+「待确认项(inferred)」**；新增「没问题 vs 没查到问题必须分开说」规则 |

### 11.3 一个只有实测才能发现的坑：L0 同时是「OK」和「高危」

实测 14 个样本（`scripts/_probe_110_soar_severity.py`）：

| 实测样本 | `Item` | `Severity` | 真实性质 |
|---|---|---|---|
| 健康 SELECT | `OK` | **L0** | **伪建议** |
| `ALTER TABLE … DROP COLUMN` | `ALT.003` | **L0** | **真高危** |
| `ALTER TABLE … DROP INDEX` | `ALT.004` | **L0** | **真高危** |
| `TRUNCATE TABLE` | `SEC.001` | **L0** | **真高危** |
| `DELETE FROM` | `SEC.003` | **L0** | **真高危** |
| `SELECT *` | `COL.001` | L1 | 真问题 |
| `NOT IN` | `ARG.011` | L3 | 真问题 |
| `LIKE '%abc'` | `ARG.001` | L4 | 真问题 |
| `UNION` | `SUB.002` | L2 | 真问题 |
| `LIMIT 1000000,20` | `CLA.003` | L2 | 真问题 |
| `UPDATE` 无 WHERE | `CLA.015` | L4 | 真问题 |
| `DELETE` 无 WHERE | `CLA.014` | L2 | 真问题 |
| `ORDER BY` 无 WHERE | `CLA.001` | L4 | 真问题 |
| `WHERE user_id = '123'` | `OK` | **L0** | **应命中 `ARG.003` 但未命中**（静态模式无表结构） |

⇒ **过滤判据只能是 `Item`，绝不能是 `Severity`** ——
按 Severity 丢弃 L0 会误杀 `ALT.003` / `ALT.004` / `SEC.001` / `SEC.003` 四条真高危规则。

### 11.4 重新设计后的最终产出（实样）

新增 **§3.7.11 实样**：用同一条真实 SQL 完整渲染两份交付物 ——
① **分析报告**（六段式：基本信息 / 结论速览 / 待整改项 measured / 待确认项 inferred / 执行计划 / 附录）
② **整改单**（发给开发的 xlsx，**一行一个问题**，`证据等级` 必填列）。

结果：**5 行整改项**（3×P0 + 1×P1 + 1×待确认），每行带实测数字与可执行 SQL。
对照"没优化前"：沿用 soar 静态原始输出，这份整改单会是**一张空表**（`100 分 / OK`）。

### 11.5 顺带补掉的三个评审缺口（不改变方向，只消除漏洞）

| # | 缺口 | 修法 |
|---|---|---|
| **H1** | §9 红线 2 写「连接用**只读账号**」，但 §3.3 / §8.2 写「复用既有实例凭据通道，**不新建凭据存储**」—— **自相矛盾**（Archery 的实例账号是要执行工单的业务账号，本就有 DML/DDL 权限，不存在只读账号） | 改为：**不承诺只读账号**，把「不写生产库」明确归到**文本层防线**（分类器放行 → 加 `EXPLAIN` 前缀 → 只走 `engine.query()`），与红线 1 表述一致 |
| **H2** | §7.3「导出留痕」只写了"记什么"，没定**落点** | 落点 = 批次表新增 `export_log` JSONField（逐次追加：时间/导出人/格式/是否脱敏/条数/文件名），批次详情页倒序列出；**留痕不带业务数据** |
| **H3** | Phase 0.5 的统计口径依赖 `metrics_rules.py`，而它在 Phase 1 才建 —— **排序死锁** | Phase 0.5 用**一次性脚本先摸底**（刻意不入库），拿到阈值后 Phase 1 再实现正式规则文件；同步把"统计 L2 实际命中率 + 伪建议出现频率"纳入 0.5 范围 |

### 11.6 第四轮：134 dev 等价表 A/B 实测（推翻设计稿一处错误推断）

> 触发问题：**"这个 SQL 重新给我一个优化后建议"**。
> 设计稿 v7 里有一句"补索引后读取量会进一步放大，建议去掉三个备注列"——
> **没有实测支撑，且很可能是错的**。⇒ 在 134 dev 做 A/B。

**做法**：在 134 dev MySQL（8.0.22）复刻 prod 的 `agency_commission` ——
**结构逐字复制 prod 的 `SHOW CREATE TABLE`**（50 列 / utf8mb4_bin / ROW_FORMAT=DYNAMIC / 4 条原索引），
灌入 **98,634 行**，数据分布对齐 prod（`serial_no` 去重率 99.43% vs prod 99.42%、
三个 remark 列非空 0/98/49 行 vs prod 0/9/50 行）。

| 场景 | EXPLAIN | 耗时中位 | 相对现状 |
|---|---|---|---|
| **A 现状**：无索引 + SELECT 47 列 | `type=ALL` `key=NULL` `rows=96061` `Using where` | **224.16 ms** | 1.0× |
| B 无索引 + 裁掉 3 个 remark 列 | 同上 | 206.98 ms | 1.08× |
| **C 有索引 + SELECT 47 列** | `type=ref` `key=idx_serial_no` `rows=1` `filtered=100.0` | **0.88 ms** | **255.8×** |
| D 有索引 + 裁掉 3 个 remark 列 | 同上 | 0.79 ms | 282.9× |

**订正设计稿的一处错误推断（E1）**：v7 写"补索引后读取量会进一步放大，建议去掉三个备注列" ——
**实测证伪**：裁剪列只有 **7.7%（无索引）/ 9.6%（有索引）** 的收益，
因为 **InnoDB 回表读的是整行，不是按列读**。
⇒ 裁剪列可顺手做（那三列 99.94% 的行为 NULL），但**不能与加索引同优先级**；
真正的 **256 倍**收益在 DDL 上。已在 §3.7.11 实样与 §3.8.7 中订正。

**另外三条实测事实**

| # | 事实 | 影响 |
|---|---|---|
| **E2** | 目标 `serial_no = '2026-11_1372648483828072457reward'` 在 prod **实际 0 行** —— 但查询照样付出全表扫描代价（224 ms） | "查不到的单号"与"查得到的单号"成本一样 ⇒ 更该加索引 |
| **E3** | `serial_no` **格式三类并存**：`YYYY-MM-` 65%（64,225 行）/ `YYYYMM` 28%（27,846 行）/ `YYYY-MM_` 7%（6,563 行） | **不能用前缀索引**；若业务按月查必须 `LIKE '2026-11%'` ⇒ **走不了索引**，是比这条 SQL 更大的潜在坑，值得单列一条建议 |
| **E4** | prod 表 25.6 MB / 98,634 行 / 平均行长 397 字节；创建于 2026-06-09，**每月新增约 4,500 行** | 全表扫描成本线性增长 ⇒ 越晚加索引越贵 |

**平台层面的设计结论**：L1 指标规则命中"缺索引/全表扫描"类问题时，
建议文案里应带**实测的量级对比**，不能只给"建议加索引"一句 —— 这正是 `evidence_level=measured` 的价值。

**纪律**：A/B 全程在 134 dev 完成，`sqbench` 库跑完即 `DROP DATABASE` 清理；
**110 prod 未做任何 DDL、未建任何表**（只跑 `SHOW CREATE TABLE` / `EXPLAIN` / `information_schema` 只读查询）。

## 12. 本次产出

| 文件 | 说明 |
|---|---|
| `docs/designs/2026-12-22_slowquery-analysis-export-design.md` | 完整设计稿（MD） |
| `docs/designs/2026-12-22_slowquery-analysis-export-design.html` | 可视化速览（单文件自包含） |
| `docs/changelogs/2026-12-22_slowquery-analysis-export-design.md` | 本文件 |

**未入库**：本次未改任何产品代码、未改任何配置、未触碰 110 prod。
勘察用的只读探针脚本（`scripts/_probe_slowquery_env.py`、`scripts/_probe_djangoq_*.py`、
`scripts/_probe_110_soar_*.py`、`scripts/_probe_110_perfschema.py`、`scripts/_probe_110_user_sql_digest*.py`）刻意不入库。
