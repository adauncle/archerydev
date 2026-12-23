# 慢查分析 Phase 2 —— L3 在线 EXPLAIN（默认档上线）

> 日期：2026-12-22
> 类型：功能开发（Phase 2，承接 `docs/changelogs/2026-12-22_slowquery-phase1-l1-l2-report.md`）
> 关联设计：`docs/designs/2026-12-22_slowquery-analysis-export-design.md` §3.6 / §3.7.4 / §3.7.5 / §3.7.6 / §10 Phase 2
> 验证环境：**134 dev**（唯一真跑场地）；**110 prod 零变更**

---

## 1. 本阶段交付什么

Phase 1 只做到 L2，报告第五段「执行计划」永远是空的。默认档是 `online`，
所以这一期把**在线 EXPLAIN 这条路做稳**，否则 Phase 3 的批量分析一开就在打生产。

| 项 | 内容 |
|---|---|
| EXPLAIN 改写器 | `services/explain_rewriter.py` —— **白名单式**，只做「加前缀」，不改写语义 |
| 在线层 | `services/online.py` —— 走 `sql/engines` 的只读通道取执行计划 + soar 解读 + 改写建议 |
| 写语句路线 | 写语句先经 soar `dml2select` 转成等价 SELECT，再对转出来的 SELECT 做 EXPLAIN |
| 三层超时 | ① 优化器 hint（8.0）② `max_execution_time=30000` 显式传参 ③ 分片 900s（随 Phase 3 django-q 交付） |
| 降级链 | L3 失败自动退到 L1+L2，报告里标注「在线分析失败，已降级」+ 失败原因 |
| 留痕 | 条目落库 `explain_plan`（JSONField）：执行计划行 + 解读 + 状态 + 耗时 + 降级原因 |
| 数据模型 | `SlowQueryAnalysisItem` 新增 `explain_plan`；`analysis_scope` 新增取值 `dml_to_select` |

**本阶段不做**：批量分析 / TOP N / 进度页 / django-q 分片（Phase 3）、导出（Phase 4）、LLM（永久不做）。

---

## 2. 红线复述：在线分析绝不执行写语句

设计稿 §3.6.1 的三条硬事实：

| 事实 | 出处 | 含义 |
|---|---|---|
| `engine.query()` 的连接是 `autocommit(True)` | `sql/engines/mysql.py:809` | 写语句一旦落进去**立即提交**，没有事务可回滚 |
| `engine.query()` 走 `cursor.execute(sql, parameters)` | `sql/engines/mysql.py:822` | 单条执行，但不能依赖这个当防线 |
| `engine.execute()` 会 `sqlparse.split` 后**逐条执行并 commit** | `sql/engines/mysql.py:1012-1018` | 这是工单执行路径，**分析路径绝对不能碰** |

⇒ 「分析器绝不执行写语句」**不能靠事务兜底**，必须在 SQL 文本进入执行通道之前就拦掉。
本阶段的三道闸门：

1. **分类器**（Phase 1 已有，`services/classifier.py`）：sqlparse 六分类 + 危险构造扫描，
   多语句 / `/*!` 特注释 / `INTO OUTFILE` / `FOR UPDATE` / `GET_LOCK` / `SLEEP` 一律 `reject`；
2. **改写器**（本阶段新增）：**白名单式**再校验一次 —— 首 token 必须是 `SELECT` / `WITH`，
   拒绝 `EXPLAIN ANALYZE`，拒绝 §3.6.4 全部危险构造；
3. **写语句转换**（本阶段新增）：写语句不是「直接拒」，而是先经 soar `dml2select` 转成**只读 SELECT**，
   再对转出来的 SELECT 做 EXPLAIN ⇒ **拿到执行计划，且不可能写数据**。

> **一致性原则（设计稿 §3.6.2.2）**：送进 EXPLAIN 的文本**必须就是分类器审计过的那一份**
> （剥离注释后的 SQL），不是「原文加前缀」——
> 否则 MySQL 特注释 `/*! … */` 的内容会被原样交给服务端。

---

## 3. EXPLAIN 改写器（`services/explain_rewriter.py`）

