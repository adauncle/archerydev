# 慢查分析 Phase 1 —— L1 指标引擎 + L2 soar 静态 + 建议/报告机制 + 单条分析

> 日期：2026-12-22
> 类型：功能开发（新增独立 Django app）+ 顺带修 2 个上游缺陷
> 关联设计：`docs/designs/2026-12-22_slowquery-analysis-export-design.md`（§3.2 / §3.6 / §3.7 / §4 / §5 / §8 / §10 Phase 1）
> 验证环境：**134 dev**（唯一真跑场地）；**110 prod 零变更**

---

## 1. 本阶段交付什么

在 **134 dev** 落地 Phase 1 的全部内容：

| 项 | 内容 |
|---|---|
| app | `sql/extensions/slowquery_analyzer/`（常驻 Django app，参照 `sql/extensions/ddl_gh_ost/` 目录约定） |
| 数据模型 | `SlowQueryAnalysisBatch`（批次）+ `SlowQueryAnalysisItem`（单条结果） |
| L1 指标引擎 | `services/metrics_rules.py` —— 纯函数、无 IO，规则集按 Phase 0.5 实测结论落地 |
| L2 soar 静态 | `services/soar_parser.py` —— 读 `-report-type=json` 的 stdout → `json.loads` → 展平成 Suggestion |
| 语句分类器 | `services/classifier.py` —— sqlparse 六分类器 + 危险构造扫描（Phase 2 在线分析的前置红线） |
| 取数 | `services/collector.py` —— 复用 `sql/slowlog.py` 的同一套聚合口径，**触发时冻结指标快照** |
| 编排 | `services/engine.py` —— 按档位跑 L1 / L2，归一化 + 去重 + 等级映射 |
| 报告 | `services/reporter.py` —— **纯函数、无 IO**，输入固定 → 输出固定，可快照断言 |
| 端点 | `POST /slowquery/analysis/start_single/` + `GET /slowquery/analysis/item/<id>/` |
| 前端 | 慢日志**明细 tab** 行内「分析」按钮 + 报告弹窗（极简 markdown 渲染，不引第三方库） |

**本阶段不做**（后续阶段）：L3 在线 EXPLAIN（Phase 2）、批量分析 / TOP N / 进度页 / django-q 分片（Phase 3）、导出（Phase 4）、LLM（不做）。

---

## 2. 规则集（Phase 0.5 结论的直接落地）

只使用慢日志表里**有值**的指标列，阈值**分级**（P0/P1/P2）：

| 规则码 | 判据 | 级别 | 证据等级 |
|---|---|---|---|
| `M02_scan_amplify` | `Rows_examined_sum / max(Rows_sent_sum,1)` > 1e6 / 1e4 / 100 | P0/P1/P2 | measured |
| `M02b_zero_return` | `Rows_sent_sum = 0` 且 `Rows_examined_sum / ts_cnt > 1000` | P1 | measured |
| `M06_lock_wait` | `Lock_time_sum / Query_time_sum` > 0.5 / 0.1 | P0/P1 | measured |
| `M07_row_lock` | `Lock_time_pct_95` > 1.0s / 0.5s | P1/P2 | measured |
| `M08_slow_avg` | `Query_time_sum / ts_cnt` > 10 / 3 / 1 | P0/P1/P2 | measured |
| `M09_p95_slow` | `Query_time_pct_95` > 30 / 10 | P1/P2 | measured |
| `M10_heavy_freq` | `ts_cnt` > 100,000 / 10,000 | P1/P2 | measured |
| `M14_total_burn` | `Query_time_sum` > 86,400 / 3,600 | P0/P1 | measured |
| `M12_huge_in_list` | `max_in_list` > 1,000 / 100 | P1/P2 | measured |
| `M12b_long_stmt` | `sample_len` > 30,000 / 10,000 | P1/P2 | measured |
| `M13_big_payload` | `Bytes_sum / ts_cnt` > 100KB | P2 | measured |