纯函数、无 IO、可单测。输入是分类器产出的 `stripped_sql`，输出是 `(explain_sql, reason)`。

```
① 首 token 必须是 SELECT / WITH（白名单）   —— 不在白名单 → 拒绝
② 含 EXPLAIN ANALYZE（大小写不敏感）        —— → 拒绝（MySQL 8.0.18+ 会真执行）
③ 危险构造扫描（复用 classifier.scan_dangerous）—— → 拒绝
④ 通过 → "EXPLAIN " + sql          ← 只加前缀，不改写语义、不动内容
```

> `SHOW` / `DESC` 归 `meta` 类：**不加 EXPLAIN 前缀**（`EXPLAIN SHOW` 不是合法语法），
> 走「只读直查」通道。

---

## 4. 三层超时

| 层 | 手段 | 生效范围 | 本阶段状态 |
|---|---|---|---|
| ① hint | `/*+ MAX_EXECUTION_TIME(30000) */` | MySQL **8.0+**（5.7 不认这个 hint） | ✅ 交付 |
| ② session | `engine.query(..., max_execution_time=30000)` → `set session max_execution_time=30000` | MySQL 5.7+ | ✅ 交付 |
| ③ 分片 | django-q 分片整体 900s | 批量场景 | ⏳ **随 Phase 3 交付**（本阶段同步执行，不分片） |

soar 子进程另有独立超时（`CUSTOM_SLOWQUERY_SOAR_TIMEOUT`，默认 30s），不与前两层混算。

---

## 5. 写语句的只读在线分析路线（dml2select）

```
UPDATE t SET x=1 WHERE id=1
   ↓ soar -report-type=rewrite -rewrite-rules=dml2select
select * from t where id=1          ← 只读
   ↓ 本地 EXPLAIN 改写器
EXPLAIN select * from t where id=1
   ↓ 只读连接
执行计划拿到，且零副作用
```

- 条目 `analysis_scope = "dml_to_select"`（区别于普通 `full`）；
- 报告里注明「写语句已转成等价 SELECT 后分析，原语句未被执行」；
- 转换失败（soar 解析不了）→ 退回 `static_only`，条目仍出报告；
- **语义局限必须如实标注**：`UPDATE t SET x=1 WHERE id=1` → `select * from t where id=1`，
  **WHERE 条件等价，但 SELECT 的列不等于 UPDATE 的 SET 列** ⇒
  执行计划能反映「WHERE 走了什么索引、扫了多少行」，**不能反映 SET 列的宽度代价**。

---

## 6. 执行计划解读（explain-digest）—— **实测订正设计稿**

设计稿 §3.7.4 写的是「输入是 EXPLAIN 的表格文本」，未说清是哪种表格。
**2026-12-22 在 134 dev 实测三种输入形态**：

| 输入形态 | soar `-report-type=explain-digest` 输出 |
|---|---|
| **MySQL CLI 竖线表格**（`+---+` 边框） | ✅ **560 字节** —— `## Explain信息` 表格（多出 `scalability` 列）+ `### Explain信息解读` + `### 原始执行计划` |
| MySQL CLI 纵向（`\G` 风格） | ✅ 566 字节 —— 同上，但 `scalability` 列缺失 |
| **Markdown 表格**（`| --- |`） | ❌ **空输出（1 字节）** |

⇒ **本实现采用竖线表格**（信息最全、带 `scalability` 可扩展性评级）。
`online.py` 里自己把 `engine.query()` 返回的 `column_list` + `rows` 渲染成竖线表格喂给 soar，
**不依赖 mysql 命令行客户端**。

`☠️ O(n)` 这类可扩展性评级与 `Using filesort` / `Using temporary` 的告警
**只有 online 档能给出** —— 慢日志表的 `Full_scan_cnt` / `Tmp_table_on_disk_cnt` /
`Filesort_on_disk_cnt` 在 prod 恒为 NULL（Phase 0.5 实测），对应的 L1 规则已删。

---

## 7. 改写建议 SQL（soar rewrite 逐条规则）