> **被删的 5 条**（`M01` / `M03` / `M04` / `M05` / `M11`）**不实现** —— 判据列在慢日志表里恒为 NULL，
> 实现它们等于写永久空转的规则。

**L1 产出全部是 `evidence_level = measured`** ⇒ 可以进 P0。

---

## 3. soar 解析与噪声治理（Phase 0.5 E12 的落地）

- **输入**：原始 `sample`（**不是** `fingerprint` —— `?` 占位符会让 soar 一律 `ERR.000`）；
- **长度闸门 30,000 字符**：超限**不送 soar**，改由 M12b 给建议；
- **单条超时 30s**；
- **绝不带 `online-dsn` / `test-dsn`**（soar 的 online-dsn 模式会把线上库的数据表 COPY 到测试库并执行），
  单元测试对命令参数写死断言；
- **伪建议过滤在等级映射之前**，判据是 `Item`：
  - `Item == "OK"` —— 未命中任何规则（噪音）
  - `Item == "ERR.000"` —— soar 内置解析器解析不了这条 SQL（**比 OK 更危险，是误导性告警**）
  ⇒ 两条都丢弃，但**在报告里必须写明"soar 静态层未能解析该 SQL"**；
- **高频低价值规则降级**：命中 SQL 数 > 20% 的规则码（Phase 0.5 实测的 10 个）不在报告正文逐条列，
  只在附录汇总成"风格类提示 N 条"；
- **每条 SQL 建议数上限 5 条**：超出部分折叠成「另有 N 条同类提示」。

---

## 4. 语句分类器（红线前置）

`services/classifier.py`，**sqlparse，不靠正则**。六分类：`select` / `meta` / `write` / `ddl` / `other` / `reject`。

判定顺序固定：

```
① 原文含 /*!  → reject      （MySQL 特注释里的内容服务端会真执行，sqlparse 看不见）
② sqlparse.parse() 条数 != 1 → reject   （多语句必须拒绝，不能静默丢弃后面的）
③ 剥离注释后分类
④ 危险子句扫描 → reject
   INTO OUTFILE / INTO DUMPFILE / FOR UPDATE / LOCK IN SHARE MODE
   GET_LOCK() / SLEEP() / BENCHMARK()
⑤ get_type() 为 UNKNOWN 时用首 token 兜底（LOAD DATA / SHOW CREATE / CALL / EXPLAIN ANALYZE）
```

**本阶段只做分类，不连库**（L3 是 Phase 2）。但分类结果决定 `analysis_scope`，
写语句 / DDL 一律 `static_only`，报告里必须写明"未连库、仅静态分析"。

---

## 5. 报告结构（`reporter.py`，纯函数）

按设计稿 §3.7.9 的六段式：

```
# 慢 SQL 优化报告
## 一、基本信息      实例 / 库 / 指纹 / 时间窗 / 档位 / analysis_scope / 耗时
## 二、结论速览      P0/P1/P2 计数（按 evidence_level 分列）+ 一句话结论
## 三、待整改项      measured，按 P0 → P1 → P2 排序，每条带证据数字
## 四、待确认项      inferred，规则推断，**不直接算 P0**
## 五、执行计划      仅 L3 成功时（本阶段不产出）
## 六、附录          覆盖了哪些来源 / 未覆盖哪些来源及原因 / 全部慢日志指标 / soar 原始输出
```

**「没问题」与「没查到问题」必须分开说**：

| 实际情况 | 报告怎么写 |
|---|---|
| 全部来源都跑完且无命中 | 「未发现可自动判定的问题」+ 列出已覆盖来源 |
| 某层未覆盖 / 失败 | 写清楚「未覆盖（原因：…）」—— **不能**写"未发现问题" |
| soar 返回 `ERR.000` | 「soar 静态层未能解析该 SQL」—— **不能**说"soar 认为没问题" |
| 语句被分类器拒绝 | 如实写**拒绝原因**（如 `Maximum number of tokens exceeded`），不笼统说"被安全规则拦下" |

**报告里不出现 soar 的 ★ 评分** —— 实测它给一条全表扫描的 SQL 打 100 分。

---

## 6. 数据模型要点

按设计稿 §5.4（**状态只存一处**）：

- `Batch` 表**不设** `status` / `total` / `success` / `failed` 列 —— 全部由条目实时派生，
  避免"两处状态打架"；
- `Item.status` 落库（`pending` / `running` / `success` / `failed` / `skipped`）；
- 唯一约束 `(instance_name, checksum, batch)` —— checksum 是 SQL 指纹的 md5，**跨实例会重复**。

---

## 7. 端点与权限

| 方法 | 路径 | 权限 |
|---|---|---|
| POST | `/slowquery/analysis/start_single/` | `sql.slowquery_analyze` |
| GET | `/slowquery/analysis/item/<id>/` | `sql.menu_slowquery` |

新增 2 个权限码（`sql.slowquery_analyze` / `sql.slowquery_export`，后者 Phase 4 用），
写在 `sql/models.py::Permission.Meta.permissions` —— 上游文件，加 `## CUSTOM-MODIFIED` 注释头。

> **必须配套一条 `sql` app 的迁移**（`sql/migrations/0008_v0_slowquery_analyzer_perm.py`），
> 否则 `auth_permission` 里不会生成这两个权限码 —— 详见 §10 踩坑 ①。

---

## 8. 触碰的上游文件（6 个）

| 文件 | 改什么 | 为什么必须改 |
|---|---|---|
| `archery/settings.py` | `CUSTOM_SLOWQUERY_*` 配置项 + `INSTALLED_APPS` 注册 | 新 app 必须注册才建表 |
| `archery/urls.py` | include `slowquery/analysis/` 路由 | 新端点要有路由 |
| `sql/models.py` | `Permission.Meta.permissions` 加 2 条 | 权限码只能从这个表生成 |
| `sql/migrations/0008_*.py` | 新建（权限码落到 `auth_permission`） | 见 §10 踩坑 ① |
| `sql/templates/slowquery.html` | 明细 tab 行内「分析」列 + 报告弹窗 + markdown 渲染 | 慢日志页是上游模板，是本功能唯一入口 |
| `sql/slowlog.py` | ① 明细行补 `SQLId`(checksum) ② 修 `round(None)` 崩溃 | ① 行内分析必须按指纹取数 ② 见 §10 踩坑 ④ |

> 设计稿 §8.3 原先只列了 4 个上游文件；本阶段实测又新增 2 个：
> ① 明细行**没有 checksum**（行内分析无从下手）且明细分支有一个 `round(None)` 崩溃 ⇒ **必须再动 `sql/slowlog.py`**；
> ② 只改 `sql/models.py` 权限码不会落库 ⇒ **必须补一条 `sql` app 的迁移**。
> 合计 6 个，已同步回写设计稿 §8.3。

---

## 9. 验收结果（134 dev 真跑）

### 9.1 单元测试

`tests/test_slowquery_analyzer.py` —— **57 项全过**（`pytest --reuse-db`）：

| 覆盖 | 条数 |
|---|---|
| `reporter` 快照断言（六段式 / measured-inferred 分列 / 折叠 / 不出现评分 / 「没问题 vs 没查到问题」分开说） | 6 |
| L1 规则分级阈值 + 不依赖恒 NULL 列 | 8 |
| L2 soar：命令红线 / 伪建议过滤 / 降级 / 已知误报 / 等级映射 / 长度闸门 | 8 |
| 语句分类器（15 个分类样本 + 8 个拒绝样本 + scope 映射） | 17 |
| `engine` 编排（合并 / 降级 / 去重 / 被拒不调 soar） | 4 |
| `collector` 取数 SQL 口径 | 2 |
| 端点（参数校验 / 权限 / 落库 / 报告读取） | 6 |