设计稿 §3.7.5 实测过的一条坑：**`-rewrite-rules` 一次传多条规则时会返回 `<nil>`**
⇒ **必须逐条规则单独调用**（每条一次 soar 进程）。

本阶段采用的规则白名单（**全部不需要连库**）：

| 规则 | 作用 | 实测输出（134 dev） |
|---|---|---|
| `or2in` | `OR` 等值条件改 `IN` | `select id from t_order where user_id in (1, 2)` ✅ |
| `dml2select` | 写语句转只读 SELECT | `select * from t_order where id = 1` ✅ |
| `having` | `HAVING` 条件下推 | 见 soar 自带示例 ✅ |
| `orderbynull` | 去掉 `GROUP BY` 后的 `ORDER BY` | ✅ |
| `distinctstar` | `SELECT DISTINCT *` 去重 | ✅ |

> ⚠️ **设计稿 §3.7.5 表格里的 `rmparenthesis` 在 soar 0.11.0 的 rewrite 规则列表里不存在**
> （`-list-rewrite-rules` 实测输出：dml2select / star2columns / insertcolumns / having /
> orderbynull / unionall / or2in / dmldorderby / distinctstar / standard / mergealter /
> alwaystrue / countstar / innodb）⇒ 本阶段不写这条规则。
> `star2columns` 需要列名（要连库），本期不纳入白名单。

改写结果**单独作为建议产出**（`source=soar_online`、`rule_code=REWRITE.<规则>`），
不硬塞进已有建议 —— soar 的 rewrite 输出**不带规则码**，硬配对就是造假。

---

## 8. 降级链与留痕

| L3 结果 | 条目状态 | `analysis_scope` | 报告 |
|---|---|---|---|
| 成功 | success | `full` / `dml_to_select` | 第五段给出执行计划 + 解读 |
| 失败（连不上 / 超时 / EXPLAIN 报错） | **success**（L1+L2 仍有效） | 不变 | 第五段写「在线分析失败，已降级」+ 原因；附录来源表标「未覆盖（原因：…）」 |
| 写语句转不出来 | success | `static_only` | 同上 |

降级**不吞掉失败**：失败原因进 `explain_plan.degrade_reason` + 条目 `error_message`（留痕）。

---

## 9. 触碰的上游文件

| 文件 | 改什么 | 为什么必须改 |
|---|---|---|
| `archery/settings.py` | 加 `CUSTOM_SLOWQUERY_L3_TIMEOUT`（EXPLAIN 超时，默认 30000ms）/ `CUSTOM_SLOWQUERY_L3_REWRITE_RULES`（改写规则白名单） | 配置走环境变量，不硬编码 |
| `sql/templates/slowquery.html` | 明细行内「分析」按钮多一个「引擎档位」选择（static / online） | Phase 1 固定 static，Phase 2 要能选 online |

**不新增上游文件**：`sql/migrations/0008_*` 已在 Phase 1 落地，本阶段新增的迁移在
**本 app 内**（`sql/extensions/slowquery_analyzer/migrations/0002_*`），不碰上游迁移目录。

---

## 10. 验收结果（134 dev 真跑）

> 2026-12-23 全部在 **134 dev** 真跑完成；**110 prod 零变更**。

### 10.1 单测

| 套件 | 项数 | 结果 |
|---|---|---|
| `tests/test_slowquery_l3.py`（Phase 2） | 44 | ✅ 全过 |
| `tests/test_slowquery_analyzer.py`（Phase 1 回归） | 57 | ✅ 全过，无回归 |

### 10.2 端到端（20 条夹具慢 SQL）

| 指标 | 结果 |
|---|---|
| 出执行计划 | **19 / 20** |
| 出 soar 解读 | **19 / 20** |
| static 档出执行计划（**A/B 对照**） | **0 / 20** ⇒ online 档的成果确实来自连库，不是静态层 |
| 写语句转只读（`dml_to_select`） | 2 条 |
| rejected | 1 条（`0b1a4603`，42,042 字符 IN 列表 —— sqlparse token 数超 10000，分类器如实写明原因） |
| 单条耗时 | online 138 ~ 4,096ms；static 37 ~ 1,459ms |