### 9.2 端到端（dev 夹具 20 条慢 SQL 全量）

逐条跑 `collector → classifier → L1 → soar → reporter`，并**独立重算一遍指标数字**再逐条核对：

| 指标 | 结果 |
|---|---|
| 分析条目数 | 20 / 20 |
| **核对失败数** | **0**（指标数字全部一致、报告分节与排序全部正确、无非 measured 的 P0） |
| L1 建议总数 | 32 条 |
| soar 建议总数 | 8 条（`ARG.005` / `ARG.001` / `CLA.003` / `ARG.011` / `SUB.002` / `CLA.008` / `CLA.013`） |
| 分析范围 | full 17 / static_only 2（写语句）/ rejected 1（sqlparse 解析不了超长 IN 列表） |
| 最高等级 | P0 4 / P1 11 / P2 3 / 无 2 |
| 单条耗时 | 37 ~ 1,244 ms（soar 静态分析占大头） |

### 9.3 HTTP 层（走完整中间件栈）

**21 项全过**：页面渲染出报告弹窗 + markdown 渲染器 + 行内按钮 + 权限开关；
明细端点 **20/20 行都带 `SQLId`**；`start_single` 返回 `status=0` + `item_id`；
`item` 端点返回完整六段式报告、不含 soar 评分、如实写「L3 未覆盖」。

### 9.4 浏览器 E2E（真实 Chrome + 真实 gunicorn + 真实库）

见 §11 截图。明细 tab 行内有「分析」按钮 → 点击 → 报告弹窗渲染出六段式
（h3 子标题 / 表格 / 代码块 / 行内码 / 粗体齐全），页面无 JS 报错。

### 9.5 A/B 对照

| | 改前 | 改后 |
|---|---|---|
| 明细行有没有慢日志指纹 | **没有** —— `/slowquery/review_history/` 的行只有 `SQLText` / 耗时等字段，前端**拿不到 checksum** | 有 `SQLId`（checksum），行内分析才有取数依据 |
| 慢日志页能不能出优化结论 | **不能** —— 只能手工跳 `/slowquery_advisor/` 看 soar 原始报告（且不能沉淀、不能导出） | 明细行点「分析」即出结构化建议 + 六段式报告，落库可查 |
| 分析结果是否可追溯 | 无 | 批次 + 条目落库（`slowquery_analysis_batch` / `slowquery_analysis_item`），含指标快照与证据等级 |

---

## 10. 踩坑记录

### ① 只改 `models.py` 的权限码**不够**，必须补 `sql` app 的迁移

**现象**：在 `sql/models.py::Permission.Meta.permissions` 加了 `slowquery_analyze` / `slowquery_export`，
`manage.py migrate` 跑完、`manage.py check` 也过，但 `auth_permission` 表里**根本没有这两个权限码**。

**根因**：Django 的 `post_migrate → create_permissions` 读的是**迁移状态里的模型**
（`django_migrations` 记录的那份），不是 `models.py` 的当前代码。
只要 `sql` app 的迁移状态没跟着变，新增的权限码就不会被创建。

**修法**：补 `sql/migrations/0008_v0_slowquery_analyzer_perm.py`，做两件事：
1. `AlterModelOptions` —— 把迁移状态里 `permission` 的 options 同步成 `models.py` 的现状；
2. `RunPython` —— 幂等地显式 `get_or_create` 这两行（不依赖 post_migrate 的执行时机），可回滚。

ContentType 用 `sql | permission`，与既有 `menu_*` 权限码一致（admin 后台能搜到、能分配）。

> **没有这条迁移时的症状**：前端 `perms.sql.slowquery_analyze` 恒假（按钮不显示），
> 后端 `permission_required("sql.slowquery_analyze")` 恒 403 —— 表现为"功能完全没生效，但没有任何报错"。

> **为什么不用整体 `makemigrations sql`**：该 app 另有 **4 项与本次无关的既有迁移漂移**
> （`sqlexportworkflow.group_id/group_name`、`id` 字段、2 个 `workflow_type` choices），
> 整体生成会把别人的改动一起带进来 ⇒ 本次只手写这一条。

### ② `map_severity` 的 inferred 封顶判断写反了（LEVEL_RANK 是升序）

**现象**：单元测试断言 `map_severity("L0") == "P1"` 失败，实际返回 `"P0"`。

**根因**：`LEVEL_RANK = {"P0": 0, "P1": 1, "P2": 2}` 是**升序**（数字越小等级越高），
而封顶判断写成了 `if LEVEL_RANK[level] > LEVEL_RANK[INFERRED_MAX_LEVEL]` ——
"比 P1 差" 确实是 rank 更大，但**需要被封顶的是"比 P1 好"（rank 更小，即 P0）**。

**后果（如果不修）**：soar 的 `L0`/`L1`（`SEC.001` TRUNCATE / `ALT.003` 删列这类真高危）
会被标成 **P0**，直接违反设计稿 §3.7.7 的硬约束「`inferred` 一律不得进 P0」，
也会让条目的 `level` 字段虚高。

**修法**：`if LEVEL_RANK[level] < LEVEL_RANK[INFERRED_MAX_LEVEL]: level = INFERRED_MAX_LEVEL`，
并把"L0 承载三种语义（伪建议 / 真高危 / 风格）"的理由写进代码注释。

### ③ collector 用**数据库列名**去 `ORM.aggregate()` ⇒ FieldError；且 `Bytes_sum` 模型里根本没有

**现象**：端到端真跑时 20 条全部失败：
`FieldError: Cannot resolve keyword 'Query_time_sum' into field. Choices are: ... query_time_sum ...`

**根因（两层）**：

1. Django ORM 的 `aggregate()` 认的是**模型字段名**，不是数据库列名。
   慢日志表的列名是大写开头的 `Query_time_sum` / `Rows_sent_sum`，
   模型里却是 `query_time_sum` / `rows_sent_sum`（靠 `db_column` 映射过去）。
2. 更根本的是：**`Bytes_sum` 这一列模型里压根没有** ——
   模型只有 `bytes_max` / `bytes_median` / `bytes_min`，而且都是 `CharField`，
   而表里这三个是 `float`（`managed=False` ⇒ Django 不会去纠正模型）。

**修法**：`collector` 统一走**原始 SQL 聚合**（列名即表里的真实列名），并把 SQL 构造拆成纯函数
`build_aggregate_sql()` 便于单测。过滤口径保持与 `sql/slowlog.py::slowquery_review` 一致
（`hostname_max` + `ts_min BETWEEN` + 可选 `db_max`）。

### ④ 上游 `round(None)` 让**整个明细 tab 500**

**现象**：`/slowquery/review_history/` 直接 500：
`TypeError: type NoneType doesn't define __round__ method`

**根因**：`sql/slowlog.py` 的 MySQL 明细分支直接 `round(SlowRecord["QueryTimePct95"], 6)`，
而 `Query_time_pct_95` 是**可空列**。

**影响面（110 prod 实测）**：`mysql_slow_query_review_history` 109,857 行，
`Query_time_pct_95` **0 个 NULL** ⇒ **prod 当前不受影响**；但 134 dev 的样例数据有 NULL 行，
且新接入的实例也可能缺这列 ⇒ 属于**必须修的潜在缺陷**。

**修法**：与本文件其它分支（Redis 明细 / 统计 tab）的写法对齐，改成 `round(x, 6) if x else 0`。

### ⑤ dev 夹具的 `Query_time_pct_95` 与 prod 不一致（已对齐）

**现象**：dev 夹具 20 行里有 **9 行** `Query_time_pct_95` 为 NULL，而 prod 是 **0 行 NULL**。

**影响**：dev 上 `M09_p95_slow`（P95 长尾）这类依赖 pct_95 的规则测不到，
dev 的结论也代表不了 prod。