### 10.3 写语句零副作用（分析前后逐表比对）

6 张表（`t_order` / `t_user` / `t_big_table` / `agency_commission` / `t_black` / `t_order_archive`）
的 `COUNT(*)` / `CHECKSUM TABLE` / `information_schema.tables.table_rows` **三项前后全等** ⇒
在线分析只读、不改数据。

> 唯一一项**证据不可得**：`performance_schema.events_statements_history` 在 8.0.22 **没有 `db_name` / `SQL_TYPE` 列**
> （改用 `CURRENT_SCHEMA` / `SQL_TYPE` 仍报 1054）⇒ 写事件计数查不到。
> 这是**证据缺失**，不等于「写事件为 0」，如实记在这里。

### 10.4 降级链

坏实例（`tmp_probe_inst` → host `h`）⇒ `engine_used=static` + 报告写「在线分析失败，已降级为静态分析：
`(2005, "Unknown MySQL server host 'h' (2)")`」+ 附录来源表标「未覆盖（原因：…）」。

### 10.5 HTTP 层（完整中间件栈的 test client）

**27 / 27 全过**：页面有档位选择器（默认 online）→ `start_single` → 报告第五段有执行计划表格 + soar 解读 →
`explain_plan` 落库（status/plan/digest）→ static 档无执行计划 → 写语句 `dml_to_select` → 降级链。

### 10.6 浏览器 E2E（gunicorn 真实进程 + Chrome）

**21 / 21 全过**：工具栏档位选择器可见且默认 online → 明细行内「分析」按钮 → 报告弹窗第五段渲染出
**EXPLAIN 原始表格 + soar 解读表格** → 切 static 档后第五段写明「本次未产出执行计划」→ 无 JS 报错。

### 10.7 ★ 应用用户下的验证（关键）

134 dev 的 gunicorn 以 **`archery`** 用户运行，而 `manage.py shell` 是 **root** ⇒
**两者的 soar 输出不一样**（root 能写 soar 的日志文件，应用用户不能）。
⇒ 第 11 节的踩坑 5、6 两项**只有在应用用户下才复现**。

以 `su -s /bin/bash archery -c ...` 重跑全链路后确认：

| 检查项 | 结果 |
|---|---|
| 报告第五段含 `permission denied` / `soar.log` | ❌ 不含（噪声已剔除） |
| 报告全文 `permission denied` 出现次数 | 2（**只在附录的「异常记录」里**，供 DBA 查环境） |
| 改写类建议条数（假建议） | **0 条**（改前每条 SQL 凭空多 3~4 条） |
| 真改写仍被识别（`WHERE user_id = 1 OR user_id = 2`） | ✅ 仍产出 `REWRITE.or2in` → `where user_id in (1, 2)` |
| 写语句链路的 `dml2select` 输出 | 干净（改前会被噪声污染成坏 SELECT） |

---

## 11. 踩坑记录

### 11.1 分类器漏拦 `EXPLAIN ANALYZE`

- **症状**：`EXPLAIN ANALYZE SELECT ...` 被归成 `meta` 类 —— 而 MySQL 8.0.18+ 的 `EXPLAIN ANALYZE` 会**真执行**这条语句。
- **根因**：Phase 1 的分类器只判了多语句 / `/*!` / 危险构造，**没判 `EXPLAIN ANALYZE`**。
- **修法**：分类器新增拒绝；改写器把该检查**提到 SELECT 判定之前** ——
  `EXPLAIN ANALYZE SELECT ...` 的 `get_type()` 是 `UNKNOWN`，先判 SELECT 会给出「不是只读 SELECT」这种驴唇不对马嘴的原因。
- **证据**：设计稿 §3.6.8 样本矩阵第 12 项（`EXPLAIN ANALYZE UPDATE t SET x=1` ⇒ reject）。

### 11.2 `MysqlEngine.server_version` 污染连接（1046）