**修法**：只补 NULL 的行，值取 `max(median, avg) × 1.2`（p95 必然 ≥ 中位数，乘 1.2 留长尾空间），
由该行自己的数据推导、保证自洽。改动前的原始值备份在 dev 的 `/tmp/phase01_pct95_fill_backup.json`。
补完后 dev 的 0 NULL，与 prod 一致。

### ⑥ 134 dev 上 403 错误页的渲染链会把 MySQL 连接掐断

**现象**：pytest 里打 403 路径时，报 `MySQLdb.OperationalError: (2006, '')` + 事务被打成 broken。

**对照实验**：同款 perm 守卫的对照脚本 `tests/test_probe_403_upstream.py`（对**上游** `ddl_sync` 做同样测试）——
**行为完全一样**（同样 2006、同样事务坏）。
⇒ 这是 **dev 环境既有行为**（dev MySQL 装了 `connection_control` 插件），**不是本次改动引入**。

**修法（测试侧）**：权限用例改成**直接调被装饰的 view 函数**并断言抛 `PermissionDenied`，
不走 403 错误页渲染链 —— 既测到了守卫，又不受环境噪声影响。

### ⑦ bootstrap-table 的 `escape: true` 只作用于**取值**，formatter 的输出按原始 HTML 插入

读 `common/static/bootstrap-table/js/bootstrap-table.min.js`（v1.22.4）的 `initBody` 源码确认：

```js
h = ov.getItemField(t, i, r.options.escape, o.escape)     // 取值时按 escape 转义
u = ov.calculateObjectValue(o, r.header.formatters[n], [h, t, e, i], h)  // formatter 输出不再转义
```

⇒ 「分析」按钮的 `<button ...>` 会被原样插入 DOM，能正常渲染；
同时 SQL 正文经 `escape:true` 转义，不会被慢日志内容注入 HTML。

### ⑧ sqlparse 对超长 IN 列表直接抛异常（不是慢，是解析不了）

**现象**：dev 夹具里 42,042 字符 / 6,000 值 IN 列表那条被判 `rejected`。

**根因**：`sqlparse` 抛 `SQLParseError: Maximum number of tokens exceeded (10000)`。

**处理**：分类器接住异常并明确写明原因（不吞异常、不假装成功）。
该条**仍然跑了 L1**（M08 / M12 / M12b 照常命中），只是没做 soar 静态分析 ——
报告里如实写「未覆盖（原因：SQL 解析失败：Maximum number of tokens exceeded）」。

---

## 11. 交付物清单

| 类型 | 路径 |
|---|---|
| 新 app | `sql/extensions/slowquery_analyzer/`（含 `services/` 6 个模块 + `migrations/0001_initial.py`） |
| 上游改动 | `archery/settings.py` / `archery/urls.py` / `sql/models.py` / `sql/migrations/0008_*.py` / `sql/templates/slowquery.html` / `sql/slowlog.py` |
| 测试 | `tests/test_slowquery_analyzer.py`（57 项） |
| 文档 | 本文件 + `docs/designs/2026-12-22_slowquery-analysis-export-design.md`（§8.3 由 4 个上游文件补到 6 个） |
| 浏览器截图 | dev 浏览器 E2E 产出（明细表 + 报告弹窗），落在 dev 侧临时目录，不入库 |

---

## 12. 本阶段不动的东西

- **110 prod 零变更**（只做了一次只读探针：查 `Query_time_pct_95` 的 NULL 分布）；
- 不引入新的前端框架（慢日志页是 bootstrap-table + jQuery，报告弹窗用原生 jQuery + 一个极简 markdown 渲染函数）；
- 不复用 `sql/sql_tuning.py::exec_sql`（第 163 行真执行）；
- 不做 L3 在线 EXPLAIN / 批量 / TOP N / 导出（Phase 2/3/4）；
- 不动 `sql/sql_optimize.py::optimize_soar` 的 online-dsn 既有隐患（登记在案，不在本期范围）。