- **症状**：EXPLAIN 报 `1046 No database selected`。
- **根因**：`server_version` 属性内部是 `self.get_connection()` —— 建的是一条**不带默认库**的连接，
  而且**缓存在 `self.conn`** 里；同一个 engine 随后 `query(db_name="appdb")` 时 `get_connection` **直接返回那条连接**。
- **修法**：**先用 `db_name` 建好连接**再读版本 ⇒ 版本探测复用这条「带库的」连接，不污染后面的查询，也不多开连接。
- **位置**：`online._server_version()`。

### 11.3 soar `explain-digest` 解析不了 id 为空的行（**静默失效**）

- **症状**：soar `rc=0`、**stdout 0 字节**、**不报错** —— 极易被当成「soar 坏了」。
- **根因**：UNION 查询的 EXPLAIN 里有一行 `select_type = 'UNION RESULT'`，它的 **id 是空的** ⇒ soar 整张表都解析不出来。
- **实测三种输入**（134 dev）：

  | 输入 | soar 输出 |
  |---|---|
  | 原样（id 空） | ❌ 0 字节 |
  | **id 补行号** | ✅ 1,115 字节（含 UNION RESULT 行的 `Using temporary` 告警） |
  | 去掉 id 空行 | ⚠️ 865 字节（**丢了** UNION RESULT 行 ⇒ 丢了该行的告警） |

- **修法**：选「补行号」（信息不丢）；**报告里展示的仍是原始行** ⇒ 不掩盖 MySQL 的真实输出。

### 11.4 hint 插入丢了 SELECT 与 hint 之间的空格

- **症状**：`select/*+ MAX_EXECUTION_TIME(30000) */ ...` —— MySQL 把它当普通注释，**hint 直接失效**。
- **修法**：`re.sub(r"^(\s*select\b)", r"\1 " + hint + " ", text)` ⇒ 产出 `select /*+ ... */`。

### 11.5 soar 自身的日志噪声混进 stdout ⇒ 报告污染 + 假改写建议

**另立 changelog**：`docs/changelogs/2026-12-23_slowquery-soar-stdout-noise.md`

一句话：soar 打不开自己的日志文件（应用用户对 `/opt/archery/bin/` 没写权限）⇒ 往 stdout 写一行报错 ⇒
报告正文出现环境报错 + 「有没有真改写」的判定被带偏 ⇒ 假建议。修法是在 `_run()` 单点过滤。

### 11.6 「纯格式差异」被当成「真改写」⇒ 假改写建议

**另立 changelog**：`docs/changelogs/2026-12-23_slowquery-rewrite-false-positive.md`

一句话：`normalize_sql()` 只折叠空白 + 转小写，**没忽略逗号后的空格与标识符反引号** ⇒
soar 原样回显也被判成「改写了」⇒ 每条 SQL 凭空多 3 条建议。修法是归一化时忽略纯格式差异，
且**字符串字面量整个摘出来保护**（字面量里的空格/大小写是语义的一部分）。

### 11.7 ★ 用 root 跑探针，复现不出应用用户才有的问题

- **症状**：前几轮端到端（20 条夹具 / HTTP 层 27 项）**全部「干净」**，噪声却在浏览器 E2E 的真实报告里出现。
- **根因**：验证脚本走 `manage.py shell`（**root**），而 gunicorn 跑在 **`archery`** 用户下 ⇒
  root 能写 `/opt/archery/bin/soar.log`（soar 不报错），应用用户不能（soar 报错）。
- **教训**：**验证必须用与应用进程相同的用户跑**。
  修法：加一个以 `archery` 用户跑端到端的脚本（`scripts/_run134_as_archery.py`），并把它列为收尾必跑项。


---

## 12. 本阶段不动的东西

- **110 prod 零变更**（只做只读探针）；
- 不碰 `sql/sql_tuning.py::exec_sql`（第 163 行真执行），只借它的 `sqlplan()` 思路；
- 不碰 `sql/sql_optimize.py::optimize_soar` 的 online-dsn 既有隐患（登记在案，不在本期范围）；
- 不做批量 / TOP N / 进度页 / django-q 分片（Phase 3）、导出（Phase 4）、LLM（永久不做）。
