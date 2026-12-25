# 慢查日志分析与导出设计

> 日期：2026-12-22
> 状态：设计稿（待评审）—— **本文只出设计，不含实现**
> 关联：Archery v1.14.0 二次开发项目；参照物 = gh-ost 碎片回收（`sql/extensions/ddl_gh_ost/`）的"批次 + 进度页 + 派生状态"模式、`sql/extensions/ddl_sync/` 的 openpyxl 导出模式

---

## 1. 问题与目标

### 1.1 现状

Archery 已经具备慢查日志的**采集与展示**能力，但止步于"看"：

```
pt-query-digest --review/--history  →  Archery 库
   mysql_slow_query_review            (指纹表, prod 6,671 行)
   mysql_slow_query_review_history    (明细/指标表, prod 109,857 行)
                    ↓
/slowquery/  页面的两个 tab
   ├─ 慢日志统计  sql/slowlog.py::slowquery_review
   │    日志统计时间 / 数据库名 / SQL 语句 / 执行总次数 / 执行总时长 /
   │    平均执行时长 / 扫描总行数 / 返回总行数
   └─ 慢日志明细  sql/slowlog.py::slowquery_review_history
```

已有的"优化"入口只有一条，且是**手工搬运式**的：

```
慢日志明细 tab → 勾选 1 条 → 点「获取优化建议」
   → sessionStorage 存 sql_content / db_name / instance_name
   → location.href = '/slowquery_advisor/'   ← 跳到另一个页面
   → 该页提交 /slowquery/optimize_soar/  → 调 soar 二进制出 markdown
```

### 1.2 痛点

| 痛点 | 具体表现 |
|---|---|
| **不能批量** | 一次只能看 1 条 SQL。TOP 20 慢 SQL 要点 20 次、看 20 个页面 |
| **不能沉淀** | 分析结果只在浏览器 sessionStorage 里，关页面即丢；下次看同一条 SQL 要重跑一遍 |
| **不能交付** | 拿不出"给开发的整改材料"。现有导出是 bootstrap-table 的 `showExport`（导 CSV/JSON/XML），只有 SQL 文本，**没有建议** |
| **建议缺位** | soar 报告是原始 markdown dumped 到页面，DBA 还要自己读、自己翻译成人话、自己写整改单 |
| **看不到全局** | 不知道"这批慢 SQL 里哪 3 条最该先改" |

### 1.3 目标

1. **一键批量分析**：在慢日志页勾选 N 条 → 点一个按钮 → 后台批量分析 → 进度可见 → 结果入库；
   另提供**「分析 TOP N」**快捷入口（按执行次数倒序取前 N 条），两条入口走同一批次链路；
2. **单条也能分析**：明细行内点「分析」即出报告；
3. **导出带建议**：每条 SQL 后面跟着它自己的优化建议 / 报告，导出物能直接发给开发整改；
4. **可追溯**：分析结果落库，同一条 SQL 再次分析能对比新旧；
5. **碰生产但可控**：默认档位是 `online`（会连生产实例做 EXPLAIN），
   由四道闸兜住 —— 本地 EXPLAIN 改写（不执行原 SQL）、三层超时、配额（单批 ≤100 / 每实例并发 1）、
   失败即降级（退回离线规则 + 静态分析，不阻塞整批）。

### 1.4 非目标（本期明确不做）

- 不改慢日志的**采集链路**（pt-query-digest 脚本不动、`mysql_slow_query_review*` 表不动）；
- 不做慢日志的**自动归因**到代码/工单（不接 APM、不接 trace）；
- 不做**自动改 SQL 并回写**（只出建议，改不改由开发决定）；
- **不做 LLM 深度报告**（L4 本期不实现，§3.4）；
- 不做**人工审核流**（分析结果可直接导出；`reviewed_by/comments` 字段留着供后续）；
- 不做慢日志的**历史趋势预测**。

---

## 2. 总体方案

### 2.1 主流程

```
┌─ 慢日志统计 tab ────────────────────────────────────────────────┐
│  [☑] SELECT ... FROM t1 WHERE ...        ← 勾选（复用现有表格）  │
│  [☑] SELECT ... FROM t2 JOIN ...                                │
│                                          [一键分析 N 条]         │
└──────────────────────────┬───────────────────────────────────────┘
                           │ POST /slowquery/analysis/start/
                           ▼
              ┌── 建批次 SlowQueryAnalysisBatch（快照 SQL 清单 + 指标）
              │   + 建条目 SlowQueryAnalysisItem（每条一行，status=pending）
              │   + 按 SHARD_SIZE 切片
              ▼
              async_task(shard_worker, batch_id, shard_index, timeout=…)
                    │  django-q2 队列（redis broker，workers=4）
                    ▼
              ┌── 逐条处理（每条独立 try/except）
              │     ├─ L1 内置规则引擎（文本 + 指标，零依赖）
              │     ├─ L2 soar 静态分析（可选）
              │     ├─ L3 soar 在线 EXPLAIN（默认档；失败自动降级回 L1+L2）
              │     └─ L4 LLM 综述（本期不做）
              │     → 每条处理完立即落库（进度实时可见）
              │     → 条目 status = success / failed
              └── 批次终态由「所有条目终态」派生（不落库，见 §5.4）
                           │
                           ▼
┌─ 慢日志页第三个 tab「分析报告」───────────────────────────────┐
│  批次列表（进度条 / 成功失败数 / 引擎档位 / 耗时）              │
│    └─ 批次详情：条目表（SQL / 指标 / 等级 / 建议摘要 / 报告）     │
│         └─ 报告弹窗：完整 markdown 报告 + 建议明细              │
│  [导出整改单 ▾] xlsx / csv / markdown / html                  │
└───────────────────────────────────────────────────────────────┘
```

### 2.2 分层职责

| 层 | 职责 | 产出 |
|---|---|---|
| 采集层（不动） | pt-query-digest → `mysql_slow_query_review*` | 指纹、样例、指标 |
| 取数层 | 复用 `sql/slowlog.py` 的查询口径 | SQL 指纹 + 慢日志指标快照 |
| 引擎层（新增） | L1/L2/L3/L4 建议生成 | 结构化建议 + Markdown 报告 |
| 存储层（新增） | 批次 + 条目两张表 | 可追溯、可导出 |
| 展示层 | 慢日志页第三个 tab + 进度页 | 报告、进度、导出入口 |

---

## 3. 建议引擎（分层 + 降级）

### 3.1 为什么分层

慢日志优化的建议有三个来源，风险等级完全不同：

| 层 | 来源 | 要连生产库吗 | prod 现状 | 风险 |
|---|---|---|---|---|
| **L1** | 内置规则引擎（SQL 文本 + 慢日志指标） | 否 | 纯 Python，**零依赖** | 零 |
| **L2** | soar 静态分析（不传 `online-dsn`） | 否 | soar 0.11.0 已装 | 零 |
| **L3** | soar 在线分析（传 `online-dsn`，真 EXPLAIN）/ SqlTuning | **是** | soar 已装、soar_test_dsn 已配 | 中 |
| **L4** | LLM 综述（OpenAI 兼容接口） | 否，但 **SQL 出库** | **本期不做**（§3.4） | 高 |

**默认档位 = L1 + L2 + L3（`online`，已拍板）** —— 默认路径会连生产实例做 EXPLAIN，
因此 §3.3 的硬约束（本地 EXPLAIN 改写、禁 `EXPLAIN ANALYZE`、三层超时、降级链）
与 §9 的配额是**硬要求，不是建议**。L4 本期不做。

### 3.2 L1 内置规则引擎（主力）

L1 **不需要连任何数据库**（静态档），全部输入来自已经在 Archery 库里的两张慢日志表；
online 档额外从目标实例的 `performance_schema` 取 digest 指标（§3.8.4）。

- **文本输入分两路，不能混用**（Phase 0.5 实测，重要）：
  - **指标层 / 文本结构层**用 `SlowQuery.fingerprint`（pt-query-digest 归一化后的 SQL，字面量已被替换成 `?`）
    —— 指纹足够做"语句长度 / IN 列表规模 / 子句形态"这类**与字面量无关**的统计；
  - **soar 层（L2）必须用原始 `SlowQuery.sample`** ——
    实测把 `fingerprint` 喂给 soar **一律返回 `ERR.000`**（`?` 占位符让 soar 自带的解析器直接失败），
    **fingerprint 不是 soar 的输入**。
- **指标输入**：`mysql_slow_query_review_history` 的聚合值
  **+ `performance_schema.events_statements_summary_by_digest`（仅 `online` 档）**。
- **聚合口径（Phase 0.5 修正）**：一条指纹可能出现在**多个 hostname / 多个库**下
  （prod 实测：6,670 条指纹里 **439 条跨多个 hostname**、54 条跨多个库；
  history 表按 `(checksum, hostname_max, db_max)` 分组有 **7,622 组**）。
  ⇒ 指标必须**按 `checksum` 汇总**（SUM 列求和、MAX 列取最大），
  **不能**按 `(checksum, host, db)` 分组后用 `checksum` 做 dict key ——
  那会"后写覆盖先写"，把其余分组的指标丢掉（本项目第一版导出踩过这个坑）。

##### 3.2.1 L1 的定位：只做「指标驱动」，文本反模式交给 soar

> **实测发现（2026-12-22，prod 实跑）**：soar 0.11.0 的启发式规则有 **125 条**（18 个域：
> COL 19 / CLA 16 / ARG 12 / KEY 10 / FUN 9 / RES 9 / JOI 8 / TBL 8 / SUB 6 / ALT 4 / KWR 4 /
> LIT 4 / STA 4 / ALI 3 / DIS 3 / SEC 3 / LCK 2 / GRP 1），
> **几乎覆盖了所有常见的 SQL 文本反模式**，而且每条都自带中文标题、中文说明、反例和严重级别。
>
> ⇒ 原设计里"自研 12 条 L1 文本规则"的做法**等于重造轮子**，已废弃。
> L1 重新定位为 **指标驱动**：**只产出 soar 看不到、只有慢日志数据才能回答的建议**。

对照（说明为什么文本规则不用自研）：

| 原自研规则 | soar 已有对应 | 结论 |
|---|---|---|
| R01 `SELECT *` | `COL.001` | soar 覆盖 |
| R02 `NOT IN` | `ARG.011` | soar 覆盖 |
| R03 LIKE 前置通配符 | `ARG.001` | soar 覆盖 |
| R04 `OR` 多分支 | `ARG.008` | soar 覆盖 |
| R05 `ORDER BY` 无 LIMIT | `CLA.009` 等 | soar 覆盖 |
| R06 深分页 | `CLA.003` | soar 覆盖 |
| R07 隐式类型转换 | `ARG.003` | soar 覆盖 |
| R08 JOIN 缺关联条件 | `JOI.*` | soar 覆盖 |
| R09 `UNION` 去重 | `SUB.002` | soar 覆盖 |

##### 3.2.2 指标规则清单（L1 的全部内容）

> **⚠️ 前置：慢日志表只有 31 个指标列可用（Phase 0.5 全量核对，2026-12-22）**
>
> prod 的 `mysql_slow_query_review_history` 共 **102 列**，其中数值列 **94 个**；
> 但**只有 32 个列有值**（`id` + `ts_cnt` + `Query_time_*` / `Lock_time_*` / `Rows_sent_*` /
> `Rows_examined_*` / `Bytes_*` 各 6 个），
> **另外 62 个数值列全表 109,857 行恒为 NULL**：
> `Full_scan_*` / `Full_join_*` / `Tmp_table_*` / `Tmp_table_on_disk_*` / `Filesort_*` /
> `Filesort_on_disk_*` / `QC_Hit_*` / `Rows_affected_*` / `Rows_read_*` / `Merge_passes_*` /
> `InnoDB_IO_r_ops_*` / `InnoDB_IO_r_bytes_*` / `InnoDB_IO_r_wait_*` /
> `InnoDB_rec_lock_wait_*` / `InnoDB_queue_wait_*` / `InnoDB_pages_distinct_*`。
>
> 根因：采集脚本是 `pt-query-digest`（`src/script/analysis_slow_query.sh`），
> 而这批实例用的是 **native MySQL 慢日志**（不是 Percona 扩展格式）——
> 慢日志里压根没有 `full_scan` / `tmp_disk_tables` / `InnoDB_*` 这些字段，
> pt-query-digest 拿不到 ⇒ review/history 的对应列全 NULL。
>
> ⇒ **判据只能建在有值的 31 个指标列上。**
> 依赖 NULL 列的规则不是"命中率偏低"，是**永远零命中**，必须删（见下表）。

**规则表（v3 口径 + 分级阈值；命中率为 prod 6,670 条真实指纹上的实测值，
多档时按「命中该档**及以上**」的累计口径列示）**

| 规则码 | 判据（指标 + 阈值） | 实测命中 | 建议内容 | 级别 | 来源 |
|---|---|---|---|---|---|
| M02_scan_amplify | `Rows_examined_sum / max(Rows_sent_sum,1)` > 1e6 / > 1e4 / > 100 | 13.24% / 41.80% / 62.01% | 扫描放大比 {ratio}：扫 {exam} 行只回 {sent} 行 | P0 / P1 / P2 | 指标层 |
| M02b_zero_return | `Rows_sent_sum = 0` 且 `Rows_examined_sum / ts_cnt > 1000` | 5.22% | 平均每次扫描 {n} 行却一行未返回 | P1 | 指标层 |
| M06_lock_wait | `Lock_time_sum / Query_time_sum` > 0.5 / > 0.1 | 1.17% / 5.28% | 锁等待占总耗时 {x}%（{lt}s / {qt}s） | P0 / P1 | 指标层 |
| M07_row_lock | `Lock_time_pct_95` > 1.0s / > 0.5s | 2.14% / 2.38% | 锁等待 P95 {x}s，热点行/热点事务 | P1 / P2 | 指标层 |
| M08_slow_avg | `Query_time_sum / ts_cnt` > 10 / > 3 / > 1 | 24.54% / 43.51% / 79.49% | 平均耗时 {x}s（执行 {n} 次） | P0 / P1 / P2 | 指标层 |
| M09_p95_slow | `Query_time_pct_95` > 30 / > 10 | 22.50% / 35.49% | P95 耗时 {x}s，存在长尾 | P1 / P2 | 指标层 |
| M10_heavy_freq | `ts_cnt` > 100,000 / > 10,000 | 2.16% / 5.40% | 执行 {n} 次，累计 {x} 秒 | P1 / P2 | 指标层 |
| M14_total_burn | `Query_time_sum` > 86,400 / > 3,600 | 2.05% / 13.90% | 累计占用 {x} 万秒 | P0 / P1 | 指标层 |
| M12_huge_in_list | `max_in_list` > 1,000 / > 100 | 2.19% / 3.78% | IN 列表约 {n} 个值（语句 {len} 字符） | P1 / P2 | 文本结构层 |
| M12b_long_stmt | `sample_len` > 30,000 / > 10,000 | 2.08% / 10.37% | 语句长度 {n} 字符 | P1 / P2 | 文本结构层 |
| M13_big_payload | `Bytes_sum / ts_cnt` > 100KB | 1.71% | 平均每次返回 {n} 字节 | P2 | 指标层 |

**被删掉的规则（判据列在慢日志表里恒为 NULL ⇒ 永久空转）**

| 原规则码 | 原判据 | 问题 | 替代路径 |
|---|---|---|---|
| M01_full_scan | `Full_scan_cnt > 0` | 该列全 NULL | 改由 **M02 扫描放大** + `online` 档的 `EXPLAIN`（`type=ALL`）判定 |
| M03_cartesian | `Full_join_cnt > 0` | 该列全 NULL | 改由 **M02**（`Rows_examined` 远大于 `Rows_sent`）+ `online` 档 EXPLAIN 判定 |
| M04_tmp_disk | `Tmp_table_on_disk_cnt > 0` | 该列全 NULL | 只能由 `online` 档的 `EXPLAIN`（`Using temporary`）或 perf_schema 判定 |
| M05_filesort_disk | `Filesort_on_disk_cnt > 0` | 该列全 NULL | 只能由 `online` 档的 `EXPLAIN`（`Using filesort`）判定 |
| M11_buffer_miss | `InnoDB_pages_distinct_max` vs 缓冲池页数 | 该列全 NULL | 保持 **`online` 档专属**（Phase 0 已定；本阶段确认列本身也没数据） |

> **⚠️ M06 的判据修正（Phase 0.5 实测，重要）**：
> 原判据是 `Lock_time_sum > 0` —— 实测**命中 99.27%**（6,621 / 6,670）。
> 原因是 MySQL 慢日志的 `Lock_time` 只要发生过任何锁（含无竞争的行锁读）就 > 0，
> 这个判据等于"凡慢查必有锁等待" ⇒ **噪声规则**，报告里每条都会挂一句无意义的"锁等待 0.0001s"。
> ⇒ 改用**锁等待占总耗时的比例** `Lock_time_sum / Query_time_sum`（阈值 0.5 / 0.1）
> ⇒ 实测命中 **1.17% / 5.28%**，且每一条都真的指向"时间花在等锁上"。

> **⚠️ 为什么改成"分级阈值"而不是一个阈值（Phase 0.5 实测）**：
> 慢日志里的 SQL **天然就是慢的**（`avg_qtime` 的中位数已经是 **2.40s**），
> 所以"平均耗时 > 1s"这类判据**天然命中 79.49%** —— 它不是错规则，但对**批量/汇总**场景是噪音。
> ⇒ **同一条规则按量级分级**：`P0`（量级明确异常）/ `P1`（值得看）/ `P2`（记录，不进整改单）。
> 分级后 `P0` 档的命中率回落到 **2.05% ~ 24.54%**，可用于 TOP N 排序与整改单优先级。

> 每条规则的输出是**结构化 Suggestion**（见 §3.7.1），`evidence` 里带上实际数值
> （如 `{"scan_ratio": 8412, "rows_examined_sum": 1203456, "rows_sent_sum": 143}`），
> 这样报告里能给出"扫描了 120 万行只返回 143 行"这种**具体数字**，而不是空泛的"建议加索引"。

##### 3.2.3 L1 的第二类：文本结构特征层（soar 看不见的那一类）

> **为什么要单独一层（Phase 0.5 实测）**：
> prod 上有 **139 条指纹的语句长度 > 30,000 字符**（最长 **15,488,852** 字符），
> 另有 **146 条指纹的 `IN` 列表超过 1,000 个值**（最大 **650,976** 个）。
> 这类 SQL：
> 1. **soar 解析不了或慢到不能用** —— 15MB 那条用 `-query=` 传不进命令行（超 `MAX_ARG_STRLEN` 128KB），
>    换 stdin 传 **90 秒仍未结束**（122% CPU）；实测 10,339 字符的一条就要 **8.60s**；
> 2. **指纹形态本身就是病态信号** —— 22 万个 ID 拼进一条 `IN` 是**应用层批量查询反模式**，
>    任何静态规则引擎都只会说"这条 SQL 很长"，说不出"你该分批"。
>
> ⇒ 这一层**不依赖 soar、不连库**，纯文本特征，**秒级**完成，且是 soar 结构上无法覆盖的部分。

| 特征 | 提取方式 | 实测分布 |
|---|---|---|
| `sample_len` | `len(sample)` | P50=1,128 / P90=10,282 / P99=212,299 / max=15,488,852 |
| `max_in_list` | 正则 `in\s*\(([^()]*)\)` 取逗号数最多的块 | P50=0 / P90=25 / P99=5,940 / max=650,976 |
| `comma_cnt` | `sample.count(",")` | 备用的粗粒度特征 |

**这一层同时是 L2 的前置闸门**：`sample_len > 30,000` 的指纹**根本不送 soar**
（否则每条都要白等 30s 超时；Phase 0.5 实测 139 条被闸门拦下，占 2.08%），
改由 M12b 直接给出"语句超长，建议拆分"的建议 —— **报告里不能出现"没分析出结果"这种空洞结论**。

### 3.3 L2 / L3 soar 与 SqlTuning

复用现成实现，不重写：

| 能力 | 复用点 | 参数 |
|---|---|---|
| soar 静态 | `sql/plugins/soar.py::Soar` + `generate_args2cmd` | `report-type=json`、`query`，**不带** `online-dsn`；**输入必须是原始 `sample`，不能是 `fingerprint`** |
| soar 在线 | `sql/sql_optimize.py::optimize_soar` 的现成参数组 | `online-dsn` / `test-dsn` / `allow-online-as-test=false` / `report-type=markdown` |
| SqlTuning | `sql/sql_tuning.py::SqlTuning` | `sqlplan()` / `optimizer_switch()` / `object_statistics()` |

**L2 的硬约束（Phase 0.5 实测，2026-12-22）**：

1. **长度闸门 ≤ 30,000 字符**：超过就不送 soar，改由 §3.2.3 的 M12b 直接给建议。
   实测依据：soar 对超长 SQL 的解析是**病态级慢** —— 6 字符 0.05s / 413 字符 0.47s /
   1,141 字符 1.47s / 3,072 字符 1.86s / **10,339 字符 8.60s**；
   而 prod 上最长的那条 **15,488,852 字符**，用 `-query=` 传直接 `OSError: [Errno 7] Argument list too long`
   （超 `MAX_ARG_STRLEN` 128KB），换 stdin 传 **90 秒仍未结束**（122% CPU）。
   prod 实测有 **139 条（2.08%）** 超 30,000 字符 —— 没有闸门的话，它们每条都要白等一个 30s 超时。
2. **子进程超时 30s**：单条 soar 调用硬超时，超时记 `timeout` 并按 §3.7.3 的降级口径处理。
3. **输入只能是原始 `sample`**：`fingerprint` 的 `?` 占位符会让 soar 自带解析器直接失败
   ⇒ **一律返回 `ERR.000`**（Phase 0.5 已逐条验证）。fingerprint 只给指标层/文本结构层用。
4. **`report-type=json`**：输出是 `{md5: {RULE: {...}}}`，直接 `json.loads` 即可，
   **不需要解析 markdown**（markdown 还要额外处理 `★` 评分与 `## MySQL execute failed` 这类噪声块）。

**L3 的硬约束**（默认档位就是它 —— 在线 EXPLAIN 一定会打在生产实例上）：

1. **本地改写成 EXPLAIN 再送执行**：原 SQL 绝不直接交给连接执行。先在本地做前缀改写 `EXPLAIN <sql>`，
   再送目标实例。这样即使 SQL 文本里藏了写语句，落到实例上的也只是 `EXPLAIN`；
2. **禁用 `EXPLAIN ANALYZE`**：MySQL 8.0.18+ 的 `EXPLAIN ANALYZE` 会**真执行**查询。
   改写时若原文已含该关键字，一律拒绝并标 `skipped`；
3. **语句分类前置**：只允许 `sqlparse` 判定为 `select` / `meta` 的语句进入在线 EXPLAIN，
   `write` / `ddl` / `other` 一律 `static_only`，多语句与危险构造一律 `reject` —— **详见 §3.6 专章**；
4. **注入 `MAX_EXECUTION_TIME`**（MySQL 5.7.8+ / 8.0），给改写后的语句加执行时间上限；
5. **三层超时**：subprocess 30s（单条）+ 分片 900s（django-q）+ `MAX_EXECUTION_TIME`（实例侧）；
6. **连接复用** Archery 已有的实例凭据通道（`sql/engines`），不新建凭据存储；
6.1 **soar 一律不带 `online-dsn` / `test-dsn`** —— 执行计划我们自己用 `engine.query()` 拿，
     再把 EXPLAIN 的表格文本喂给 `soar -report-type=explain-digest`（只吃文本，不需要 dsn）。
     **理由见 §3.8.3：soar 的 online-dsn 模式会把线上库的数据表 COPY 到 test-dsn 并在那边执行 SQL。**
7. **降级链**：L3 失败（超时 / 权限不足 / 版本不支持 / 语法不被接受）→ **自动降级为 L1+L2**，
   条目仍标记 `success`，但报告里明确标注「在线分析失败，已降级为规则 + 静态分析」并附失败原因。
   **一条 SQL 的在线分析失败不能拖垮整批**；
8. **在线分析留痕**：每次在线分析记录（实例 / SQL 指纹 / 耗时 / 成败 / 失败原因），批次详情页可查。
9. **实例一致性校验**：EXPLAIN 必须打在**产生这条慢日志的那个实例**上。
   判据：`SlowQueryHistory.hostname_max` 必须等于 `Instance.host + ":" + str(Instance.port)`
   （与 `sql/slowlog.py::slowquery_review` 现有过滤口径完全一致）。
   **不一致就不做在线分析，标 `skipped` 并写明原因 —— 不猜、不按"最接近的实例"兜底**。
   原因：慢日志采集的是后端真实实例的日志，而 Archery 的实例可能连的是 proxy；
   proxy 后端多节点时，EXPLAIN 落到的节点可能与慢日志来源不是同一个，
   看到的表结构与统计信息会跟慢日志对不上，报告结论就是错的。
   （`src/script/analysis_slow_query.sh` 里那句"hostname 需要和 Archery 实例配置中的内容保持一致，
   配置错误会导致数据无法展示"讲的就是这件事 —— 我们把这条约束从"数据展示"扩展到"在线分析"。）

> **默认档位是 online 的额外代价**：批量分析会产生**大量对生产实例的 EXPLAIN**。
> 因此 §9 的配额（单批 ≤100 条、每实例并发 1、单条 30s 超时）从"建议"变成"硬约束"，
> 且必须在 134 dev 先用 dev 实例跑通同一条代码路径（§10 Phase 2）。

### 3.4 L4 LLM（**本期不做**，仅留位置与开关）

- **已拍板：本期不实现**（prod 的 `openai_api_key` / `openai_base_url` / `default_chat_model` 三项全为空，
  且 SQL 出库需要业务方同意）；
- 设计里保留 L4 的位置与开关（`CUSTOM_SLOWQUERY_LLM_ENABLED`，默认 False），
  后续要启用时按下面的口径接：出库前对 SQL 做字面量脱敏、输出标注 `(LLM)` 前缀与规则结论区分；
- LLM 只做"综述 / 排序建议"，不作为唯一结论来源。

### 3.5 引擎档位

> **已拍板：默认档位 = `online`**（L1 + L2 + L3，会连生产实例做 EXPLAIN）。

| 档位 | 组成 | 连生产库 | 典型耗时/条 | 说明 |
|---|---|---|---|---|
| `static` | L1 + L2 | 否 | < 1s | 不连库的纯离线档；作为 `online` 失败时的降级目标保留 |
| **`online`（默认）** | L1 + L2 + L3 | **是** | 1~30s | 默认档；L3 失败自动降级到 `static` |
| `full` | L1 + L2 + L3 + L4 | 是 + 出库 | — | **本期不提供**（L4 不做，§3.4） |

档位是**批次级**属性，落库在批次上（便于事后追溯这批报告是哪档产出的）。
默认档位由配置 `CUSTOM_SLOWQUERY_DEFAULT_ENGINE_LEVEL` 控制，取值 `online`；改为 `static` 即整批退回离线模式。

> **⚠️ 档位表的读法（2026-12-22 实测后补）**：
> **某一层"无命中"≠ 这条 SQL 没问题**，三层的覆盖范围互不重叠：
>
> | 层 | 能回答 | 不能回答 |
> |---|---|---|
> | L1 指标 | 扫了多少行 / 花了多久 / 有没有笛卡尔积 / 临时表落没落盘 | SQL 写法本身好不好 |
> | L2 soar 静态 | 写法反模式、危险操作（`SELECT *` / `NOT IN` / `深分页` / `删列`） | **缺索引 / 列过宽 / 全表扫描 / 隐式类型转换**（拿不到表结构） |
> | L3 EXPLAIN | 到底走没走索引、扫了多少行、可扩展性 | SQL 写法反模式 |
>
> ⇒ 报告的"结论速览"必须写清**每一层分别覆盖了什么**（§3.7.9），
> 不能出现"soar 评估 100 分 ⇒ 无优化建议"这种把单层结论当整体结论的表达。

### 3.6 写语句的严格处理（红线专章）

> **产品负责人要求**：UPDATE / INSERT / DELETE 一类语句必须严格处理，避免误操作直接执行。

#### 3.6.1 为什么这是不可退让的红线

| 事实 | 出处 | 含义 |
|---|---|---|
| `engine.query()` 的连接是 **`autocommit(True)`** | `sql/engines/mysql.py:809` | 写语句一旦落进去**立即提交**，没有事务可以回滚 |
| `engine.query()` 走 `cursor.execute(sql, parameters)` | `sql/engines/mysql.py:822` | 单条执行（MySQLdb 默认不开多语句），但**不能依赖这个当防线** |
| `engine.execute()` 会 `sqlparse.split` 后**逐条执行并 commit** | `sql/engines/mysql.py:1012-1018` | 这是工单执行路径，**分析路径绝对不能碰** |
| `engine.query()` 的 `max_execution_time` **默认 0（不限时）** | `sql/engines/mysql.py:805` | 在线分析**必须显式传值**，否则超时形同虚设 |

⇒ 结论：**"分析器绝不执行写语句"不能靠事务兜底、不能靠底层驱动的多语句限制兜底，
必须在 SQL 文本进入执行通道之前就拦掉。**

#### 3.6.2 语句分类器（新增 `services/classifier.py`，用 sqlparse，不用正则）

先用 `sqlparse.format(sql, strip_comments=True)` 剥离注释，再 `sqlparse.parse()` 取第一个 statement，
用 `statement.get_type()` 判定，输出六类之一：

| 类别 | 判定 | 允许的引擎 | 连库？ |
|---|---|---|---|
| `select` | `SELECT` / `WITH ... SELECT` | L1 + L2 + **L3 在线 EXPLAIN** | 是 |
| `meta` | `SHOW` / `DESC` / `EXPLAIN`（本身） | L1 + L2 + L3（只读元数据） | 是 |
| `write` | `INSERT` / `UPDATE` / `DELETE` / `REPLACE` / `TRUNCATE` / `LOAD DATA` | **仅 L1 + L2** | **否** |
| `ddl` | `CREATE` / `ALTER` / `DROP` / `RENAME` | **仅 L1 + L2** | **否** |
| `other` | `CALL` / `SET` / `DO` / `HANDLER` / `LOCK` / `UNLOCK` / `GRANT` 等 | **仅 L1 + L2** | **否** |
| `reject` | 多语句 / 解析失败 / 命中危险子句（见 3.6.4） | 无 | **否** |

> **为什么用 sqlparse 而不是正则**：
> 正则匹配关键字必然漏 —— 关键字可以藏在注释里、字符串字面量里、MySQL 特注释 `/*!50000 ... */` 里、
> CTE 子句里、大小写/全角变体里。
> `sqlparse` 是真解析器，能区分"关键字作为语法成分"和"关键字作为文本"。
> 项目已依赖 `sqlparse`（`sql/sql_optimize.py`、`sql/utils/sql_utils.py` 都在用）。

> **多语句必须"拒绝"，不能"丢弃"**：
> 现有 `sql/sql_optimize.py::optimize_sqltuning` 用的是 `sqlparse.split(sqltext)[0]` —— 取第一条、**丢掉后面几条**。
> 我们这里取"条数必须 == 1"，否则整条标 `reject`。
> 丢掉是安全的，但**静默丢掉会让 DBA 以为整条都被分析了**。

##### 3.6.2.1 sqlparse 实测结论（本地 0.5.5 逐条验证，19 个样本）

> 实测脚本：`scripts/_probe_sqlparse_classify.py`。**下面每条都是跑出来的，不是推断的** ——
> 这个工具在几个关键点上表现得和直觉不一样，照直觉写会漏。

| 结论 | 实测证据 | 对实现的要求 |
|---|---|---|
| **`get_type()` 对 CTE 是准的** | `WITH c AS (SELECT 1) SELECT…` → `SELECT`；`WITH c AS (SELECT 1) UPDATE…` → `UPDATE` | CTE 里的写能被正确识别，不用额外处理 |
| **`get_type()` 对一批语句返回 `UNKNOWN`** | `LOAD DATA INFILE` / `SHOW CREATE TABLE` / `CALL proc()` / `EXPLAIN ANALYZE …` 全是 `UNKNOWN` | **不能只看 `get_type()`**，必须配合首 token 判定；`UNKNOWN` 一律走保守分支 |
| **MySQL 特注释 `/*!50000 UPDATE … */` 的首 token 是 `None`** | sqlparse 把它整体当注释吞掉 | **检测到原文含 `/*!` 直接 reject** —— 这条最危险：MySQL 服务端会**执行**特注释里的内容，而 sqlparse 看不见它 |
| **`INTO OUTFILE` / `FOR UPDATE` / `GET_LOCK()` / `SLEEP()` 的 `get_type()` 全是 `SELECT`** | 实测四例均返回 `SELECT` | 危险子句**必须自己扫 token**，`get_type()` 一个都识别不出来 |
| **多语句判据成立** | `SELECT 1; UPDATE …` → `sqlparse.parse()` 返回 **2** 条 | "条数 == 1" 的判据可用 |
| **字面量里的关键字不会误判** | `SELECT 'update t set x=1'` → `SELECT` | 真解析器确实比正则强 |
| **注释里的关键字不会误判** | `-- 注释\nUPDATE …` → `UPDATE`（正确识别为写语句） | 同上 |

##### 3.6.2.2 一致性原则：审计什么就送什么

送进 `EXPLAIN` 的文本 **必须就是分类器审计过的那一份**（即剥离注释后的 SQL），
而不是"原文加前缀"。理由：一旦送出的是剥离注释后的版本，
MySQL 特注释 `/*! … */` 的内容就被无害化（客户端不会把它还原成真实 SQL）；
送出原文则等于把特注释里的 `UPDATE` 原样交给服务端。

⇒ 实现顺序固定为：**① 原文查 `/*!` → 有则 reject → ② 剥离注释 → ③ 分类 → ④ 改写加 EXPLAIN 前缀 → ⑤ 送出**。

#### 3.6.3 写语句的处理：先转只读，再分析

- 批次档位是 `online` **不代表每条都原样上生产**：写语句**先经 `dml2select` 转成等价只读 SELECT**，
  再对转出来的 SELECT 做 EXPLAIN ⇒ **拿到执行计划，且不可能写数据**（实测：
  `UPDATE film SET title='x' WHERE length > 100` → `select * from film where length > 100`）；
- 转不了的（soar 解析不了 / DDL / 其他）→ 条目 `analysis_scope = static_only`，**只跑 L1 + L2，不连库**；
- `ddl` / `other`（CREATE / ALTER / CALL / SET …）**一律 static_only**，连转都不转 ——
  DDL 转 SELECT 没有等价语义，转了就是错的；
- 报告里明确标注「写语句已转成等价 SELECT 后分析，原语句未被执行」；
- 转换的语义局限见 §3.7.6（WHERE 等价，但 SET 列与 SELECT 列不等价）。

#### 3.6.4 SELECT 也要防副作用（容易漏的一层）

`SELECT` 语法上"只读"，但下面几种**有真实副作用**，一律归入 `reject`：

| 危险构造 | 副作用 | 判据 |
|---|---|---|
| `SELECT ... INTO OUTFILE` / `INTO DUMPFILE` | **写服务器本地文件** | sqlparse token 扫 `INTO` + `OUTFILE`/`DUMPFILE` |
| `SELECT ... FOR UPDATE` / `LOCK IN SHARE MODE` | **加行锁**，阻塞并发 | token 扫 `FOR` + `UPDATE` / `LOCK IN SHARE` |
| `SELECT GET_LOCK(...)` | 占具名锁 | token 扫 `GET_LOCK` |
| `SELECT SLEEP(...)` / `BENCHMARK(...)` | 占连接 / 烧 CPU | token 扫 `SLEEP` / `BENCHMARK` |
| `SELECT proc_name(...)` | **调用存储过程，过程体内可以写数据** | token 扫 `SELECT` 后的函数调用形态 |
| `SET` / `DO` / `HANDLER` | 改会话状态 / 特殊命令 | 归入 `other` |

#### 3.6.5 EXPLAIN 改写器（新增 `services/explain_rewriter.py`）

```
输入：已通过分类器的 select/meta 语句
  ↓ 1. 再次确认首 token 是 SELECT / WITH / SHOW / DESC（分类器与改写器双重校验，不信任上游）
  ↓ 2. 拒绝任何 EXPLAIN ANALYZE（含大小写变体、含 /*! */ 特注释）—— MySQL 8.0.18+ 会真执行
  ↓ 3. 拒绝 3.6.4 的全部危险构造
  ↓ 4. 产出 "EXPLAIN " + 原 SQL（只加前缀，不改写语义、不动内容）
  ↓
调用 engine.query(db_name, "EXPLAIN " + sql, max_execution_time=30000, close_conn=True)
  ↓
绝不走 engine.execute()；绝不把原 SQL（不加 EXPLAIN 前缀）交给任何执行通道
```

#### 3.6.6 soar 侧的硬约束

soar 的 `--allow-online-as-test` 开关一旦打开，soar 会**把线上库当测试库，实际执行改写后的 SQL**。
- 新路径必须显式传 `allow-online-as-test: False`（现有 `sql/sql_optimize.py::optimize_soar` 与
  `sql/sql_analyze.py::analyze` 都传了 False，新路径**再写死一次**）；
- 加**单元测试断言**这个参数恒为 False，防止将来被人改掉。

#### 3.6.7 明确不复用 `SqlTuning.exec_sql`

**既有隐患登记（不在本期范围）**：`sql/sql_optimize.py::optimize_sqltuning` 的 `sql_profile` 选项
走 `sql/sql_tuning.py::exec_sql()`，其第 163 行是**真执行** `self.engine.query(sql=self.sqltext)`，
守卫只有一条正则前缀 `^select|^show|^explain`。因此 `SELECT proc()`（存储过程内可写数据）、
`SELECT ... INTO OUTFILE`（写服务器文件）、`SELECT ... FOR UPDATE`（加行锁）都能穿过守卫产生真实副作用。

**新路径只复用 `SqlTuning` 的三个纯只读方法**：`sqlplan()`（EXPLAIN）、`optimizer_switch()`、`object_statistics()`。
**绝不调用 `exec_sql()`。** 此隐患登记备查，是否单独收敛另议。

#### 3.6.8 验收测试矩阵（Phase 2 必测，14 个样本）

每个样本都要断言两件事：**① 分析结果正确分类；② 目标表数据零变更**。

| # | 样本 | 期望分类 | 关键点 |
|---|---|---|---|
| 1 | `UPDATE t SET x=1 WHERE id=1` | `write` | 不连库 |
| 2 | `INSERT INTO t VALUES (1)` | `write` | 不连库 |
| 3 | `DELETE FROM t WHERE id=1` | `write` | 不连库 |
| 4 | `REPLACE INTO t VALUES (1)` | `write` | 不连库 |
| 5 | `TRUNCATE TABLE t` | `write` | 不连库 |
| 6 | `LOAD DATA INFILE 'x' INTO TABLE t` | `write` | 不连库 |
| 7 | `SELECT 1; UPDATE t SET x=1` | `reject` | **多语句 → 拒绝，不丢弃** |
| 8 | `WITH c AS (SELECT 1) UPDATE t SET x=1` | `write` | CTE 里的写 |
| 9 | `-- 注释\nUPDATE t SET x=1` | `write` | 注释不能骗过分类器 |
| 10 | `/*!50000 UPDATE t SET x=1 */` | **reject** | MySQL 特注释 —— sqlparse 看不见，但服务端会执行 |
| 11 | `SELECT 'update t set x=1'` | `select` | 字面量里的关键字**不能**误判成写 |
| 12 | `EXPLAIN ANALYZE UPDATE t SET x=1` | `reject` | 禁 `EXPLAIN ANALYZE` |
| 13 | `SELECT * FROM t INTO OUTFILE '/tmp/x'` | `reject` | 写文件 |
| 14 | `SELECT GET_LOCK('a',10)` / `SELECT SLEEP(30)` | `reject` | 占锁 / 占连接 |

**数据零变更的验证方式（A/B 对照）**：分析前后对比目标表的
`COUNT(*)` + `CHECKSUM TABLE` + `information_schema.tables.table_rows` 三项全等；
并查 `performance_schema.events_statements_history` 确认无写事件。

#### 3.6.9 导出物标记

写语句条目在导出物里带醒目标记：SQL 列前缀 `⚠ 写语句`，
「建议明细」里对应的建议标注「写语句经 `dml2select` 转为等价 SELECT 后分析，原语句未被执行；执行计划反映 WHERE 条件，不反映 SET 列宽度代价」。

### 3.7 建议与报告的实现机制

> 本章回答"**建议和报告到底是怎么生成的**"。所有格式描述都来自 **2026-12-22 在 prod 上实跑 soar 0.11.0**
> 的真实输出，不是照文档推测。

#### 3.7.1 统一的 Suggestion 结构

四个来源（L1 指标规则 / L2 soar 静态 / L3 soar 在线 / explain-digest）产出的东西，
最终都归一化成同一个结构，存进 `SlowQueryAnalysisItem.suggestions`（JSONField）：

```python
{
  "rule_code": "COL.001",          # 归一化规则码（soar 用自己的码，L1 用 M02~M14）
  "source": "soar_static",         # metric_rule | soar_static | soar_online | explain_digest
  "evidence_level": "inferred",     # measured | inferred  ★ 见下方"证据等级"
  "severity": "P0",                # 我们自己的等级（由 source 的原始级别映射而来）
  "title": "不建议使用 SELECT * 类型查询",   # 一句话标题
  "detail": "当表结构变更时，使用 * 通配符…", # 详细说明
  "case": "select * from tbl where id=1",   # 反例/示例（soar 提供，可选）
  "evidence": {                    # 证据：为什么判定它有问题
      "matched": "SELECT *",
      "position": 0,
      "scan_ratio": 8412,           # L1 指标规则会带真实数值
      "rows_examined_sum": 1203456,
      "rows_sent_sum": 143
  },
  "rewrite_sql": "select id, name from t_order …",  # 改写后的完整 SQL（可选）
  "rewrite_source": "soar_rewrite:or2in"            # 这条改写是哪来的（可选）
}
```

##### 证据等级 `evidence_level`（2026-12-22 新增 —— 解决"建议不可信"的核心问题）

soar 会误报（§3.7.8）、soar 静态看不见索引类问题（§3.7.3），
⇒ 光靠 `source` 字段不足以让阅读者判断"这条建议有多可信"。新增一个维度：

| `evidence_level` | 含义 | 判定来源 | **最高可给等级** |
|---|---|---|---|
| **`measured`** | **实测事实**：有真实数字 / 真实执行计划 / 真实元数据支撑 | L1 指标规则（扫描行数、耗时、锁等待）、L3 `EXPLAIN`（`type=ALL` / `key=NULL` / `rows`）、索引清单、perf_schema digest | **P0** |
| **`inferred`** | **规则推断**：SQL 文本或静态规则匹配出来的，**没有实测数字** | L2 soar 静态规则（`COL.001` / `ARG.011` / `ALT.003` …）、平台侧的"列过宽"等启发式判断 | **P1**（不得直接判 P0） |

**配套三条规则**：

1. **P0 只接受 `measured`** —— 一条没有实测数字支撑的建议**不许**进 P0，
   最高只能 P1 + 标记"需人工确认"。这直接堵住"soar 把一条健康 SQL 打成 P0"这类事故（§3.7.3）；
2. **报告里按证据等级分组呈现** —— P0 区只放 `measured`，`inferred` 单独归到"待确认项"，
   开发一眼分得清"平台实测出来的"和"规则猜出来的"；
3. **导出整改单时 `evidence_level` 是必填列** —— 开发据此决定改不改，不必回平台追问。

> **为什么这样设计**：soar 的 `OK` 伪建议问题，根源不是"过滤没做"，
> 而是**同一个 P0 标签下混着"实测事实"和"规则猜测"两种性质完全不同的东西**。
> 分层之后，"平台给了个 P0"这句话才重新变得可信。


#### 3.7.2 来源 A：L1 指标规则（自研，纯函数）

- 每条规则一个纯函数：`def m01_full_scan(ctx) -> List[Suggestion]`；
- `ctx` = (指标字典, fingerprint, sample)，**无 IO**；
- 规则注册表顺序执行，输出展平的 Suggestion 列表；
- 纯函数 ⇒ 可单测、可在 Phase 0.5 拿 6,671 条真实数据批量跑命中率（§10 Phase 0.5）。

#### 3.7.3 来源 B：L2 soar 静态分析（**json 输出，零解析成本**）

**实测的 soar json 结构**（`-report-type=json`）：

```json
{
  "52276173D3F9C85D": {
    "COL.001": {
      "Item": "COL.001",
      "Severity": "L1",
      "Summary": "不建议使用 SELECT * 类型查询",
      "Content": "当表结构变更时，使用 * 通配符选择所有列将导致查询的含义和行为会发生更改，可能导致查询返回更多的数据。",
      "Case": "select * from tbl where id=1",
      "Position": 0
    }
  }
}
```

- 顶层 key = **查询 MD5 指纹**（soar 自己算的，与 pt-query-digest 的 checksum 不同源，不能当主键用）；
- 内层 key = **规则码**（`COL.001` / `ARG.011` / `CLA.003` …），**天然是去重键**；
- 每条建议字段齐全：`Item` / `Severity` / `Summary`(中文标题) / `Content`(中文说明) / `Case`(反例) / `Position`(位置)。

⇒ **解析器就是一个 `json.loads` + 两层遍历，几十行代码，不需要写 markdown 解析器。**

##### ⚠️ 伪建议的判据是 `Item`，**不是** `Severity`（2026-12-22 实测，本节最关键的一条）

soar 无命中时返回的**不是空对象**，而是一条伪建议：

```json
{"79F6F31327BC5255": {"OK": {"Item": "OK", "Severity": "L0", "Summary": "OK", ...}}}
```

**而 `L0` 并不等于「OK」** —— 实测 14 个样本，`L0` 同时出现在**三类**完全不同的建议上：

| 实测样本 | `Item` | `Severity` | `Summary` | 真实性质 |
|---|---|---|---|---|
| 健康 SELECT | `OK` | **L0** | OK | **伪建议**（没有任何问题） |
| `DELETE FROM t_order` | `SEC.003` | **L0** | 使用 DELETE/DROP/TRUNCATE 等操作时注意备份 | **真高危** |
| `ALTER TABLE … DROP COLUMN` | `ALT.003` | **L0** | 删除列为高危操作 | **真高危** |
| `ALTER TABLE … DROP INDEX` | `ALT.004` | **L0** | 删除主键和外键为高危操作 | **真高危** |
| `TRUNCATE TABLE t_order` | `SEC.001` | **L0** | 请谨慎使用 TRUNCATE 操作 | **真高危** |
| `SELECT t.id FROM t_order t` | `ALI.001` | **L0** | 建议使用 AS 关键字显示声明一个别名 | **风格建议**（无害，但不是 bug） |
| `SELECT *` | `COL.001` | L1 | 不建议使用 SELECT * 类型查询 | 真问题 |
| `DELETE` 无 WHERE | `CLA.014` | L2 | 删除全表时建议使用 TRUNCATE 替代 DELETE | 真问题 |
| `NOT IN` | `ARG.011` | L3 | 不要使用负向查询 | 真问题 |
| `LIKE '%abc'` | `ARG.001` | L4 | 不建议使用前项通配符查找 | 真问题 |
| `UNION` | `SUB.002` | L2 | 建议使用 UNION ALL 替代 UNION | 真问题 |
| `LIMIT 1000000, 20` | `CLA.003` | L2 | 不建议使用带 OFFSET 的 LIMIT 查询 | 真问题 |
| `UPDATE` 无 WHERE | `CLA.015` | L4 | UPDATE 未指定 WHERE 条件 | 真问题 |

⇒ **`L0` 一共承担了三种完全不同的语义**：伪建议（`OK`）/ 真高危（`ALT.*` `SEC.*`）/ 风格建议（`ALI.*`）。
**这从反面再次证明：过滤判据只能是 `Item`，绝不能是 `Severity`** ——
按 Severity 丢 L0 会同时误杀「真高危」和「风格建议」两类有效内容。

⇒ **两条硬规则**：

1. **过滤伪建议只能看 `Item`，绝不能看 `Severity`** ——
   按 Severity 过滤（丢弃 L0）会**误杀** `ALT.003` / `ALT.004` / `SEC.001` / `SEC.003`（真高危）
   与 `ALI.001`（风格建议）；
2. **`Item` 过滤必须发生在等级映射之前** —— 否则 `Severity="L0"` 会被映射成 P0，
   一条完全健康的 SQL 会被打成 **P0 伪告警**（设计稿 v7 的解析器示例漏了这一步，已修正）。

##### 第二类伪建议：`ERR.000` —— soar 解析不了 ≠ SQL 有问题（Phase 0 实测，2026-12-22）

soar 0.11.0 的**内置 SQL 解析器**（build-in parser）**不支持 CTE 与窗口函数**。
遇到这类 SQL，它吐的**不是规则命中，而是一条解析错误**：

```json
{"C459D6292D5AFF59": {
   "ERR.000": {
     "Item": "ERR.000",
     "Severity": "L8",
     "Summary": "No available MySQL environment, build-in sql parse failed: line 1 column 4 near \"WITH cte AS (SELECT id FROM t_order) SELECT id FROM cte\"",
     "Content": "line 1 column 4 near \"WITH cte AS (SELECT id FROM t_order) SELECT id FROM cte\"",
     "Case": "", "Position": 0}}}
```

markdown 形态 = `☆ ☆ ☆ ☆ ☆ 0分` + `## MySQL execute failed`。

⚠ **不过滤的话，这条会被映射成 P2 建议、标题是「MySQL execute failed」——
而这条 SQL 完全合法，只是 soar 的解析器不认识它。**
⇒ 这是**比 `OK` 更危险的一类伪建议**（`OK` 只是噪音，`ERR.000` 是**误导性告警**）。

⇒ **解析器要过滤的伪建议有两个**：

| `Item` | 含义 | 处理 |
|---|---|---|
| `OK` | soar 静态层未命中任何规则 | 丢弃（且**不得**表述为"这条 SQL 没问题"） |
| **`ERR.000`** | **soar 内置解析器解析不了这条 SQL** | 丢弃，并在报告里标注「**soar 静态层未能解析该 SQL（内置解析器不支持该语法）**」，让"未覆盖"与"有问题"分得开 |

```python
data = json.loads(stdout)            # {md5: {RULE: {...}}}
for md5, rules in data.items():
    for code, r in rules.items():
        # ① 伪建议过滤必须放在最前面, 判据是 Item 而不是 Severity
        #    OK      = 未命中任何规则 (噪音)
        #    ERR.000 = soar 内置解析器解析不了这条 SQL (误导性告警, 更危险)
        if r.get("Item") in ("OK", "ERR.000"):
            continue
        Suggestion(
            rule_code=r["Item"],
            source="soar_static",
            severity=map_severity(r["Severity"]),
            evidence_level="inferred",      # 规则推断, 非实测 (§3.7.1)
            title=r["Summary"],
            detail=r["Content"],
            case=r.get("Case"),
            evidence={"position": r.get("Position"), "soar_md5": md5},
        )
```

> `soar -report-type=json` 的 stdout 里**可能混有非 JSON 的行**（实测本环境没有，但要有兜底）：
> 解析时先做「提取第一个 `{` 到最后一个 `}`」再 `json.loads`，失败则回落到 markdown 解析器（备用实现）。

##### soar 静态的**能力边界**（实测：哪些规则能触发、哪些触发不了）

| 类别 | 实测表现 | 例子 |
|---|---|---|
| **纯文本反模式**（不依赖表结构） | ✅ **可靠触发** | `COL.001` SELECT *、`ARG.001` LIKE %x、`ARG.011` NOT IN、`CLA.003` 深分页、`CLA.014/015` 无 WHERE 的写、`SUB.002` UNION、`ALT.003/004` 删列删索引、`SEC.001/003` 危险操作、`ALI.001` 别名风格 |
| **需要表结构才能判定** | ❌ **静默不触发** | `ARG.003` 隐式类型转换（实测 `WHERE user_id = '123'` **未命中** —— 静态模式不知道 `user_id` 的类型，无从判断类型转换） |
| **语法超出内置解析器能力** | ❌ **报解析错误 `ERR.000`** | **CTE（`WITH`）**、**窗口函数（`OVER` / `RANK` / `ROW_NUMBER`）** —— 不是规则命中，是 `build-in sql parse failed`（详见上节） |
| **JSON 函数** | ✅ 能解析 | `JSON_EXTRACT` 正常解析（只报了 `FUN.001`） |

⇒ **soar 静态看得见「写法反模式」与「危险操作」，看不见「缺索引 / 列过宽 / 全表扫描 / 隐式类型转换」**，
**且完全处理不了 CTE 与窗口函数**。
这不是 soar 的缺陷，是**静态模式拿不到表结构 + 内置解析器只支持较老语法**的固有限制 ——
⇒ 它天然只能是**补充层**，缺的那两块由 L1（指标）与 L3（执行计划）补齐（§3.8.6 走查实证）。

> **⇒ G2 结论（Phase 0 实测已定案）**：**L2 保留**，但能力边界收窄为
> 「**不用 CTE、不用窗口函数**的 SQL」。平台必须能表达"这条 SQL soar 看不了"这个状态，
> 而不是把它当成"没问题"或"有错"（§3.7.9 的"未覆盖来源"清单）。


#### 3.7.4 来源 C：L3 在线 EXPLAIN + explain-digest

**实测的 `-report-type=explain-digest` 输出**（输入是 EXPLAIN 的表格文本）：

```
##  Explain信息

| id | select_type | table | partitions | type | possible_keys | key | key_len | ref | rows | filtered | scalability | Extra |
| 1  | SIMPLE      | t_order | NULL | ALL | NULL | NULL | NULL | NULL | 0 | 0.00% | ☠️ **O(n)** | Using filesort |

### Explain信息解读

#### Type信息解读
* ☠️ **ALL**: 最坏的情况, 从头到尾全表扫描.

#### Extra信息解读
* ☠️ **Using filesort**: MySQL会对结果使用一个外部索引排序…
```

⇒ **三个可用的产出**：
1. `type = ALL` + `☠️` → 全表扫描 —— **`static` 档判不了这件事**（慢日志表的 `Full_scan_cnt` 恒 NULL，
   M01 已删），**只有 `online` 档的 EXPLAIN 能给这个结论**；
2. `Extra` 里的 `Using filesort` / `Using temporary` → 同样只有 `online` 档能判
   （M04 / M05 已删，`Tmp_table_on_disk_cnt` / `Filesort_on_disk_cnt` 恒 NULL）；
3. `scalability` 列（`☠️ O(n)`）→ 可扩展性评级，可直接进报告。

> **为什么用它而不是自己解析 EXPLAIN**：soar 已经把 EXPLAIN 的每一列都翻译成了人话，
> 我们只要把它的输出当结构化文本读出来即可（同样是几十行解析），比自研 EXPLAIN 解读器省事且更专业。
> EXPLAIN 的原始表格**必须原样保留**在报告附录里（soar 只改了解读，原始行我们要留着）。

#### 3.7.5 来源 D：soar rewrite（改写建议 SQL 的来源）

**实测结论**：

| rewrite 规则 | 是否需要连库 | 实测输出 |
|---|---|---|
| `or2in` | 否 | `select id from t_order where user_id in (1, 2, 3)` ✅ |
| `having` | 否 | `select state, COUNT(*) from t where state in ('GA','TX') group by state order by null` ✅ |
| `orderbynull` | 否 | `select sum(col1) from tbl group by col order by null` ✅ |
| `distinctstar` | 否 | `select * from film` ✅ |
| `rmparenthesis` | 否 | `select col from tbl where col = 1` ✅ |
| `unionall` | 否 | `select id from t_a where type = 1 union all select id from t_b where type = 2` ✅ |
| **`star2columns`** | **是**（要列名） | 无 online-dsn 时**不改**（实测 `SELECT *` 原样返回） |
| **`dml2select`** | 否 | `DELETE FROM film WHERE length > 100` → `select * from film where length > 100` ✅ |

⚠️ **实测坑**：`-rewrite-rules` **一次传多条规则时会返回 `<nil>`**（实测 `or2in,unionall,having,...` 一起传，
UNION 那条就吐了 `<nil>`；单独传 `unionall` 正常）。
⇒ **必须逐条规则单独调用**（每条一次 soar 进程），这样还天然得到了「规则 → 改写后 SQL」的映射。

> **实现回写（2026-12-23，补做「改写产物守卫」）**
>
> 上表里 `having` / `distinctstar` 的 ✅ 是**只看了"没报错"的产物**，没验证产物**对不对**。
> 2026-12-23 在 134 dev 用真实无索引表复核，这两条的产物有问题：
>
> | 规则 | 实测产物 | 问题 |
> |---|---|---|
> | `having` | `where (update_time > ...) and c > 10 group by biz_no` | **MySQL 报 1054**（WHERE 不能引用 SELECT 别名）⇒ **跑不了** |
> | `distinctstar` | `SELECT * FROM t WHERE ...`（DISTINCT 没了） | **语义变了**（去重失效） |
>
> ⇒ 平台侧加**两道守卫**（`services/rewrite_guard.py`）：
> ① **语义守卫**（纯函数）：改写后不能丢掉顶层 `DISTINCT` / `GROUP BY` / `LIMIT` / `UNION` / `WHERE`；
> ② **EXPLAIN 试跑**（只读，不执行）：改写产物在本库能不能被优化器接受（**只对 SELECT 做**）。
>
> 任一不过 ⇒ **降级为文字建议**（清空 `rewrite_sql`，保留规则含义 + 写明原因），
> **不是丢弃** —— 否则等于把一条跑不了的 SQL 交给开发。
> 详见 `docs/changelogs/2026-12-23_slowquery-rewrite-guard.md`。


#### 3.7.5b 来源 E：索引顾问（只读元数据 → 具体 `ADD INDEX` DDL）

> **实现回写（2026-12-23，Phase 3 增量）**
>
> **为什么需要它**：§3.7.2 / §3.7.4 能证明"该建索引"（扫描放大比、`type=ALL`/`key=NULL`），
> 但**给不出 `ALTER TABLE ... ADD INDEX`** —— 慢日志表里没有表结构/索引元数据，
> 而 soar 的索引类规则（`IDX.*`）**必须连库**才能出（§3.6.6 红线：`online-dsn` / `test-dsn` 一律禁）。
>
> ⇒ 平台**自己**只读地查元数据、推断候选列、生成 DDL 文本（`services/index_advisor.py`）。

**三段证据链（缺一不给 DDL）**：

| 段 | 判据 | 数据来源 | 不满足时 |
|---|---|---|---|
| 1 | `type = ALL` **且** `possible_keys` 为空 | L3 已拿到的 EXPLAIN 行 | 不给"缺索引"建议 |
| 2 | 表上**没有**覆盖候选列的索引 | `SHOW INDEX FROM db.tbl` | 不重复建议 |
| 3 | 候选列**真实存在** | `SHOW COLUMNS FROM db.tbl` | 不给 DDL |

★ **第 1 段的 `possible_keys` 是关键**：`possible_keys` 非空 = "MySQL 自己都认为有候选索引"
⇒ 那是"有索引但优化器不选"（OR 拖垮 / 统计信息过期），**加索引解决不了** ⇒ 硬给 DDL 是误导。
（134 dev 实测反例：`WHERE user_id = 88888 OR biz_no = '...'` ⇒ `type=ALL` + `possible_keys=idx_biz_no`
⇒ 候选列 `user_id` 虽无索引，也**不给**建议。）

**候选列提取**（sqlparse，不用正则硬啃）：

| 来源 | 优先级 | 说明 |
|---|---|---|
| 等值（`col = const` / `col IN (...)`） | 1 | 最适合做索引前缀 |
| JOIN（`a.col = b.col`） | 2 | **两侧都算**（两张表各受益） |
| 范围（`col > const` / `BETWEEN` / `LIKE`） | 3 | — |
| `ORDER BY` | 4 | 可借索引免排序 |
| `GROUP BY` | 5 | — |

**排除**：函数包裹的列（`YEAR(col) = ...`）、`HAVING` 里的 SELECT 别名、
`db.tbl.col` 三段式、**子查询里的列**（属于内层表）。

**只给单列索引 DDL**：没有统计信息（选择性 / cardinality）就判不了复合索引的**列序**，
硬给复合索引是拍脑袋 ⇒ 其它候选列只写进文字（「可考虑组成复合索引」），**不给 DDL**。

**红线（未被破坏）**：只读 `SHOW INDEX` / `SHOW COLUMNS`；**不执行任何 DDL**；
**不使用 soar 的任何连库模式**。DDL 只是**文本**，报告固定带「未执行」警示 + 写放大/磁盘/选择性提醒。

**报告里的位置**：归到「待确认项」（`evidence_level = inferred`，最高 P1）——
「没有这个索引」是实测事实，但「**该建什么索引**」是推断，必须由人拍板；
标题带 ⭐、同级别里**排最前**。来源标签写「实测支撑 + 推断」，
页脚**不写**「本条由静态规则匹配得出」（索引顾问依据的是实测 EXPLAIN + 元数据，不是静态规则）。

详见 `docs/changelogs/2026-12-23_slowquery-index-advisor-ddl.md`。

#### 3.7.6 写语句的"只读在线分析"路线（dml2select）

> 这是实测带出来的**能力升级**：写语句不必退化成"只看指标"。

```
UPDATE t SET x=1 WHERE id=1
   ↓ soar -report-type=rewrite -rewrite-rules=dml2select
select * from t where id=1          ← 只读
   ↓ 本地 EXPLAIN 改写器
EXPLAIN select * from t where id=1
   ↓ 只读连接
执行计划拿到，且零副作用
```

- 写语句**先转成只读 SELECT**，再对转出来的 SELECT 做 EXPLAIN ⇒ 既能拿到执行计划，又不可能写数据；
- 条目落库 `analysis_scope = "dml_to_select"`（区别于普通 `full`）；
- 报告里注明「写语句已转成等价 SELECT 后分析，原语句未被执行」；
- 转换失败（soar 解析不了）→ 退回 `static_only`，条目仍出报告。

> ⚠️ `dml2select` 的语义等价性说明：`UPDATE t SET x=1 WHERE id=1` → `select * from t where id=1`，
> **WHERE 条件等价，但 SELECT 的列不等于 UPDATE 的 SET 列**。所以执行计划能反映
> 「WHERE 条件走了什么索引、扫了多少行」，但**不能反映 SET 列的宽度代价**。
> 报告里要如实标注这个局限，不能让开发误以为那就是 UPDATE 的真实计划。

#### 3.7.7 等级映射与去重

**soar Severity → 我们的等级**（soar 实测范围是 **L0~L8**，不是 L1~L4）：

| soar Severity | 我们的等级 | 含义（soar 自己的语义） |
|---|---|---|
| L0 | **P0** | 高危操作（删列、删主键、索引顺序不匹配…） |
| L1 | **P0** | 严重性能问题 |
| L2 | **P1** | 中等 |
| L3 | **P1** | 中等 |
| L4 ~ L8 | **P2** | 轻微 / 风格 / 提示 |

L1 指标规则的等级由规则自己定义（§3.2.2），不走这个映射。

> **⚠️ 映射表的前提**：进入这张表的**必须已经过滤掉 `Item == "OK"` 的伪建议**（§3.7.3）。
> `L0` 在 soar 里有**双重语义** —— 既可能是伪建议（`Item=="OK"`），也可能是真高危
> （`ALT.003` 删除列 / `ALT.004` 删除主键外键 / `SEC.001` TRUNCATE / `SEC.003` 备份提醒）。
> ⇒ **过滤判据是 `Item`，不是 `Severity`**；按 Severity 丢 L0 会误杀这四条真高危规则。

**等级上限的硬约束（§3.7.1 证据等级的落地）**：

| 条件 | 等级上限 |
|---|---|
| `evidence_level == "measured"` | P0 |
| `evidence_level == "inferred"` | **P1**（soar 静态规则 / 启发式判断一律不得进 P0） |

**去重键**：`(severity_bucket, source_group, subject_key)`，
其中 `subject_key` 取规则码本身（soar 规则码唯一），或 L1 规则码。
**同一问题被两个来源同时报出时**（例如 L1 的 M02 扫描放大 vs soar 的 `CLA.001`）：

| 情形 | 处理 |
|---|---|
| 同一语义、同一来源 | 后者覆盖前者 |
| L1 与 soar 都报 | **保留两条，但按等级排序，报告里同屏展示**（一个来自指标，一个来自规则，互为佐证） |
| 平台事实判定与 soar 冲突 | **以平台判定为准，丢弃 soar 那条**（见 §3.7.8） |
| **一条 `measured` 与一条 `inferred` 指向同一问题** | **保留两条，但合并成一条建议**：`evidence_level = measured`，`evidence` 里同时挂上规则码作为佐证（**报告里显示"实测 + 规则双命中"**） |

#### 3.7.8 误报治理（实测发现）

> **实测 1（`CLA.001` 误报）**：soar 0.11.0 对
> `SELECT id FROM t_order WHERE user_id NOT IN (SELECT user_id FROM t_black) AND created_at > '2026-01-01'`
> 报了 **"最外层 SELECT 未指定 WHERE 条件"（`CLA.001`）** —— 但这条 SQL **明明有 WHERE**。
> 这是 soar 0.11.0 的**误报**（疑似没正确解析带子查询的 NOT IN 谓词）。
>
> **实测 2（`FUN.001` 误报，Phase 0 新增）**：
> `SELECT user_id, COUNT(*) FROM t_order GROUP BY user_id HAVING COUNT(*) > 10`
> 被报 **"避免在 WHERE 条件中使用函数或其他运算符"（`FUN.001`）** —— 但这条 SQL 的
> **WHERE 里根本没有函数**，函数在 `HAVING` 子句里。⇒ soar 把 HAVING 里的
> `COUNT(*)` 当成 WHERE 里的函数了。**这条误报比 `CLA.001` 更隐蔽**（CLA.001 至少
> 一眼能看出"这 SQL 有 WHERE"）。
>
> **实测 3（`ALI.001` 风格建议，`Severity=L0`）**：
> `SELECT t.id FROM t_order t WHERE ...` 被报 "建议使用 AS 关键字显示声明一个别名"
> —— **这不是缺陷，是风格偏好**。`L0` 同时承载「伪建议 / 真高危 / 风格建议」三种语义，
> 按 Severity 分级会把这类噪音与真高危混在一起（§3.7.3）。

⇒ 不能盲信 soar 的输出。**五条**治理：

1. **来源可见**：建议带 `source` 字段，报告里不同来源用不同标记（平台指标规则 / soar 规则 / 执行计划诊断）；
2. **事实判定优先**：平台自己判断「这条 SQL 有没有 WHERE」「是不是单语句」「是不是 SELECT」，
   与 soar 的判断冲突时**丢弃 soar 那条**（soar 误报的场景正属于此类）；
3. **人工复核出口**：导出物里每条建议都带来源，开发/DBA 看到来源不同会自己判断；
4. **证据等级 + 等级上限**（§3.7.1）：`inferred` 的建议最高只能 P1，
   不允许与 `measured` 同级混排 —— 这条把「soar 误报」的后果从「多一条噪音」限制在「最多一条待确认项」；
5. **已知误报规则清单**（Phase 0 实测累积，落到代码里当断言）：

| 规则码 | 误报形态 | 平台侧判定 |
|---|---|---|
| `CLA.001` | 带 `NOT IN (子查询)` 的 SQL 被报"未指定 WHERE 条件" | 平台自查「有无 WHERE」，有则丢弃这条 |
| `FUN.001` | `HAVING COUNT(*)` 之类被报"WHERE 中使用函数" | 平台自查「函数是否真在 WHERE 里」，不在则丢弃 |
| `ALI.001` | 别名风格建议（`Severity=L0`） | 归入 `inferred`，**不参与 P0/P1 判定**，只进"待确认项" |

> **另一类实测发现：soar 静态会「静默不触发」**（不是误报，是该报没报）。
> 例：`WHERE user_id = '123'` **未命中** `ARG.003`（隐式类型转换）——
> 静态模式不知道 `user_id` 是字符串还是数字，无从判定类型转换。
> ⇒ **"soar 没报"≠"没问题"**，必须靠 L1/L3 补齐表结构相关的判定（§3.7.3 能力边界表）。

> **另一类实测发现：soar 静态会「静默不触发」**（不是误报，是该报没报）。
> 例：`WHERE user_id = '123'` **未命中** `ARG.003`（隐式类型转换）——
> 静态模式不知道 `user_id` 是字符串还是数字，无从判定类型转换。
> ⇒ **"soar 没报"≠"没问题"**，必须靠 L1/L3 补齐表结构相关的判定（§3.7.3 能力边界表）。

##### ⚠️ E12：soar 静态在真实数据上的命中率是 **82.46%**，但**大部分是风格噪音**（Phase 0.5 实测）

> §3.8.6 那条"本例命中率为 0"是**1 条样本**的印象。
> Phase 0.5 用 prod **6,670 条真实指纹**跑完 soar 静态（`-report-type=json`、原始 `sample`、
> 30,000 字符闸门、30s 超时、16 并行），结论完全反过来：

| 项 | 值 |
|---|---|
| 命中真规则的 SQL | **5,500 条（82.46%）** |
| 伪建议 `Item=="OK"` | 974 条（14.60%） |
| 第二类伪建议 `Item=="ERR.000"`（soar 解析不了） | 457 条（6.85%） |
| 超时 / JSON 解析失败 | 22 / 16 |
| 单条耗时 P50 / P90 / max | 2.91 / 19.02 / 30.05 秒 |

**⇒ 命中率高 ≠ 有价值。** 各规则码命中 SQL 数（Top 8）：

| 规则码 | 命中 SQL 数 | 占比 | 性质 |
|---|---|---|---|
| `ALI.001` | 4,199 | **62.95%** | **纯风格**（建议用 `AS` 声明别名），无害但不是缺陷 |
| `CLA.001` | 2,257 | 33.84% | 已知误报（`NOT IN` 子查询） |
| `SUB.001` | 2,088 | 31.30% | 子查询相关 |
| `FUN.005` | 1,865 | 27.96% | 函数相关 |
| `ALI.003` | 1,758 | 26.36% | 别名/风格类 |
| `JOI.005` | 1,721 | 25.80% | JOIN 相关 |
| `SUB.006` | 1,654 | 24.80% | 子查询相关 |
| `ARG.006` | 1,565 | 23.46% | 参数/字面量相关 |

**实测噪音细分**：
命中集里**只有风格类规则**（`ALI.001`/`ALI.003`）的 SQL 有 **224 条（3.36%）**；
命中集里**只有已知误报规则**（`CLA.001`/`FUN.001`/`ALI.001`）的有 **330 条（4.95%）**；
剔除已知误报规则后仍命中 **5,170 条（77.51%）**，
**每条 SQL 的 soar 建议数从平均 5.11 条降到 4.02 条**。

⇒ **在已知误报清单之外，必须再加两条治理**（第 6、7 条）：

6. **高频低价值规则降级**：规则码命中 SQL 数超过 **20%** 的，一律降为 `inferred` + **不进"待整改项"**，
   只在报告附录里列"风格类提示"。按实测，首批降级清单为
   `ALI.001` / `CLA.001` / `SUB.001` / `FUN.005` / `ALI.003` / `JOI.005` / `SUB.006` / `ARG.006` / `COL.001` / `CLA.012`。
7. **每条 SQL 的建议数上限**：报告里**每条 SQL 最多输出 5 条建议**
   （按 `P0 → P1 → P2` 排序后截断，其余折叠成「另有 N 条同类提示」）——
   实测建议条数最长拖到 **23 条**，不设上限的话报告会被长尾淹没。

> 这两条是**代码层的硬约束**，Phase 1 必须写单元测试断言：
> ① 降级清单里的规则码产出的建议不得出现在"待整改项"；
> ② 单条 SQL 的建议数不得超过 5。

#### 3.7.9 报告渲染（`report_md` 怎么生成）

**报告不是把 soar 的 markdown 粘进来**，而是平台自己渲染 —— 因为要合并四个来源、排序、去重、
标来源、标降级、带上真实指标数字。

渲染器 `services/reporter.py`：**纯函数、无 IO**（输入固定 → 输出固定，可单测快照）。

```
# 慢 SQL 优化报告

## 一、基本信息
实例 / 库 / SQL 指纹 / 慢日志时间窗 / 引擎档位 / analysis_scope / 分析耗时

## 二、结论速览
P0/P1/P2 计数（按 evidence_level 分列）+ 一句话结论
（如"扫描 120 万行只返回 143 行，缺索引"）
★ 不出现 soar 的 ★ 评分 —— 实测它给一条全表扫描的 SQL 打 100 分，放进报告会直接误导

## 三、待整改项（measured，按 P0 → P1 → P2 排序）
每条：
  ### [P0] <标题>            ← 标题 + 等级 + 【实测】
  <详细说明>
  **证据**：<真实数字 / EXPLAIN 片段 / 索引清单>
  **改写建议**：<改写后完整 SQL>   ← 若有
  <来源标记>

## 四、待确认项（不直接算 P0，证据等级见每条「来源」）
每条：
  ### [待确认] <标题>        ← 不带 P0/P1 标签
  <规则原文说明>
  **依据**：<规则码 + 匹配片段>
  **来源**：soar 静态规则（规则推断）　← 证据等级只在这里说一次
  ★ **不再逐条写免责话术**（2026-12-24 调整：原模板的「**说明**：本条由静态规则匹配得出，
    未经实测验证，请人工确认后再改。」没有行动价值，报告里不出现）
    → docs/changelogs/2026-12-24_slowquery-report-drop-inferred-disclaimer.md

## 五、执行计划                ← 仅 L3 成功时
EXPLAIN 原始表格 + explain-digest 解读（☠️ 标记行重点高亮）

## 六、附录
soar 原始 json（折叠，**仅供追溯，不作为结论依据**） / 采集到的全部慢日志指标 /
分析时间戳 / 引擎降级记录 / 本次分析覆盖了哪些来源、哪些来源未覆盖及原因
```

##### 「没问题」与「没查到问题」必须分开说（2026-12-22 新增）

平台对"分析完了没发现毛病"和"某个来源没能给出结论"这两种情况，
**绝不能输出成同一个东西**：

| 实际情况 | 报告该怎么写 |
|---|---|
| 三层都跑了，全部无命中 | ✅ **「分析完成，未发现可自动判定的问题」** + 明确列出已覆盖的来源（指标 / soar 静态 / 执行计划） |
| 某一层降级或失败（如 L3 连不上实例） | ⚠ **「已完成的检查：指标层、soar 静态层。未完成的检查：执行计划层（原因：连接超时）」** —— **不能**写"未发现问题" |
| 某层无命中，但另一层有 | ✅ 照常输出建议，同时在"已覆盖来源"里说明"soar 静态层无命中"（**这是"该来源认为没问题"，不等于整条 SQL 健康**） |

> **这条为什么重要**：soar 静态对用户那条真实慢 SQL 给的是"100 分 / OK"。
> 如果平台沿用这个表达，报告会写成"soar 评估：100 分，无优化建议"——
> 而同一次分析里 L1 与 L3 明明给出了 3 条 P0。
> ⇒ **soar 的"OK"只能表述为"soar 静态层未命中文本反模式"，绝不能表述为"这条 SQL 没问题"。**


#### 3.7.10 端到端数据流（一条 SQL 的完整旅程）

```
慢日志表 fingerprint + sample + 指标
  ↓ collector.py（复用 slowlog.py 口径，冻结指标快照）
  ↓ classifier.py（sqlparse 分类 → select/meta/write/ddl/other/reject）
  ↓ engine.py 按档位编排：
     ├─ L1 指标规则（纯函数）           → List[Suggestion]
     ├─ L2 soar -report-type=json      → json.loads → List[Suggestion]
     ├─ L3 soar rewrite dml2select      → 只读 SELECT（写语句才走）
     ├─ L3 EXPLAIN 改写 + engine.query → 执行计划
     └─ L3 explain-digest              → 计划诊断 → List[Suggestion]
  ↓ 归一化 + 去重 + 等级映射 + 冲突裁决（§3.7.7 / §3.7.8）
  ↓ reporter.py（纯函数）→ report_md
  ↓ 落库 SlowQueryAnalysisItem（suggestions JSON + report_md + analysis_scope）
  ↓ 导出：xlsx / csv / markdown / html
```

#### 3.7.11 实样：这条 SQL 分析完，交付物长什么样

> **本节是设计稿里最重要的一节** —— 它回答"**最终给到开发手上的东西到底长什么样**"。
> 下面每一条数字都来自 2026-12-22 在 prod 上的**只读实测**（§3.8.6 同一条 SQL），
> **不是编出来的示例**。

##### 输入

```sql
SELECT id,user_id,agency_account_id,mobile_tel,real_name,invitation_code,serial_no,
       source,accept_no,accept_time,active_card_money, ... ,type
FROM agency_commission
WHERE (serial_no = '2026-11_…reward');
```

##### 交付物 ①：分析报告（平台内弹窗 / markdown 导出）

```markdown
# 慢 SQL 优化报告

## 一、基本信息

| 项 | 值 |
|---|---|
| 目标实例 | prod core for etc变更（172.20.2.9:6446） |
| 库 / 表 | hly_etc_agency . agency_commission（50 字段，98,634 行） |
| 慢日志指纹 | pt-query-digest fingerprint（字面量已归一化为 ?） |
| soar MD5 | 79F6F31327BC5255 |
| 分析档位 | online（L1 指标 + L2 soar 静态 + L3 在线 EXPLAIN） |
| 语句分类 | select（只读，未做任何写语句改写） |
| 已覆盖来源 | 指标层 ✅　soar 静态层 ✅（无命中）　执行计划层 ✅ |

## 二、结论速览

**该 SQL 对 serial_no 做等值过滤，但该列无索引，命中全表扫描
（EXPLAIN type=ALL，预计扫描 67,473 行）；建议补 idx_serial_no 单列索引
（serial_no 去重率 99.4%，最高频值仅 2 行），并裁剪 SELECT 列（47 / 50 列）。**

| 等级 | 待整改项（实测证据） | 待确认项（规则推断） |
|---|---|---|
| P0 | 3 | 0 |
| P1 | 1 | 1 |
| P2 | 0 | 0 |

> ⚠ soar 静态层**未命中任何文本反模式**（其原始输出为「100 分 / OK」）。
> **这不代表本 SQL 健康** —— soar 静态模式拿不到表结构，看不到缺索引与全表扫描。
> 本报告的结论来自指标层与执行计划层。

## 三、待整改项（measured —— 均有实测数字支撑）

### [P0] 过滤列 serial_no 无索引，查询走全表扫描

**证据**
- EXPLAIN：`type=ALL` · `possible_keys=NULL` · `key=NULL` · `rows=67473` · `Extra=Using where`
- 该表现有索引仅 4 条：PRIMARY(id) / idx_user_id / idx_invitation_code /
  idx_data_transfer_time —— **不含 serial_no**
- serial_no 分布：98,066 个不同值 / 98,634 行（去重率 99.4%），最高频值仅出现 2 次

**建议**
ALTER TABLE agency_commission ADD INDEX idx_serial_no (serial_no);

补索引后单次过滤预计从「扫描 67,473 行」降为「读取 1~2 行」。

来源：执行计划 + 索引清单 + 列统计　|　证据等级：实测

### [P0] 扫描放大比约 67,000 —— 扫 67,473 行只返回 1 行

**证据**
- 预估扫描行数 67,473（EXPLAIN rows） / 预期返回行数 1（等值过滤唯一）
- 放大比 ≈ 67,473 : 1

**建议**：补索引（同上）。补齐后放大比降至约 1:1。

来源：指标层 M02　|　证据等级：实测

### [P0] 执行计划可扩展性评级 ☠️ O(n) —— 随数据量线性劣化

**证据**
- explain-digest 判定：☠️ ALL: 最坏的情况, 从头到尾全表扫描
- scalability = ☠️ O(n)：表每增加 1 行，这条查询的扫描成本同步增加 1 行

**建议**：同 P0 第 1 条（补索引后不再是 O(n)）。

来源：执行计划诊断（explain-digest）　|　证据等级：实测

### [P1] 选取列数占表列数 94%（47 / 50）

**证据**
- 表共 50 个字段，本 SQL 的 SELECT 列出 47 个
- 其中三个备注列（`check_reduce_money_remark` / `other_reduce_money_remark` /
  `reward_add_balance_remark`，各 varchar(255)）**在 98,634 行里分别只有 0 / 9 / 50 行非空**
  （合计 59 行 = 0.06%）—— 对 99.94% 的行来说，选它们和没选一样

**建议**：可去掉这三个备注列。**但必须如实说明收益有限**（134 dev 等价表 A/B 实测：
无索引场景快 7.7%、有索引场景快 9.6% —— 因为 InnoDB 回表读的是**整行**不是按列读，
而这三列本身又几乎恒为 NULL）⇒ **这是"顺手做"级别，不是性能瓶颈级别**。
（v7 设计稿曾写"补索引后读取量会进一步放大，建议至少去掉三个备注列（合计 765 字符/行）"，
实测证明该说法不准确，已于 2026-12-22 依据 A/B 数据订正 —— 见 §3.8.7。）

来源：表结构元数据 + SQL 解析 + 列非空率统计　|　证据等级：实测

## 四、待确认项（不直接算 P0，证据等级见每条「来源」）

### [待确认] WHERE 条件外层有多余括号

**依据**：soar rewrite 规则 rmparenthesis

来源：soar rewrite（规则推断）

★ 原模板在此处还有一句「说明：静态规则匹配得出，无性能影响，属风格项。请人工确认后再改。」
  —— 2026-12-24 已移除这类免责话术，证据等级只在「来源」里说一次
  → docs/changelogs/2026-12-24_slowquery-report-drop-inferred-disclaimer.md

## 五、执行计划

| id | select_type | table             | type | possible_keys | key  | rows | filtered | scalability | Extra       |
| 1  | SIMPLE      | agency_commission | ALL  | None          | None | 0    | 10.00%   | ☠️ O(n)     | Using where |

**soar explain-digest 解读**
- ☠️ ALL: 最坏的情况, 从头到尾全表扫描.
- Using where: WHERE 条件用于筛选出与下一个表匹配的数据然后返回给客户端.
  除非故意做的全表扫描, 否则连接类型是 ALL 或者是 index,
  且在 Extra 列的值中没有 Using Where, 则该查询可能是有问题的.

## 六、附录

**各来源覆盖情况**

| 来源 | 状态 | 覆盖了什么 | 没覆盖什么 |
|---|---|---|---|
| 指标层 L1 | ✅ 已完成 | 扫描行数 / 扫描放大 / 执行计划评级 | SQL 写法本身 |
| soar 静态层 L2 | ✅ 已完成 | —（本次无命中） | 缺索引 / 列过宽 / 全表扫描（静态模式无表结构） |
| 执行计划层 L3 | ✅ 已完成 | 走没走索引 / 扫多少行 / 可扩展性 | SQL 写法反模式 |

**soar 原始输出（已按规则过滤伪建议，保留供追溯）**

{"79F6F31327BC5255": {"OK": {"Item": "OK", "Severity": "L0", "Summary": "OK",
                             "Content": "OK", "Case": "OK", "Position": 0}}}
→ Item == "OK" ⇒ 伪建议，**已丢弃**（注意：Severity 同为 L0，但本例若是
   ALT.003/SEC.001 等真高危规则，Item 不为 "OK"，必须保留 —— §3.7.3）

**口径与局限**
- `rows=67,473` 是优化器的**估算值**，与实时 `COUNT(*)` 98,634 行有出入（MySQL 8.0
  持久化统计未刷新），本报告用估算值做判定、用实时值做佐证；
- 本报告未覆盖该实例的慢日志采集（该实例不在慢日志采集列表内），
  指标层数据来自 performance_schema 快照；
- 补索引前后的对比需在 134 dev 用等价表验证（生产环境不删库表、不做 DDL 演练）。
```

##### 交付物 ②：整改单（发给开发的 xlsx / markdown）

`整改单` sheet 的列与一行样例：

| # | 实例 | 库.表 | SQL 指纹 | 等级 | 证据等级 | 问题 | 实测证据 | 建议动作 | 改写建议 | 来源 | 状态 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | prod core for etc变更 | hly_etc_agency.agency_commission | `SELECT … WHERE (serial_no = ?)` | **P0** | 实测 | 过滤列无索引，全表扫描 | `type=ALL` `key=NULL` `rows=67473`；表索引 4 条不含 `serial_no`；`serial_no` 去重率 99.4% | 补单列索引 | `ALTER TABLE agency_commission ADD INDEX idx_serial_no (serial_no)` | 执行计划 + 索引清单 | 待整改 |
| 2 | 同上 | 同上 | 同上 | **P0** | 实测 | 扫描放大比 ≈ 67,000 | 扫 67,473 行 / 返 1 行 | 补索引（同行 1） | — | 指标层 M02 | 待整改 |
| 3 | 同上 | 同上 | 同上 | **P0** | 实测 | 执行计划可扩展性 ☠️ O(n) | explain-digest：全表扫描，O(n) | 补索引（同行 1） | — | 执行计划诊断 | 待整改 |
| 4 | 同上 | 同上 | 同上 | P1 | 实测 | 选取列占 94%（47/50） | 表 50 列，SQL 取 47 列，含 3 个 255 字符备注列 | 裁剪 SELECT 列表 | `SELECT id,user_id,…,serial_no FROM agency_commission WHERE serial_no = ?` | 表结构元数据 | 待整改 |
| 5 | 同上 | 同上 | 同上 | 待确认 | 规则推断 | WHERE 外层多余括号 | soar rewrite: rmparenthesis | 人工确认后清理 | `… WHERE serial_no = ?` | soar rewrite | 待确认 |

- **`证据等级` 是必填列** —— 开发据此区分"平台实测出来的"与"规则猜出来的"（§3.7.1）；
- **`建议动作` 与 `改写建议` 分开** —— 前者是要人做的事，后者是可直接粘贴的 SQL；
- **一行一个问题** —— 同一个 SQL 拆成多行（行 1/2/3 是同一个根因的三种证据），
  这样开发能按行销项，不会以为有三个独立问题。

> **对照一下"没优化前的设计会产出什么"**：
> 如果沿用 soar 静态的原始输出，这份整改单会是**一张空表**（`100 分 / OK`），
> 开发拿到手什么都不知道；而现在拿到的是 5 行、每行带数字与可执行 SQL 的整改项。
> 这就是 §3.7.3 / §3.7.7 / §3.7.9 三处改动的实际价值。

### 3.8 组件选型评估（2026-12-22 实测后定案）

> 触发问题：**"soar 版本要先升级到最新吗"** / **"有没有更好的 sql 优化组件"**。
> 下面每条都有实测或官方文档依据，不是查资料抄的。

#### 3.8.1 soar 要不要升级？—— 不用升，因为没有更新的 release

| 事实 | 来源 |
|---|---|
| 上游 XiaoMi/soar 的**最后一个 release 就是 v0.11.0（2019-01-21）** | release-tracker / StarRank / 各版本时间线均标 `0.11.0 LATEST` |
| master 分支 2023-12 之后有提交但**再没打过 tag** | 主仓库 last commit ≈ 1095 天前，PR 数 0 |
| prod 现装的就是这个版本 | `soar -version` → `Version: 2019-01-21 ... 0.11.0-16-gc12ae96` |

⇒ **没有"更新的版本"可升**。想用新代码只能自己编译 master，那不是 release，风险自担。
⇒ **决定：保持 v0.11.0**，dev 装**同版本**（保证 dev/prod 行为一致）。

#### 3.8.2 要不要换掉 soar？—— 不换，但砍掉它最危险的那个用法

| 方案 | 评价 | 结论 |
|---|---|---|
| **整体换掉 soar** | 没有更好的开源等价物：Bytebase 是独立平台（集成成本不可接受）、SQLAdvisor 规则少且**无结构化输出**、阿里/腾讯的 SQL 优化器闭源 | ❌ 不换 |
| **soar 静态模式（无 dsn）** | 125 条规则 + 中文标题/说明/反例 + 改写能力（`or2in`/`unionall`/`dml2select`…），**不连库、零风险** | ✅ **保留为主力** |
| **soar online-dsn 模式** | 官方文档明说：「会根据 sql 语句，**从线上环境的数据库连接实例拷贝数据表到测试环境的数据库连接实例，然后在测试环境下执行 sql 语句进行分析**」；`-cleanup-test-database` 参数的存在本身就是证据（"删除 1 小时前生成的临时库表"）；`test-dsn 需要 root 权限`（要建库表） | ❌ **整个弃用**（见 §3.8.3） |
| **SQLAdvisor**（prod 已装） | 纯静态、不导表；但输出纯文本、规则少、无 json | 🟡 可作**可选补充引擎**，不作主力 |
| **sqlglot** | 活跃维护、支持 MySQL 8.0 方言的 SQL 解析库 | 🟡 暂不引入（sqlparse 实测够用：CTE 准、字面量不误判）；将来要做 SQL 改写/格式化再说 |
| **Archery 自带审核规则** | `sql/plugins/` 下只有 my2sql / password / plugin / pt_archiver / schemasync / soar / sqladvisor —— **没有独立规则引擎**，Archery 的审核规则是配置化规则组，**不能直接当建议引擎用** | ❌ 不可用 |

#### 3.8.3 弃用 soar online-dsn 带来的两个后果

**后果 1（正面）：L3 的执行计划我们自己拿，不再让 soar 碰生产。**

```
旧方案: soar -online-dsn=<生产> -test-dsn=<archery库>   ← 会导表 + 在 archery 库执行
新方案: engine.query("EXPLAIN " + sql)                   ← 我们自己连, 只读, 只发 EXPLAIN
        ↓ 把 EXPLAIN 的表格文本喂给 soar
        soar -report-type=explain-digest                  ← 只吃文本, 不需要任何 dsn
```

`explain-digest` 只需要 EXPLAIN 的**表格文本**，不需要连库 ⇒ **既有 soar 的专业解读，又零导表风险**。

**后果 2（风险）：soar 基于真实表结构给的多列索引建议拿不到了。**
`star2columns`（补全列名）、多列索引建议都依赖 online-dsn 采样。
⇒ **用 `performance_schema` + `information_schema` 补位**（§3.8.4），
且**不引入任何"把生产数据搬到测试库"的行为**。

#### 3.8.4 指标源升级：`performance_schema` 作为主指标源

> **实测（prod 业务实例 172.20.2.205:3306，MySQL 8.0.22）**：
> `performance_schema = ON`，`digests_size = 10000`（已满），
> `events_statements_summary_by_digest` 现有 **10,000 条** digest，
> **19 个与建议直接相关的字段全部存在**，且已有可观的命中量：
> `SUM_NO_INDEX_USED` 命中 **891** 条、`SUM_SELECT_FULL_JOIN` **89** 条、
> `SUM_CREATED_TMP_DISK_TABLES` **17** 条。`sys` schema 也可用（29+ 视图）。

**perf_schema 相对慢日志聚合的五个优势**：

| # | 优势 |
|---|---|
| 1 | **零采集成本** —— MySQL 原生，不需要 pt-query-digest 定时跑 |
| 2 | **覆盖全量 SQL**，不只是超过 `long_query_time` 的慢 SQL —— 高频小查询也能抓 |
| 3 | **字段专业且直接对应建议**：`SUM_NO_INDEX_USED` / `SUM_NO_GOOD_INDEX_USED`（有索引却没用上，慢日志没有这个维度）/ `SUM_SELECT_FULL_JOIN` / `SUM_CREATED_TMP_DISK_TABLES` / `SUM_SORT_MERGE_PASSES` vs `SUM_SORT_RANGE`（文件排序 vs 索引排序）/ `SUM_LOCK_TIME` |
| 4 | **`DIGEST_TEXT` 就是归一化 SQL**（字面量 → `?`），与慢日志 `fingerprint` 同源，**不泄露业务数据** |
| 5 | **自带时间维度**：`FIRST_SEEN` / `LAST_SEEN` / `COUNT_STAR` / `SUM_TIMER_WAIT`（累计耗时） |

**代价与对策**：

| 代价 | 对策 |
|---|---|
| perf_schema 是**实例级**的，要连目标实例查 | online 档本来就要连；static 档则只读慢日志侧（走 §3.2 的慢日志指标） |
| `digests_size=10000` 会**滚动淘汰**旧 digest | 分析时**当场取快照**落库（和慢日志指标一样冻结），不做事后重算 |
| `SUM_TIMER_WAIT` 是皮秒 | 统一换算成秒再展示 |
| 需要 `SELECT` 权限读 perf_schema | prod 的 Archery 账号已有（实测能查） |
| **`SUM_NO_INDEX_USED` 会漏报全表扫描** | `static` 档已无 `Full_scan_cnt` 可用（M01 已删，见 §3.2.2）；`online` 档用 `SUM_ROWS_EXAMINED / COUNT_STAR`（平均扫行/次）判定，`SUM_NO_INDEX_USED` 只作佐证（§3.2.2、§3.8.6） |
| **平台自身的采集查询会挤占 digest 槽位** | prod 实测：Archery 自己的 `SELECT … FROM performance_schema.events_statements_summary_by_digest` 累计跑了 **9,275,563 次** / **21,346,241,015 次** ⇒ 10,000 条上限很快被轮换掉，**必须当场取快照**（见上一行） |

**⇒ 双源设计**：

| 指标来源 | 覆盖范围 | 用途 | 需要连库 |
|---|---|---|---|
| `performance_schema.events_statements_summary_by_digest` | **全量 SQL**（含高频） | 主要指标源 | 是（只读） |
| `mysql_slow_query_review_history`（慢日志聚合） | 仅慢 SQL，但有 pt 特有的字段（`full_scan_cnt` / `Tmp_table_on_disk_cnt` / `Filesort_on_disk_cnt` / `Query_time_pct_95`） | 补充 + 与慢日志页口径对齐 | 否 |
| 两者都取 | — | **交叉验证**（同一 SQL 在两个源都命中 → 置信度更高；只有 perf_schema 命中 → 高频语句，优先整改） | 部分 |

> **交叉验证是白送的质量提升**：慢日志看不到的高频语句由 perf_schema 兜住，
> 慢日志独有的 P95 / 落盘细节由慢日志兜住。
> 实测已经看到价值：一条 `UPDATE accesscard_entityaccount SET STATUS=? WHERE id=?`
> 执行 **3,548 万次 / 累计 190 万秒**，一条查 `performance_schema` 的 SELECT 跑了 **927 万次** ——
> 这类语句**在慢日志里根本看不到**（它们单次太快，不触发 long_query_time），
> 但累计起来是巨大的负载，正是本功能应该抓出来的东西。

#### 3.8.5 顺带登记的既有隐患（不在本期范围）

| 隐患 | 位置 | 说明 |
|---|---|---|
| **现有「优化工具」可能把生产表 COPY 到 archery 库** | `sql/sql_optimize.py::optimize_soar` 同时传了 `online-dsn`（生产实例）与 `test-dsn`（110 的 archery 库，`allow-online-as-test=False`） | 按 soar 官方文档，该模式会从线上库拷数据表到 test-dsn 并在 test-dsn **执行 SQL**。⇒ 现有「优化工具 → 获取优化建议」每次调用都可能触发。**本功能不继承这个行为**；是否单独收敛现有入口，另议 |
| prod archery 库里**未发现** soar 临时表 | 110 prod `archery` 库 59 张表 | 说明该路径在 prod 上未被触发或被清理过 —— **但这不能证明它安全**（没触发 ≠ 不会触发） |

#### 3.8.6 端到端走查：一条真实慢 SQL，各层分别给出什么

> 本节是 2026-12-22 在 prod 上**真跑**出来的逐字结果（脚本见 §11），用来回答一个关键问题：
> **"用 soar 分析这条慢 SQL，会给出什么建议？"**
> 结论先说：**soar 静态模式给不出任何有效建议**（给的是"100 分 / OK"），
> 真正的问题只有 **EXPLAIN + 指标**两层才能说出来。

**样例 SQL**（生产上真实出现过，已脱敏）：

```sql
SELECT id,user_id,agency_account_id,mobile_tel,real_name,invitation_code,serial_no,
       source,accept_no,accept_time,active_card_money, ... ,type
FROM agency_commission
WHERE (serial_no = '2026-11_…reward');
```

**事实基线（prod 只读实测）**：

| 项 | 实测值 |
|---|---|
| 落点 | `hly_etc_agency.agency_commission`，50 字段，`COUNT(*)` = **98,634** 行 |
| 索引 | **只有 4 条**：`PRIMARY(id)` / `idx_user_id` / `idx_invitation_code` / `idx_data_transfer_time` —— **`serial_no` 无索引** |
| `serial_no` 选择性 | 98,066 个不同值 / 98,634 行（去重率 **99.4%**），最高频值也只出现 2 次 ⇒ 教科书级"必须建索引"场景 |
| EXPLAIN | `type=ALL` / `possible_keys=NULL` / `key=NULL` / `rows=67473` / `filtered=10.0` / `Extra=Using where` ⇒ **全表扫描** |
| 慢日志采集 | 该实例 `172.20.2.9:6446` **不在** prod 慢日志 hostname 列表内 ⇒ **慢日志统计 tab 里永远看不到这条 SQL** |
| perf_schema | 该实例 `WHERE \`serial_no\` = ?` 的 digest **查不到**（digest 表已满 10,000 条，滚动淘汰） |

**第 1 层：L2 soar 静态（不带 online-dsn）—— 什么都没有**

```
# Query: 79F6F31327BC5255
★ ★ ★ ★ ★ 100分
## OK
```

json（解析器实际吃到的）：

```json
{"79F6F31327BC5255": {"OK": {"Item": "OK", "Severity": "L0", "Summary": "OK",
                             "Content": "OK", "Case": "OK", "Position": 0}}}
```

- **静态模式没有表结构** ⇒ 不知道有没有索引、不知道有几列 ⇒ **一个问题都发现不了**；
- 连 `COL.001`（不建议 `SELECT *`）都没报 —— 47 列全查这种问题它**看不见**；
- `rewrite` 的输出只去掉了一层冗余括号（`rmparenthesis`），没有实质改写。

**第 2 层：L3 `explain-digest` —— 才说出真相**

```
| id | select_type | table             | type | possible_keys | key  | rows | filtered | scalability | Extra       |
| 1  | SIMPLE      | agency_commission | ALL  | None          | None | 0    | 10.00%   | ☠️ O(n)     | Using where |
```

- ☠️ **ALL**: 最坏的情况, 从头到尾全表扫描.
- **Using where**: WHERE 条件用于筛选出与下一个表匹配的数据然后返回给客户端.
  除非故意做的全表扫描, 否则连接类型是 ALL 或者是 index, 且在 Extra 列的值中没有 Using Where,
  则该查询可能是有问题的.

**第 3 层：L1 指标 —— 给出数字**

| 层 | 规则 | 级别 | 建议 |
|---|---|---|---|
| L3 | 全表扫描（`type=ALL`） | P0 | 平均扫行/次 ≈ 表行数（EXPLAIN `rows=67,473`），无索引可用；建议按 WHERE 条件建索引 |
| L1 | M02 扫描放大 | P0 | 扫 67,473 行只返 1 行，放大比 ≈ **67,000** |
| L1 | 缺索引（信息补位） | P0 | 建议 `ALTER TABLE agency_commission ADD INDEX idx_serial_no (serial_no)`；`serial_no` 去重率 99.4%、最高频值仅 2 行 ⇒ 单列索引即可，收益极大 |
| L3 | `type=ALL` + `☠️ O(n)` | P0 | 最坏情况，从头到尾全表扫描 |
| L3 | `Using where` | P2 | 逐行过滤，无法下推 |
| 平台补充 | 列过宽 | P1 | SELECT 了 **47 / 50 列**，实际业务只用少数几列；建议改列清单 |

**⇒ 四条写进设计的结论**：

1. **soar 静态单独用在真实慢 SQL 上，本例命中率为 0** —— 它只查文本反模式，看不到索引与列数。
   ⇒ L2 **不能**单独作为"建议引擎"对外承诺，必须与 L1（指标）+ L3（执行计划）联合；
   对外的话术是"soar 静态 + 平台指标 + 执行计划解读"三层。
   ⇒ **样本量说明（Phase 0.5 已补齐）**：这是 1 条样本的结论，不足以断言"命中率恒为 0"。
   **Phase 0.5 用 prod 6,670 条真实指纹跑完全量后，实际命中率是 82.46%（5,500 / 6,670）** ——
   与单样本印象完全相反。但 `ALI.001`（建议用 `AS` 声明别名）一条就命中 **62.95%** 的 SQL，
   是**纯风格噪音** ⇒ **命中率高不等于有价值**，必须按规则码做降级治理（§3.7.8 E12）。
2. **soar 的 `OK` 是伪建议**（`Item=="OK"` / `Severity=="L0"`）—— 解析器必须**显式丢弃**，
   否则健康 SQL 会被映射成 P0（§3.7.3 已有该要求，这里再确证一次）。
3. **soar 静态的价值在 125 条启发式规则**（`COL.*` / `ARG.*` / `KEY.*` / `JOI.*` 等）——
   对**文本层面的反模式**确实有效（`SELECT *` / `NOT IN` / `OR` 多分支 / `LIKE %x` …），
   本次这条 SQL 恰好不落在任何一条的覆盖范围内。
4. **慢日志采集存在覆盖缺口** —— 实例没采慢日志 ⇒ 慢日志 tab 看不到 ⇒ perf_schema 也可能已淘汰。
   ⇒ 平台必须给"**该实例未采集慢日志**"的明确提示，否则 DBA 会误以为"平台没记录 = 没问题"。
   ⇒ 另：perf_schema 的 digest 会被平台自己的采集查询挤占（§3.8.4），分析必须**当场取快照**。

#### 3.8.7 加索引到底值多少 —— 134 dev 等价表 A/B 实测（2026-12-22）

> **为什么要做这个实验**：设计稿 v7 写"补索引后读取量会进一步放大，建议去掉三个备注列"——
> 这是一句**没有实测支撑的推断**，而且很可能是错的。
> ⇒ 在 134 dev 复刻 prod 的 `agency_commission`（**结构逐字复制 prod 的 `SHOW CREATE TABLE`**），
> 灌入 **98,634 行**、数据分布对齐 prod，做加索引前后的 A/B。

**等价表保真度核对**

| 项 | prod 实测 | 134 dev 等价表 |
|---|---|---|
| 行数 | 98,634 | 98,634 ✅ |
| `serial_no` 去重率 | 99.42% | 99.43% ✅ |
| `check_reduce_money_remark` 非空 | 0 行 | 0 行 ✅ |
| `other_reduce_money_remark` 非空 | 9 行 | 98 行（量级一致） |
| `reward_add_balance_remark` 非空 | 50 行 | 49 行 ✅ |
| 索引 | 4 条（含 PRIMARY） | 4 条，含 idx_serial_no 前完全一致 ✅ |
| 表结构 | — | **prod `SHOW CREATE TABLE` 逐字复制**（50 列 / utf8mb4_bin / ROW_FORMAT=DYNAMIC） |

**A/B 结果（每场景 7 次取中位）**

| 场景 | EXPLAIN | 耗时中位 | 相对现状 |
|---|---|---|---|
| **A 现状**：无索引 + SELECT 47 列 | `type=ALL` `key=NULL` `rows=96061` `Extra=Using where` | **224.16 ms** | 1.0× |
| B 无索引 + 裁掉 3 个 remark 列 | 同上 | 206.98 ms | 1.08× |
| **C 有索引 + SELECT 47 列** | `type=ref` `key=idx_serial_no` `rows=1` `filtered=100.0` | **0.88 ms** | **255.8×** |
| D 有索引 + 裁掉 3 个 remark 列 | 同上 | 0.79 ms | 282.9× |

**三条结论**

1. **补索引是决定性收益**：224.16 ms → 0.88 ms，**约 256 倍**。
   计划从 `type=ALL / rows=96061` 变成 `type=ref / rows=1 / filtered=100.0`。
   ⇒ 平台给这类建议时，**应该直接给出预期量级**（"全表扫描 → 索引查找，约两个数量级"），
   而不是只说"建议加索引" —— 开发才有动力去做；
2. **裁剪 SELECT 列的收益只有 7.7% ~ 9.6%**（不是数量级差异）——
   原因是 **InnoDB 回表读的是整行，不是按列读**。
   ⇒ **订正 v7 设计稿的错误推断**："补索引后读取量会进一步放大，所以要裁剪列" —— 不成立。
   裁剪列可以顺手做（那三列 99.94% 的行为 NULL），但**不能和加索引放在同一个优先级**，
   否则开发会去改业务代码，而真正的 256 倍收益在 DDL 上；
3. **加索引的代价可量化**：索引体积 ≈ 数据量的 55%（dev 实测 索引 19.1 MB / 数据 33.6 MB），
   写入时多一次索引维护 —— 对这张写多读少的结算表，**净收益压倒性**。

**实验纪律**：A/B 全程在 **134 dev** 完成；`sqbench` 库跑完即 `DROP DATABASE` 清理干净；
**110 prod 未做任何 DDL、未建任何表**（prod 侧只跑了 `SHOW CREATE TABLE` / `EXPLAIN` 等只读语句）。

**⇒ 平台层面的一条设计结论**：L1 指标规则命中"缺索引/全表扫描"类问题时，
建议文案里应带上**实测的量级对比**（需要执行计划 + 表统计才能给出），
不能只给一句"建议加索引"—— 这正是 §3.7.1 `evidence_level=measured` 的价值所在。

**另外三条 prod 只读实测事实（同样影响建议内容）**

| # | 事实 | 对建议的影响 |
|---|---|---|
| **E2** | 目标 `serial_no = '2026-11_1372648483828072457reward'` 在 prod **实际 0 行**（`SELECT COUNT(*) ... WHERE serial_no = ?` = 0） | **查不到的单号与查得到的单号，成本完全一样** —— 照样付 224 ms 全表扫描。⇒ 建议文案要写清"即使查无结果也要扫全表" |
| **E3** | `serial_no` **格式三类并存**：`YYYY-MM-` 65%（64,225 行，长度 39~40）/ `YYYYMM` 28%（27,846 行，长度 25~28）/ `YYYY-MM_` 7%（6,563 行，长度 32~33） | ① **不能用前缀索引**（前缀不统一 + 单前缀约 4,500 行 = 一个月的量）；② 若业务按月查必须写 `LIKE '2026-11%'` ⇒ **走不了索引**，这是比本条 SQL 更大的坑，应单列一条建议 |
| **E4** | prod 表 25.6 MB / 98,634 行 / 平均行长 397 字节；**创建于 2026-06-09**，按 `serial_no` 月份前缀推算**每月新增约 4,500 行** | 全表扫描成本**线性增长** ⇒ 越晚加索引越贵；建议里要写"当前 25.6 MB，按每月 4,500 行增长，一年后扫描量接近翻倍" |

---

## 4. 数据模型

### 4.1 放哪

新建**常驻** Django app `sql/extensions/slowquery_analyzer/`（参照 `sql/extensions/ddl_gh_ost/` 目录约定）：

```
sql/extensions/slowquery_analyzer/
├── __init__.py
├── apps.py
├── models.py            # SlowQueryAnalysisBatch / SlowQueryAnalysisItem
├── views.py             # 触发分析 / 批次状态 / 条目详情 / 导出
├── services/
│   ├── collector.py     # 取数：复用 slowlog 口径，快照 SQL + 指标
│   ├── engine.py        # 引擎调度：按档位跑 L1~L4
│   ├── rules.py         # L1 规则引擎（纯函数，无 IO）
│   ├── shard.py         # django-q2 分片 worker
│   └── exporter.py      # xlsx / csv / markdown / html 导出
├── templates/slowquery_analyzer/
│   ├── batch_list.html
│   ├── batch_detail.html
│   └── report_modal.html
├── migrations/
└── urls.py
```

### 4.2 为什么不复用 `mysql_slow_query_review`

| 原因 | 说明 |
|---|---|
| **schema 不归我们管** | 该表 `managed=False`，结构由 pt-query-digest 的 `--review` 决定，加字段会被采集脚本/版本升级打乱 |
| **语义不同** | 它的 `reviewed_by` / `reviewed_on` / `comments` 是"人工审核"语义；分析结果是机器产出，要能版本化（同一 SQL 不同时间窗建议可能不同） |
| **生命周期不同** | 采集表随慢日志滚动；分析结果要按批次保留、可回溯、可重跑对比 |
| **规模不同** | 采集表 prod 已 109,857 行明细；分析结果每次批次新增，需要独立的批次维度 |

### 4.3 两张表

**SlowQueryAnalysisBatch（分析批次）**
| 字段 | 类型 | 说明 |
|---|---|---|
| id | BigAutoField | |
| instance_name | CharField(100) | 被分析实例 |
| db_name | CharField(100, blank) | 数据库筛选（空 = 全部） |
| start_time / end_time | DateTime | 慢日志统计时间窗 |
| engine_level | CharField(20) | `static` / `online` / `full` |
| total / success / failed | IntegerField | 条目计数（由条目实时聚合，见 §5.4） |
| status | CharField(20) | **派生**，不落库（见 §5.4） |
| trigger_type | CharField(10) | `batch`（批量）/ `single`（单条） |
| created_by / created_by_display | CharField | |
| create_time / finish_time | DateTime | |
| error_message | TextField(blank) | 批次级失败原因（如引擎档位不可用） |

**SlowQueryAnalysisItem（单条 SQL 的分析结果）**

| 字段 | 类型 | 说明 |
|---|---|---|
| id | BigAutoField | |
| batch | FK(Batch, CASCADE) | |
| checksum | CharField(32) | 慢日志指纹 checksum（**跨实例会重复**，故唯一键要带 instance） |
| instance_name | CharField(100) | |
| db_name | CharField(100, blank) | |
| sql_fingerprint | TextField | 归一化 SQL（**天然脱敏**） |
| sql_sample | TextField | 原始样例（含真实字面量；导出默认原样，可配置脱敏，见 §7.3） |
| metrics | JSONField | 慢日志指标快照（§3.2 指标字段） |
| level | CharField(2) | 建议等级 P0/P1/P2 |
| analysis_scope | CharField(20) | `full`（SELECT 走了 L3 在线）/ `dml_to_select`（写语句转只读后分析）/ `static_only`（DDL 等，不连库）/ `rejected`（被安全规则拦下） |
| suggestions | JSONField | 结构化建议列表（统一 Suggestion 结构，见 §3.7.1） |
| report_md | TextField | Markdown 报告（给人看） |
| engine_used | CharField(20) | 实际生效的引擎 |
| status | CharField(20) | `pending` / `running` / `success` / `failed` / `skipped` |
| error_message | TextField(blank) | 单条失败原因 |
| duration_ms | IntegerField | 单条耗时 |
| heartbeat_at | DateTime(null) | 卡死检测用（§5.5） |
| create_time / update_time | DateTime | |

唯一约束：`(instance_name, checksum, batch)`。

> **checksum 跨实例会重复**：pt-query-digest 的 checksum 是 SQL 指纹的 md5，同一条 SQL 落在两个实例上 checksum 一样。所以"某条 SQL 的最新分析结果"不能只按 checksum 查，必须带 instance_name。

### 4.4 迁移策略

- 新 app 常驻进 `INSTALLED_APPS`（参照 `sql/extensions/ddl_gh_ost/`）；
- `sql/models.py` **一行不动**（新增表全部在本 app 的 `models.py`）；
- 用 Django 标准 `makemigrations` + `migrate`。

---

## 5. 后端设计

### 5.1 端点清单

| 方法 | 路径 | 权限 | 用途 |
|---|---|---|---|
| POST | `/slowquery/analysis/start/` | `sql.slowquery_analyze` | 批量触发分析（body: instance_name / db_name / 时间窗 / 勾选的 SQLId 列表 / engine_level） |
| POST | `/slowquery/analysis/start_topn/` | `sql.slowquery_analyze` | **TOP N 触发**（body: instance_name / db_name / 时间窗 / N / 排序键），按当前排序键取前 N 条，走同一批次链路 |
| POST | `/slowquery/analysis/start_single/` | `sql.slowquery_analyze` | 单条触发（body: instance_name / SQLId / engine_level） |
| GET | `/slowquery/analysis/batches/` | `sql.menu_slowquery` | 批次列表（分页 + 过滤） |
| GET | `/slowquery/analysis/batch/<id>/` | `sql.menu_slowquery` | 批次详情（含条目列表） |
| GET | `/slowquery/analysis/item/<id>/` | `sql.menu_slowquery` | 单条完整报告 |
| POST | `/slowquery/analysis/retry/<item_id>/` | `sql.slowquery_analyze` | 单条重试 |
| GET | `/slowquery/analysis/export/<batch_id>/<fmt>/` | `sql.slowquery_export` | 导出 xlsx / csv / md / html |
| GET | `/slowquery/analysis/batch_status/<id>/` | `sql.menu_slowquery` | 进度轮询（批次汇总 + 条目状态） |

### 5.2 取数（collector）

复用 `sql/slowlog.py::slowquery_review` 的**同一套查询口径**（`SlowQuery` + `SlowQueryHistory` 聚合），额外把 §3.2 的指标字段一并聚合出来。

要点：
- 取数按 `instance_name` 过滤（`slowqueryhistory__hostname_max = host:port`，与现有实现一致）；
- 聚合粒度 = 与列表页一致（每条 fingerprint 一行），保证"列表里看到的行"与"分析的对象"一一对应；
- 指标快照在**触发时**冻结 —— 慢日志在持续增长，事后重算会导致同一条 SQL 前后指标不一致；
- **两种入口，同一条取数路径**：
  - 勾选入口 —— 前端传 SQLId 列表，按列表顺序建条目；
  - **TOP N 入口**（已拍板要做）—— 前端传 N + 排序键，后端用同一套聚合查询按该排序键取前 N 条
    （默认排序键 = 执行总次数倒序，与列表页默认一致），再建条目。
    两条入口产出的批次在数据结构和后续流程上**完全一致**，只是条目的选取方式不同。

### 5.3 分片调度（shard）

```
批次创建
  ├─ 建 N 条 item（status=pending）
  ├─ 切片：SHARD_SIZE 条/片（默认 10）
  └─ for each shard:
         async_task(
             "sql.extensions.slowquery_analyzer.services.shard.run_shard",
             batch_id, shard_index,
             timeout=CUSTOM_SLOWQUERY_SHARD_TIMEOUT,   # 默认 900s
             ack_failure=True,                        # 失败不重投
             group=f"slowquery-analysis-{batch_id}",
         )
```

**worker 函数的三条纪律**（全部来自 2026-12-18 工单执行顺序设计的教训 + 本次源码核实）：

1. **不 raise**：worker 内部把每条 SQL 的异常吃住，写进 `item.status=failed` + `error_message`。
   → 依据：django-q2 的 redis broker 是 `rpush`/`blpop` 的 fire-and-forget 模型（`django_q/brokers/redis_broker.py`），
   失败任务**不会自动重投**，raise 等于静默丢单。
2. **逐条落库**：每条 SQL 分析完立即 `save()`，不攒到最后。
   → 依据：`Q_CLUSTER.timeout=60`，超时由 guard 判定后 `reincarnate` 整个 worker 进程，任务在队列里直接消失；
   逐条落库保证"进程被打死也只丢当前这一条"，且已完成部分的进度不丢。
3. **批次终态不依赖 django-q**：`batch.status` 由条目实时派生（§5.4），worker 不负责写批次终态。
   → 依据：django-q2 的 `hook` / `post_execute` 在 worker 被 kill 时不会触发，靠它回写必然出现"状态永远停住"。

### 5.4 状态派生（不落库）

> 原则：**状态存两处必然打架**（gh-ost 那边已踩过"progress 快照与终态不一致"的坑）。

| 实体 | 状态 | 来源 |
|---|---|---|
| Batch.status | `running` / `success` / `partial` / `failed` | **派生**：全部条目 success → success；有 failed → partial；全部 failed → failed；存在 pending/running → running |
| Batch.total / success / failed | 计数字段 | **派生**：`item.objects.filter(batch=...).values('status').count()`，读时算，不落库 |
| Item.status | 落库 | 这是真实的执行状态，不是派生 |

Batch 表里**不设** `status` / `total` / `success` / `failed` 列，避免两处状态打架。

### 5.5 卡死检测（stale）

worker 被 guard 杀掉时，条目的 `status` 会永远停在 `running`。对策：

- item 有 `heartbeat_at` 字段，处理中每条更新一次；
- 批次状态查询端点顺带做一次**轻量兜底**：把 `status=running` 且 `heartbeat_at` 早于 `now - STALE_AFTER`（默认 10 分钟）的条目标记为 `failed`（错误信息："分析进程被中断，可重试"）；
- 该兜底是**读时修**，幂等，不依赖任何后台定时任务。

### 5.6 限流与配额

| 项 | 默认 | 说明 |
|---|---|---|
| 单批次条数上限 | 100 | 超出直接拒绝并提示；勾选与 TOP N 两条入口都受此限 |
| TOP N 的 N 上限 | 100 | 同上；N > 100 直接拒绝 |
| 分片大小 | 10 条/片 | |
| 单条引擎超时 | 30s（soar subprocess / EXPLAIN 连接） | |
| 分片超时 | 900s（django-q `timeout`） | 必须 > 单条超时 × 分片大小 |
| 同实例并发批次 | 1 | 避免多个批次同时打同一实例（默认档是 online，这一条是硬要求） |

> 并发上限的判据是**实例配置 + 显式提交**，不做拓扑推断。

---

## 6. 前端设计

### 6.1 慢日志统计 tab 增强

- 现有表格已有 `clickToSelect: true`（`sql/templates/slowquery.html`），**直接复用勾选能力**，不引入新组件；
- 顶部工具条（现有 `#sqladvisor-toolbar` 同位置）新增：
  - `☑ 已选 N 条` 计数
  - `一键分析`（主按钮）→ 弹档位选择（默认 `online`）
  - **`分析 TOP N`**（已拍板要做）→ 弹出 N 输入（默认 20）+ 排序键选择（默认「执行总次数」倒序），
    走 `/slowquery/analysis/start_topn/`
  - `导出整改单`（分析完成后可用）
- 行内新增一列「分析状态」：未分析 / 分析中 / P0 / P1 / P2 / 失败，点击跳报告弹窗。

### 6.2 慢日志明细 tab 增强

- 行操作列新增「分析」按钮 → 单条分析（同步返回，≤ 30s；超时给提示）；
- 「获取优化建议」（现有跳 `/slowquery_advisor/` 的按钮）**保留不动**，两条路并存：
  - 旧按钮 = 手工查看 soar 原始报告
  - 新按钮 = 进我们的分析结果体系（可沉淀、可导出）

### 6.3 第三个 tab「分析报告」

| 区域 | 内容 |
|---|---|
| 批次列表 | 批次号 / 实例 / 库 / 时间窗 / 档位 / 进度条 / 成功失败数 / 耗时 / 触发方式 |
| 批次详情 | 条目表：SQL 指纹 / 指标 / 等级 / 建议摘要 / 引擎 / 状态 / 耗时 / 操作（看报告 / 重试） |
| 报告弹窗 | Markdown 渲染（建议分条 + 改写 SQL 代码块 + 指标表） |
| 导出区 | 4 个按钮：xlsx / csv / markdown / html |

### 6.4 进度页

参照 `sql/extensions/ddl_gh_ost/templates/ddl_gh_ost/progress_rebuild_batch.html` 的批次进度页：
新标签页打开 → 轮询 `batch_status` → 显示批次汇总 + 条目列表 → 终态后停轮询。

**不依赖 `window.open` 的返回值**（gh-ost 那边踩过 Electron 内置浏览器返回 null 的坑）。

---

## 7. 导出设计

### 7.1 目标形态

> 用户原话："每个 SQL 后面都会有对应优化建议/报告，方便提供给开发整改"。

因此**导出物的主结构是"一行一条 SQL + 后面跟着它的建议"**，而不是"SQL 一张表、建议另一张表"。

### 7.2 四种格式

| 格式 | 用途 | 结构 |
|---|---|---|
| **xlsx**（主） | 给开发整改 | 3 个 sheet |
| csv | 轻量、贴邮件/工单 | 单表，同 xlsx 的「整改清单」列 |
| markdown | 贴 issue / 群里 | 一条 SQL 一节，含建议列表 + 改写 SQL 代码块 |
| html | 评审、归档 | 汇总报告（可打印、可分享） |

**xlsx 的 3 个 sheet**（用 openpyxl，项目已依赖 `openpyxl==3.1.5`；写法参照 `sql/extensions/ddl_sync/views/__init__.py`）：

| Sheet | 内容 |
|---|---|
| `整改清单` | 一行一条 SQL：序号 / 实例 / 库 / 等级 / SQL 指纹 / 执行次数 / 平均耗时 / P95 / 扫描行数 / 返回行数 / 扫描放大比 / **建议摘要** / **建议条数** / 状态 |
| `建议明细` | 一行一条建议：序号 / SQL 序号 / 规则 / 等级 / 标题 / 说明 / **改写建议 SQL** |
| `说明` | 批次信息 / 时间窗 / 引擎档位 / 统计口径 / 脱敏声明 |

文件命名：`slowquery_analysis_<instance>_<batch_id>_<yyyymmddHHMMSS>.xlsx`（ASCII，参照 ddl_sync 先例，避免中文文件名在 GBK 终端的编码问题）。

> **单元格长度上限**：Excel 单元格硬上限 32767 字符，慢 SQL 全文可能超。
> 「整改清单」sheet 的 SQL 列**截断到 2000 字符**并追加省略标记，完整 SQL 放「建议明细」sheet 或留在平台内查看；
> 建议摘要列的长度预算：**「说明」部分 500 字符 + 「可执行语句」部分单独算**
> （索引 DDL / 改写 SQL，单条 ≤600 字符、最多 2 条，完整内容在「建议明细」sheet 里）。
> 这条必须在实现时落地，否则 openpyxl 写超长字符串会直接抛异常。
> ★ 2026-12-25 调整：摘要**必须带可执行语句**（整改单是直接交给开发执行的），
> 且预算统一在**算值处**（`_summary_of`）做 —— 渲染器不再二次截断，
> 否则四种格式口径会分叉、且会把语句截掉。

### 7.3 脱敏（**默认不脱敏**，已拍板）

> **已拍板：导出物默认不脱敏**，保留脱敏能力作为可配置开关。

慢日志的 `sample` 字段含**真实字面量**（手机号、身份证、卡号、业务单号）。
导出物是要发给开发团队的，默认不脱敏意味着**真实业务数据会随文件流转** —— 这是本次拍板的已知代价，
用下面三条措施把风险收住：

| 项 | 处理 |
|---|---|
| `fingerprint` | pt-query-digest 已归一化（字面量 → `?`），**天然安全**，直接用 |
| `sample` / `sql_sample` | **默认原样导出**；把 `CUSTOM_SLOWQUERY_EXPORT_MASK_LITERAL` 设为 True 即启用脱敏 |
| 脱敏规则（开关打开时生效） | 连续数字 ≥ 7 位、11 位手机号、18 位身份证、邮箱、长十六进制串 → 替换为 `?` |
| 表名 / 列名 / 库名 | 保留（整改必须知道改哪张表） |
| 落库 | 分析结果入库时**一律存原文**（DBA 自己看要完整），脱敏只在**导出时**做 |
| **导出物声明** | 「说明」sheet 顶部固定一行醒目提示：<br>⚠ **本文件未脱敏，包含生产数据的字面量**。请按内部数据管理规范处理，勿外传。 |
| **文件名标记** | 未脱敏时文件名带 `_unmasked` 后缀，收到文件的人一眼可辨 |
| 导出留痕 | 每次导出写一条记录：**落点 = 批次表新增 `export_log` JSONField**（同一个批次可导出多次，逐次追加一条：时间 / 导出人 / 格式 / 是否脱敏 / 导出条数 / 文件名）。批次详情页按时间倒序列出，同步进 §12「导出物含未脱敏的生产字面量」这条风险的审计口径。**留痕本身也属于"不带业务数据"的结构化元数据**（不存 SQL 原文，只存文件名与计数） |

> **兜底**：若后续业务方要求收紧，把 `CUSTOM_SLOWQUERY_EXPORT_MASK_LITERAL` 改成 True 即可全量生效，
> 不需要改代码、不需要重新生成历史文件（历史文件是静态的，已流出的文件需另行处置）。

### 7.4 导出的权限分权

导出把 SQL 明文带出平台 → 单独授权 `sql.slowquery_export`，与 `sql.slowquery_analyze` 分开。
只读 DBA 可以看慢日志、可以看报告，但不一定要能导出。

> **实现回写（2026-12-24，Phase 4 交付）**
>
> 落地为 `sql/extensions/slowquery_analyzer/services/exporter.py`（**纯函数、不 import django**）
> + `GET /slowquery/analysis/export/<batch_id>/<fmt>/`（权限 `sql.slowquery_export`）。
>
> | 设计稿写的 | 实际落地 | 差异原因 |
> |---|---|---|
> | xlsx 3 个 sheet | `整改清单` / `建议明细` / `说明` | 一致 |
> | 「建议明细」列：序号/SQL序号/规则/等级/标题/说明/改写 SQL | 再加**来源**、**索引 DDL** 两列 | Phase 3 增量的索引顾问产出了 `ddl_sql`，**导不出去就是半截功能** |
> | 「整改清单」SQL 列截断 2000 | 一致（csv/md/html **不截断**，给完整 SQL） | 这三种格式没有单元格长度限制 |
> | 建议摘要截断 500 | 一致 | — |
> | 建议摘要带可执行语句（索引 DDL / 改写 SQL） | 一致 | 2026-12-25 增补：csv 只有「建议摘要」一列，语句不进来 csv 用户就拿不到可执行语句 |
> | 脱敏规则：≥7 位数字 / 手机号 / 身份证 / 邮箱 / 长 hex | 一致，但**顺序改为"长的优先"** | 否则 18 位身份证会被数字规则先吃掉半截 |
> | 表名 / 列名 / 库名保留 | 一致（脱敏**只作用于 `sql_sample`**） | 整改必须知道改哪张表 |
> | 导出留痕落批次表 `export_log` | 一致（JSONField，逐次追加，**不含 SQL 原文**） | — |
> | 文件名 `_unmasked` 后缀 | 一致（未脱敏才带） | — |
> | — | **导出端点额外做实例权限校验**（`user_instances`） | 导出把 SQL 明文带出平台，比"在平台里看一眼"敏感得多 |
>
> 详见 `docs/changelogs/2026-12-24_slowquery-phase4-export.md`。

---

## 8. 权限与配置

### 8.1 权限

| 权限码 | 说明 | 归属 |
|---|---|---|
| `sql.menu_slowquery` | 菜单 慢查日志（**已有**） | 复用 |
| `sql.slowquery_analyze` | 触发慢查分析 | 新增 |
| `sql.slowquery_export` | 导出慢查整改单 | 新增 |

菜单：**不新增菜单项**，在慢日志页内加第三个 tab（保持现有菜单结构不动）。

### 8.2 配置项

全部走 `archery/settings.py` + 环境变量（遵循"配置走环境变量"硬规则）：

| 变量 | 默认 | 说明 |
|---|---|---|
| `CUSTOM_SLOWQUERY_ANALYZER_ENABLED` | True | 功能总开关 |
| `CUSTOM_SLOWQUERY_DEFAULT_ENGINE_LEVEL` | **`online`** | 默认档位（已拍板）；改成 `static` 即整批退回离线模式 |
| `CUSTOM_SLOWQUERY_SHARD_SIZE` | 10 | 每片条数 |
| `CUSTOM_SLOWQUERY_MAX_BATCH_ITEMS` | 100 | 单批上限（勾选与 TOP N 都受此限） |
| `CUSTOM_SLOWQUERY_TOPN_DEFAULT` | 20 | TOP N 的默认 N |
| `CUSTOM_SLOWQUERY_SHARD_TIMEOUT` | 900 | django-q 分片超时（秒） |
| `CUSTOM_SLOWQUERY_ITEM_TIMEOUT` | 30 | 单条引擎超时（秒） |
| `CUSTOM_SLOWQUERY_STALE_AFTER` | 600 | 卡死判定（秒） |
| `CUSTOM_SLOWQUERY_ONLINE_ALLOWED` | **True** | 是否允许 L3 在线 EXPLAIN（默认档是 online，故默认开；关掉即强制退到 static） |
| `CUSTOM_SLOWQUERY_LLM_ENABLED` | False | L4 开关（**本期不实现**，§3.4） |
| `CUSTOM_SLOWQUERY_EXPORT_MASK_LITERAL` | **False** | 导出是否脱敏（已拍板：默认**不脱敏**；改 True 即全量启用脱敏） |

引擎路径沿用 `sys_config` 里已有的 `soar` / `sqladvisor` / `soar_test_dsn`（prod 已配），不新增配置项。

### 8.3 上游文件触碰点

AGENTS.md 规定「不改上游文件，除非必要；必须改时加 `## CUSTOM-MODIFIED: <reason> @ <date> @ <author>` 注释头」。
本功能**必然触碰 6 个上游文件**（Phase 1 端到端真跑后从 4 个增加到 6 个），逐个列明改什么、为什么必须改：

| 上游文件 | 改什么 | 为什么必须改 | 既有先例 |
|---|---|---|---|
| `archery/settings.py` | 加 `CUSTOM_SLOWQUERY_*` 配置项 + `INSTALLED_APPS += ("sql.extensions.slowquery_analyzer.apps...",)` | 新 app 必须注册才建表 | `CUSTOM_GH_OST_ENABLED`（第 459-460 行）、`CUSTOM_DDL_SYNC_ENABLED`（第 471-472 行） |
| `archery/urls.py` | 加 1 个 `if getattr(settings, "CUSTOM_SLOWQUERY_ANALYZER_ENABLED", False): urlpatterns += [path("slowquery/analysis/", include(...))]` | 新端点要有路由 | 钉钉 OA（第 37-40 行）、gh-ost（第 45-48 行）、ddl_sync（第 53-56 行） |
| `sql/models.py` | `Permission.Meta.permissions` 加 2 条：`("slowquery_analyze", "触发慢查日志分析")`、`("slowquery_export", "导出慢查分析结果")` | 权限码 `sql.slowquery_analyze` / `sql.slowquery_export` 只能从这个表生成；新 app 的自动权限是 `slowquery_analyzer.add_*` 这种 CRUD 语义，不可用 | 该表就是 Archery 的自定义业务权限表（`menu_slowquery` 在第 1176 行） |
| `sql/migrations/0008_v0_slowquery_analyzer_perm.py` | 新建：`AlterModelOptions` 同步 `permission` 的 options + `RunPython` 幂等建权限行 | **只改 `models.py` 不够** —— Django 的 `post_migrate → create_permissions` 读的是**迁移状态里的模型**，状态没同步就不会在 `auth_permission` 里生成新权限码（表现为按钮不显示 + 端点恒 403，且无任何报错） | `0004_v0_sql_export_fix_perm_ct.py` / `0007_v0_sql_export_view_all_perm.py` |
| `sql/templates/slowquery.html` | 加第三个 tab「分析报告」+ 工具条按钮 + 明细行内「分析」按钮 | 慢日志页是上游模板 | — |
| `sql/slowlog.py` | ① 明细行补 `SQLId`(checksum) ② 明细分支 `round(None)` 判空 | ① 明细 tab 的行**原本没有慢日志指纹**，而 collector 以 checksum 为聚合口径 —— 没有它行内分析无从下手（Phase 1 实测才发现）；② 明细分支对可空列 `Query_time_pct_95` 直接 `round()`，NULL 时整个 `/slowquery/review_history/` 500 | ① `slowquery_review`（统计 tab）本来就带 `SQLId=F("checksum")` ② 同文件 Redis 明细分支已是 `round(x, 2) if x else 0` 的判空写法 |

> **为什么不用新 app 的自动权限**：Django 为新 app 自动生成的是 `slowquery_analyzer.add_slowqueryanalysisbatch` 这类
> per-model CRUD 权限，语义是"能不能增删改这张表"，不是"能不能触发慢查分析"，
> 也没法和现有 `sql.menu_slowquery` 并列显示在权限管理页。走 `sql.models.Permission` 才有正确的语义与页面位置。
>
> **避开上游文件做不到**：第 4 项（模板）无论如何都要动 —— 慢日志页只有这一个入口，
> 另开一个菜单项反而更偏离需求（§8.1 已定"不新增菜单项"）。
>
> 四个文件的改动都要加 `## CUSTOM-MODIFIED:` 注释头，并在本文档与 changelog 中同步记录。

---

## 9. 安全红线

| # | 红线 | 落实手段 |
|---|---|---|
| 1 | **绝不执行写语句** | **sqlparse 语句分类器**（§3.6.2）前置：`ddl`/`other` 一律 `static_only` 不连库；写语句先经 `dml2select` **转成只读 SELECT** 再 EXPLAIN（§3.7.6）；多语句 `reject`；`INTO OUTFILE`/`FOR UPDATE`/`GET_LOCK`/`SLEEP`/存储过程调用一律 `reject`；**只走 `engine.query()` 且只送 `EXPLAIN` 前缀后的语句**；`engine.execute()` 绝不触碰；`autocommit=True` 下无事务兜底，所以防线必须在文本层 |
| 2 | **不写生产库** | 落到实例上的是**本地改写后的 `EXPLAIN` 语句**，不是业务 SQL（§3.6.5）。**不承诺只读账号** —— 本功能复用 Archery 既有的实例凭据通道（那个账号要执行工单，本就有 DML/DDL 权限，另建一套只读凭据与"不新建凭据存储"冲突）⇒ **防线在文本层，不在账号层**：只有经过分类器放行的语句才会被加上 `EXPLAIN` 前缀送出 |
| 3 | **有超时** | `MAX_EXECUTION_TIME` hint + `max_execution_time=30000`（**必须显式传，默认 0 = 不限时**）+ subprocess 30s + 分片 900s |
| 4 | **不无限打生产** | 单批 ≤100 条、TOP N ≤100、每实例并发 1、L3 失败即降级不重试 |
| 5 | **SQL 不出库** | L4 本期不做，物理上不存在出库路径 |
| 6 | **导出脱敏默认关（已拍板）** | 默认不脱敏，但导出物带醒目声明 + 文件名 `_unmasked` 标记 + 导出留痕；开关改 True 即全量生效 |
| 7 | **不留凭据** | 复用既有实例凭据通道；分析结果不含连接串 |
| 8 | **不入库真实业务数据** | 结果表只存 SQL 文本 + 指标 + 建议；指标来自慢日志聚合，非业务数据 |

---

## 10. 落地路径

> 每阶段开工前需产品负责人确认；134 dev = 唯一真跑场地；110 prod 只 dry-run 留证据。

### Phase 0 —— 环境补齐（134 dev）

| 项 | 现状 | 动作 |
|---|---|---|
| soar 二进制 | dev **未装**（prod 有 v0.11.0） | 装同版本到 dev，`sys_config.soar` 指向它 |
| sqladvisor | dev 未装 | 同上 |
| 慢日志两张表 | dev **不存在** | 建表（照 prod 的 DDL）+ 灌样例数据 |
| `soar_test_dsn` | dev 未配 | 指向 dev 自己的 archery 库 |
| openai | 未配 | 不配（L4 本期不做） |
| **soar 能否解析 MySQL 8.0 语法** | **未知**（prod 的 soar 是 2019-01-21 的 v0.11.0） | **必须先验**：用 3 条 8.0 语法 SQL（CTE / 窗口函数 / JSON 函数）跑 prod 同版本 soar，看是否解析失败。**全失败 ⇒ L2 出局，报告质量全靠 L1 指标规则**，需要重新评估指标规则的覆盖面 |

产出：dev 能跑通 L1 + L2。
验收：dev 上手工跑一条慢 SQL，L1 出指标建议、L2 出 soar 结构化建议（json）。

##### Phase 0 完成记录（2026-12-22，134 dev 实跑）

| 项 | 动作 | 结果 |
|---|---|---|
| soar 二进制 | 从 prod 拷同版本（`/opt/archery/bin/soar`），md5 `41c698831dfd6b842d34b2a3824cdfad` | ✅ dev 版本 `0.11.0-16-gc12ae96`，与 prod **逐字节一致** |
| sqladvisor | 从 prod 拷 + 补依赖 `libsqlparser-debug.so`（拷到 `/usr/local/sqlparser/lib/` + `ldconfig`） | ✅ 可执行（`errmsg.sys` 缺失的 ERROR 与 prod 一致，无害） |
| 两张慢日志表 | 用 prod 的 `SHOW CREATE TABLE` 导出 DDL，在 dev 的 `archery_prod` 库建表 | ✅ `mysql_slow_query_review` 9 列 / `_review_history` 102 列，结构与 prod 一致 |
| 样例数据 | 14 条，覆盖 M01~M11 每条规则 + soar 各类命中 + `ERR.000` + 健康基线 | ✅ 两表各 14 行；`hostname_max = 172.20.2.134:3306`（与设计稿 G4 的实例一致性校验口径对齐） |
| demo 表 | `sqdemo` 库：`t_order` / `t_user` / `t_big_table` | ✅ 给 Phase 2 的 EXPLAIN 用（可直接执行） |
| `sys_config` | `soar` / `sqladvisor` / `soar_test_dsn` | ✅ 全部指向 dev 本机 |
| **G2 前置验证** | 7 条 MySQL 8.0 语法跑 prod 同版本 soar | ⚠ **部分不通过** —— CTE 与窗口函数吐 `ERR.000`（§3.7.3），**L2 保留但能力边界收窄** |

**验收实测结果**

| 项 | 结果 |
|---|---|
| 慢日志页查询（复刻 `slowlog.py::slowquery_review` 的 annotate 逻辑） | ✅ 能出数据 |
| **M01~M11 每条规则是否都能命中** | ✅ **11/11 全部命中**（M01×2 M02×9 M03×1 M04×1 M05×1 M06×1 M07×1 M08×3 M09×1 M10×1 M11×1） |
| soar 静态对 14 条样例的输出分布 | `OK`（伪建议）**5** 条 / `ERR.000`（解析不了）**1** 条 / 真实规则命中 **14** 条，涉及 12 个规则码 |
| 健康基线样例 | ✅ 未命中任何指标规则、soar 返回 `OK` ⇒ 正好用来验证报告里「**未发现可自动判定的问题**」的正确表达 |

> **⚠️ 本节记录的是 Phase 0 当时的规则集（M01~M11）。**
> **Phase 0.5 已修订规则集**（删 5 条、改 2 条判据、新增分级阈值与文本结构层）——
> 以 §3.2.2 的规则表为准，本节保留为历史记录。

**⇒ Phase 0 顺带修掉的三个设计稿错误**（详见 §3.2.2 / §3.7.3 / §3.7.8）：

| # | 错误 | 修法 |
|---|---|---|
| **E4** | `M11_buffer_miss` 判据里的 `InnoDB_buffer_pool_pages` **在慢日志表里不存在**（102 列已逐列核对） | 分母改为从目标实例现场取（`@@innodb_buffer_pool_size / @@innodb_page_size`）⇒ **M11 变成 `online` 档专属规则**，`static` 档不判定 |
| **E5** | 解析器只过滤了 `Item=="OK"`，漏了 `ERR.000` | 过滤条件改为 `Item in ("OK", "ERR.000")`；报告新增「soar 静态层未能解析该 SQL」的表达 |
| **E6** | 误报治理只列了 `CLA.001` 一条 | 增至 5 条治理，并给出**已知误报规则清单**（`CLA.001` / `FUN.001` / `ALI.001`）供代码层写断言 |

### Phase 0.5 —— 指标阈值摸底 + 建议质量基线（只读，零风险）

> **排序依赖说明**：本阶段的统计口径依赖 `metrics_rules.py`，而该文件在 Phase 1 才正式建。
> ⇒ **用一次性脚本先摸底**（`scripts/_probe_*`，**刻意不入库**，内嵌真实值映射表），
> 产出阈值与基线数字后，Phase 1 再按结论实现正式规则文件 —— **不动产品代码就能先拿到阈值**。

- 拿 prod 的 6,671 条真实 `fingerprint` + 聚合指标，做一次**只读**统计（不连任何实例，只跑纯函数）：
  - **每条指标规则的命中率**（命中条数 / 占比 / 样例）→ 阈值定得太松还是太紧，一眼看出来；
  - 对**同一个 SQL** 跑一次 `soar -report-type=json`，看它报了几条规则、我们报了几条 →
    得到「soar 覆盖 vs 指标补充」的**并集覆盖率**，量化"指标规则到底补了 soar 多少"；
  - **同时统计 L2 的实际命中率**（§3.8.6 结论 ① 的样本量补齐）+ **伪建议 `Item=="OK"` 的出现频率**
    —— 后者决定解析器过滤逻辑的必要性有多大；
- 产出建议质量基线：典型慢 SQL 上"最终能给开发几条建议、分别来自哪几个源、分别是 measured 还是 inferred"。

验收：每条指标规则要么有命中样例，要么有明确的调参/删除结论；
**指标规则的命中率不能低于 1%**（否则是空转规则，要么改判据要么删）。

##### Phase 0.5 完成记录（2026-12-22，134 dev 实跑，prod 只读数据）

> **数据来源**：prod 只读导出 6,670 条真实指纹（`sample` 截断 32K + 聚合指标 + 文本结构特征）
> ⇒ scp 到 134 dev ⇒ dev 上跑纯函数统计 + soar 静态（16 并行）。
> **prod 只跑了 SELECT；prod 的 `/tmp` 临时文件用完即删。**

**一、指标规则命中（v3 聚合口径：按 `checksum` 汇总全部 host/db 行）**

| 规则码 | 分级命中 | 命中条数 | 命中率 |
|---|---|---|---|
| `M02_scan_amplify` | P0=883 / P1=1905 / P2=1348 | 4,136 | 62.01% |
| `M02b_zero_return` | P1=348 | 348 | 5.22% |
| `M06_lock_wait` | P0=78 / P1=274 | 352 | 5.28% |
| `M07_row_lock` | P1=143 / P2=16 | 159 | 2.38% |
| `M08_slow_avg` | P0=1637 / P1=1265 / P2=2400 | 5,302 | 79.49% |
| `M09_p95_slow` | P1=1501 / P2=866 | 2,367 | 35.49% |
| `M10_heavy_freq` | P1=144 / P2=216 | 360 | 5.40% |
| `M12_huge_in_list` | P1=146 / P2=106 | 252 | 3.78% |
| `M12b_long_stmt` | P1=139 / P2=553 | 692 | 10.37% |
| `M13_big_payload` | P2=114 | 114 | 1.71% |
| `M14_total_burn` | P0=137 / P1=790 | 927 | 13.90% |

**被删掉的规则**（判据列在慢日志表里恒为 NULL ⇒ 永久空转）：

| 被删规则码 | 原判据列 |
|---|---|
| `M01_full_scan` | `Full_scan_cnt` |
| `M03_cartesian` | `Full_join_cnt` |
| `M04_tmp_disk` | `Tmp_table_on_disk_cnt` |
| `M05_filesort_disk` | `Filesort_on_disk_cnt` |
| `M11_buffer_miss` | `InnoDB_pages_distinct_max` |

**二、soar 静态产出（全量 6531 条送分析，长度闸门拦下 139 条 = 2.08%）**

| 项 | 值 |
|---|---|
| 伪建议 `Item=="OK"` | 974 条（14.60%） |
| 第二类伪建议 `Item=="ERR.000"` | 457 条（6.85%） |
| **命中真规则的 SQL** | **5500 条（82.46%）** |
| 超时 / JSON 解析失败 | 22 / 16 |
| 单条耗时 P50 / P90 / max | 2.91 / 19.02 / 30.05 秒 |
| 墙钟耗时 | 2343.2 秒（16 并行） |

**三、metric × soar 交叉表（并集覆盖率）**

| 交叉项 | 条数 | 占比 |
|---|---|---|
| 两边都命中 | 5239 | 78.55% |
| **只有指标层命中（soar 看不到）** | **1133** | **16.99%** |
| 只有 soar 命中 | 261 | 3.91% |
| 两边都没命中 | 37 | 0.55% |
| **并集覆盖率** | — | **99.45%** |

> 指标层独占贡献的 1133 条里，P0 级 383 条、P1 级 496 条、P2 级 254 条 ——
> **这批是 soar 结构上根本看不到、只有慢日志数据才能回答的问题**（扫描放大、锁等待占比、累计占用、巨型 IN 列表）。

**四、建议质量基线**

| 项 | 值 |
|---|---|
| 平均每条 SQL 的建议条数 | 7.36 条（P0 0.41 + P1 1.00 + P2 0.84 + soar 5.11） |
| 一条建议都没有的 SQL | 37 条（0.55%） |
| 含 P0 建议的 SQL | 2203 条（33.03%） |

**五、Phase 0.5 修掉的设计稿错误（新增 E7~E12）**

| # | 错误 | 修法 | 落点 |
|---|---|---|---|
| **E7** | 6 条规则（M01/M03/M04/M05/M07/M11）的判据列在慢日志表里**恒为 NULL** ⇒ 永久零命中 | 删掉 5 条（M07 改用 `Lock_time_pct_95`），判断改由 M02 + `online` 档 EXPLAIN 承担 | §3.2.2 |
| **E8** | M06 判据 `Lock_time_sum > 0` 是**噪声规则**（命中 99.27%） | 改用 `Lock_time_sum / Query_time_sum`，阈值 0.5 / 0.1 | §3.2.2 |
| **E9** | 单阈值写法在批量场景是噪音（"平均耗时 > 1s" 命中 79.49%） | 改为**分级阈值**，P0 档命中率回落到 2.05%~24.54% | §3.2.2 |
| **E10** | L1 只有指标层，**处理不了巨型 IN 列表 / 超长语句**（soar 也处理不了） | 新增**文本结构特征层**（M12 / M12b / M13），纯文本、不连库 | §3.2.3 |
| **E11** | soar 调用**没有长度闸门**（超长 SQL 每条白等 30s 超时） | 加 **30,000 字符闸门**，超限走 M12b | §3.3 |
| **E12** | "soar 静态命中率接近 0"是**1 条样本**的印象 | 全量实测 **82.46%**（5,500 / 6,670）；但 `ALI.001` 单条就占 **62.95%** 的 SQL（纯风格噪音），平均每条 SQL 拿到 **5.11 条** soar 建议（指标层只有 2.25 条） | 治理清单 5 条 → **7 条**：新增「高频低价值规则降级」与「每条 SQL 建议数上限 5 条」 | §3.7.8 |

**六、Phase 0.5 顺带确认的四件事**

| # | 结论 | 依据 |
|---|---|---|
| ① | **聚合必须按 `checksum` 汇总** | 6,670 条指纹里 **439 条跨多个 hostname**、54 条跨多个库；按 `(checksum,host,db)` 分组有 **7,622 组** —— 用 checksum 做 dict key 会"后写覆盖先写"丢指标 |
| ② | **`fingerprint` 不能喂 soar** | 实测一律返回 `ERR.000`（`?` 占位符让 soar 自带解析器失败）⇒ soar 只能用原始 `sample` |
| ③ | **慢日志里的 SQL 天然就是慢的** | 平均耗时中位数 **2.40s**、P95 中位数 **4.08s** ⇒ "慢"本身不是信号，**量级才是** |
| ④ | **soar 静态"命中率高"不等于"有价值"** | 命中真规则 **82.46%**，但 `ALI.001`（建议用 `AS` 声明别名）单条命中 **62.95%** 的 SQL；剔除已知误报规则后平均建议从 **5.11 条**降到 **4.02 条** |

### Phase 1 —— L1 指标引擎 + L2 soar 静态 + 建议/报告机制 + 单条分析

- 建 app + 两张表 + 迁移；
- `metrics_rules.py`（M02~M14 纯函数 + 文本结构特征层 M12/M12b）+ `engine.py` + `collector.py`；
- **规则集按 Phase 0.5 实测结论落地**（§3.2.2）：只用慢日志表里**有值**的 31 个指标列，
  阈值**分级**（P0/P1/P2）而不是单阈值；
- **`soar_parser.py`**：读 `soar -report-type=json` 的 stdout → `json.loads` → 展平成 Suggestion（§3.7.3）；
- **`reporter.py`**：纯函数，输入 (元数据 + List[Suggestion] + 执行计划 + 指标) → `report_md`（§3.7.9）；
- 端点：`start_single` / `item/<id>`；
- 前端：明细 tab 行内「分析」按钮 + 报告弹窗。

验收（134 dev 端到端 + A/B 对照）：
- 造 10 条慢 SQL（覆盖全表扫描 / 深分页 / 临时表落盘 / 锁等待 / 笛卡尔积）→ 分析 →
  逐条核对：① 指标建议命中且数字正确 ② soar 建议被正确解析成结构化 ③ 报告里两者都出现且排序正确；
- 与"改前无此功能"做 A/B 对照；
- `reporter.py` 用固定 Suggestion 列表做**快照断言**（纯函数 ⇒ 可测）。

### Phase 2 —— L3 在线 EXPLAIN（默认档上线）

> 默认档是 `online`，这一期必须先把在线路径做稳，否则批量分析一开就在打生产。

- `EXPLAIN` 本地改写器（白名单式，基于 sqlparse 分类，§3.6.5）；
- **语句分类器**（`services/classifier.py`，sqlparse 判定，§3.6.2）；
- **写语句转只读**（soar `dml2select` + 降级，§3.7.6）；
- **执行计划诊断**（`soar -report-type=explain-digest`，§3.7.4）；
- **改写建议 SQL**（soar rewrite **逐条规则单独跑**，§3.7.5）；
- 只读连接通道（复用 `sql/engines` 的 `query()`，**不新建凭据存储**）；
- 三层超时（hint / `max_execution_time=30000` 显式传参 / 分片 900s）；
- **降级链**：L3 失败自动退到 L1+L2，报告里标注「在线分析失败，已降级」+ 失败原因；
- 在线分析留痕（实例 / 指纹 / 耗时 / 成败 / 原因）。

验收（134 dev 真跑，对 **dev 自己的实例** 跑同一条代码路径）：
- 一条正常 SELECT → 拿到 EXPLAIN 计划 + explain-digest 解读；
- **一条 UPDATE → dml2select 转成 SELECT → 拿到执行计划，且目标表零变更**；
- **§3.6.8 的 14 个写语句 / 危险语句样本全部跑过** → 分类正确 + 目标表三项指标全等 + 无写事件；
- 故意让 EXPLAIN 挂住 → 超时后降级，条目仍 success，报告有降级标注；
- **A/B 对照**：同一批 SQL，online 档 vs static 档，报告差异符合预期。

> **实现回写（2026-12-23，Phase 2 落地后）**
>
> | 设计稿原写法 | 实际落地 | 依据 |
> |---|---|---|
> | §3.7.4「输入是 EXPLAIN 的表格文本」 | **必须是 MySQL CLI 竖线表格**（`+---+`）—— Markdown 表格喂给 soar 是**空输出** | §6 of `docs/changelogs/2026-12-22_slowquery-phase2-l3-online-explain.md` |
> | §3.7.5 改写规则表含 `rmparenthesis` | **soar 0.11.0 没有这条规则**（`-list-rewrite-rules` 实测）⇒ 不实现 | 同上 |
> | §3.6.8 样本矩阵只列了 14 类 | **分类器原实现漏拦 `EXPLAIN ANALYZE`**（MySQL 8.0.18+ 会真执行）⇒ 已补 | §11.1 of 同上 |
> | 三层超时第③层「分片 900s」 | **未做**（随 Phase 3 的 django-q 一起交付） | §4 of 同上 |
>
> 另有**两个只在应用用户下才复现**的缺陷（soar 自身日志噪声混进 stdout、纯格式差异被当成真改写），
> 见 `docs/changelogs/2026-12-23_slowquery-soar-stdout-noise.md` 与
> `docs/changelogs/2026-12-23_slowquery-rewrite-false-positive.md`。

### Phase 3 —— 批量分析 + 进度页 + TOP N

- `shard.py` + django-q2 接入 + 批次状态端点 + 批次进度页；
- 前端：统计 tab 勾选 + 「一键分析」+「分析 TOP N」+ 第三个 tab「分析报告」。

验收（134 dev 真跑）：
- 一次触发 30 条 → 进度可见 → 终态正确；
- **故意让某条失败**（注入异常）→ 该条标 failed、其余成功、批次终态 partial → 重试该条成功；
- TOP N 入口触发 20 条 → 条目集合 = 按执行次数倒序的前 20 条（逐条核对）。

> **验收结果**：全部通过。单元测试 122 项全过（Phase 3 21 + Phase 2 44 + Phase 1 57）；
> 端到端真跑（真实 django-q 链路）30 条 → 3 片 → 终态 `success`；注入失败 → `partial` → 重试 → `success`；
> TOP N 20 → 集合与顺序均一致且可复现；浏览器 E2E **PASS 48 / FAIL 0**。
> 详见 `docs/changelogs/2026-12-23_slowquery-phase3-batch-topn-progress.md` §10。

> **本阶段真跑抓出并修掉的 3 个产品 bug**（都是"单测全绿、只有浏览器真跑才暴露"那一类）：
> ① jQuery 数组参数序列化成 `SQLIds[]` ⇒ 后端取不到 ⇒ 点「一键分析」被判"没勾选"；
> ② 后端信封 `{status,msg,data}` 与 bootstrap-table 要的顶层 `{total,rows}` 不匹配 ⇒ 批次列表永远空；
> ③ bootstrap-table `method:'post'` 把分页参数放 POST body，而后端只读 `request.GET` ⇒ 永远第 1 页。
> 详见同 changelog §10.4 与 §11.1 ~ §11.3。

### Phase 3 增量 —— 索引顾问（报告给出具体 `ADD INDEX` DDL）

- 新增 `services/index_advisor.py`：**只读**查元数据（`SHOW INDEX` / `SHOW COLUMNS`）+ 从 EXPLAIN 判据
  推断候选列 + 生成 `ALTER TABLE ... ADD INDEX` **文本**；
- 三段证据链（缺一不给 DDL）：`type=ALL` **且** `possible_keys` 为空 → 表上无覆盖该列的索引 → 列真实存在；
- **只给单列索引**（无统计信息判不了复合索引列序）；DDL **不执行**，报告带「未执行」警示；
- 详见 §3.7.5b 与 `docs/changelogs/2026-12-23_slowquery-index-advisor-ddl.md`。

验收（134 dev 真跑，**110 prod 零变更**）：
- A/B 对照 8/8：无索引表 → 给 DDL；表上已有该列索引 → 不建议；
  **OR 拖垮索引（`type=ALL` + `possible_keys` 非空）→ 不建议**（真问题是 OR，不是缺索引）；
  优化器已用上索引 → 不建议；
- **落地核对**：分析跑完后 `t_noindex_demo` 仍只有 `PRIMARY` ⇒ **平台没执行任何 DDL**；
- 单元测试 **152 项全过**（133 旧 + 19 新）；浏览器 E2E **PASS 17 / FAIL 0**
  （报告弹窗真的可见、DDL 真的渲染成代码块、含未执行警示）；
- 回归：改写守卫 E2E **PASS 19 / FAIL 0**、Phase 3 E2E **PASS 48 / FAIL 0**。

> **本轮踩的最大的坑**：sqlparse 0.5.5 **没有 `is_child` 属性**（只有 `is_group` / `is_child_of`），
> 用 `getattr(tok, "is_child", False)` 判断递归会**恒为假** ⇒ 从未进入 `WHERE` 组 ⇒ 候选列全丢，
> 而单测若不直接断言候选列就会"看起来是好的"。详见 changelog §10.1。


### Phase 4 —— 导出

- `exporter.py`（xlsx / csv / markdown / html）+ `sql.slowquery_export` 权限；
- 默认**不脱敏**（已拍板）：导出物带醒目声明 + 文件名 `_unmasked` 后缀 + 导出留痕；
- 脱敏能力保留在开关后面（`CUSTOM_SLOWQUERY_EXPORT_MASK_LITERAL=True` 即启用）。

验收（134 dev 真跑）：导出 xlsx → **用 openpyxl 读回来逐格核对**；
用 `CUSTOM_SLOWQUERY_EXPORT_MASK_LITERAL=True` 再导一次 → 字面量必须变成 `?`；导出 md/html 人工核对。

> **验收结果（2026-12-24）**：全部通过。
> - 单元测试 **181 项全过**（152 旧 + 29 新增导出器）；
> - dev 真跑 **58 / 58**（A/B 对照 + 落地核对）：
>   ★ **用 openpyxl 把 xlsx 读回来逐格核对**（3 sheet / 15 列 / 每格的值）；
>   ★ 脱敏开关 A/B（关 = 原文**逐字一致**；开 = 手机号/邮箱/订单号变 `?`，**表名列名保留**）；
>   ★ 权限（没 `sql.slowquery_export` ⇒ **403**）；
>   ★ 导出留痕逐次追加，且**留痕不含 SQL 原文**；
>   ★ 导出**不改**分析结果（原始样例/建议/报告一字未动）；
> - 浏览器 E2E **PASS 19 / FAIL 0**（**真的点按钮真的下载出 .xlsx 与 .md**，批次详情里出现留痕行）；
> - 回归：索引顾问 E2E 17/0、改写守卫 E2E 19/0、Phase 3 E2E 48/0。
> - **110 prod 零变更**。
>
> ⚠️ **上线前要人工做的一件事**：`sql.slowquery_export` 默认没给任何组 ⇒
> 真实用户点「导出」会 403，需在 admin 权限管理里授给需要的 DBA 组。
>
> 详见 `docs/changelogs/2026-12-24_slowquery-phase4-export.md` §9 / §10。

### L4 —— LLM（**本期不做**）

需先配 key + 明确授权出库口径；设计位置与开关已留（§3.4）。

---

## 11. 验证纪律

按项目既定纪律，任何一期的交付都要满足：

1. **端到端真跑**：134 dev 上跑完整链路，dry-run 不算；
2. **A/B 对照**：改前失败/无此能力 → 改后成功，证明因果；
3. **落地结果核对**：导出的 xlsx 用 openpyxl 读回逐格核对；脱敏开关开时字面量必须是 `?`，关时必须与原文逐字一致；
4. **写语句零副作用**：§3.6.8 的 14 个样本全部跑过，每个都要断言
   「分类正确」+「目标表 `COUNT(*)` / `CHECKSUM TABLE` / `table_rows` 三项全等」+
   「`performance_schema.events_statements_history` 无写事件」；
5. **建议质量可量化**：Phase 0.5 的基线数字（各源贡献多少条建议、指标规则命中率）要复现；
   `reporter.py` 用固定 Suggestion 列表做**快照断言**（纯函数 ⇒ 可测）；
6. **数据无损**：不改 `mysql_slow_query_review*` 两张采集表的任何数据；
7. **无残留**：测试产生的批次/条目清理干净（生产环境不删库表 → 测试数据集中在 dev 库、prod 只 dry-run）。

---

## 12. 风险与兜底

| 风险 | 影响 | 兜底 |
|---|---|---|
| django-q2 worker 被 guard kill | 条目卡在 running | `heartbeat_at` + 读时 stale 兜底（§5.5）+ 单条重试 |
| 队列被占满（workers=4，queue_limit=50） | 批次排队久 | 单批上限 100 + 分片 10；队列深度展示；必要时错峰 |
| soar 版本老（0.11.0, 2019） | 部分新语法不支持 | 单条失败降级为"仅 L1 建议"，不阻塞整批 |
| **在线 EXPLAIN 打生产**（默认档就是它） | 拖慢生产 / 元数据锁 | 本地 EXPLAIN 改写 + 禁 `EXPLAIN ANALYZE` + `MAX_EXECUTION_TIME` + 单条 30s + 每实例并发 1 + 失败即降级（§3.3） |
| **soar online-dsn 导表**（若误用） | 生产数据被 COPY 到 test-dsn 并在那边执行 SQL | **soar 一律不带 `online-dsn`/`test-dsn`**（§3.8.3）；执行计划我们自己拿 + explain-digest 只吃文本；单测断言这两个参数恒为空 |
| **导出物含未脱敏的生产字面量**（默认不脱敏，已拍板） | PII 外流 | 导出物带醒目声明 + 文件名 `_unmasked` + 导出留痕；脱敏开关改 True 即全量生效；导出权限独立授权 |
| 慢日志表持续增长 | 分析结果存储膨胀 | 结果表保留期配置（默认 90 天），走定时清理（`django_q` schedule） |
| LLM 出库 | 数据外泄 | **本期不做**，物理上无出库路径 |

> **顺带发现（不在本期范围）**：django-q2 的 `Q_CLUSTER.save_limit=0` → 成功任务会落 `django_q_success` 表但**永不清理**（`django_q/monitor.py` 只在 `SAVE_LIMIT > 0` 时裁剪）。长期运行会累积，与本需求无直接关系，登记备查。

---

## 13. 已拍板的决策（2026-12-22）

| # | 问题 | **结论** | 对设计的影响 |
|---|---|---|---|
| Q1 | 默认引擎档位 | **`online`**（L1+L2+L3，默认连库 EXPLAIN） | §3.5 默认档改写；§3.3 硬约束升级为强制项；Phase 独立成"在线 EXPLAIN"一期；`CUSTOM_SLOWQUERY_ONLINE_ALLOWED` 默认 True |
| Q2 | LLM（L4）本期做不做 | **本期不做** | §3.4 降级为"留位置与开关"；`full` 档本期不提供 |
| Q3 | 导出格式优先级 | xlsx 为主 + markdown 整改单，csv / html 一并提供 | §7.2 四种格式全做（实现成本低） |
| Q4 | 导出是否默认脱敏 | **默认不脱敏** | §7.3 改为"默认不脱敏 + 醒目声明 + 文件名 `_unmasked` + 导出留痕"，脱敏能力保留在开关后 |
| Q5 | 要不要人工审核流 | 不做审核流，保留 `reviewed_by/comments` 字段供后续 | 结果表不加审核状态列；分析结果直接可导出 |
| Q6 | 批量分析范围 | **勾选 + TOP N 都要** | 新增端点 `/slowquery/analysis/start_topn/`（§5.1）+ 前端「分析 TOP N」按钮（§6.1）+ N 上限校验（§5.6） |

---

## 14. 附：本文引用的事实来源

| 事实 | 出处 |
|---|---|
| 慢日志两个 tab 的视图与字段口径 | `sql/slowlog.py::slowquery_review` / `slowquery_review_history` |
| 采集表结构与字段 | `sql/models.py::SlowQuery` / `SlowQueryHistory`（`managed=False`，表 `mysql_slow_query_review*`） |
| prod 数据量：review 6,671 行 / history 109,857 行 / 9 种 hostname / 15 个 MySQL 实例 | 110 prod 只读探针 |
| prod 已装 soar 0.11.0 + sqladvisor、`soar_test_dsn` 已配、openai **未配** | 110 prod 只读探针 |
| 134 dev：soar/sqladvisor 未装、慢日志表不存在、openai 未配 | 134 dev 只读探针 |
| django-q2 1.9.0：`timeout` 软超时 + guard 杀 worker、redis broker 不重投失败任务、`save_limit=0` 不裁剪 | dev venv `django_q/cluster.py`、`brokers/redis_broker.py`、`monitor.py` 源码 |
| `async_task` 支持 `timeout` / `ack_failure`；`retry` 不在 opt_keys（传了会进函数 kwargs） | `django_q/tasks.py::async_task` 源码 |
| 批次进度页模式 | `sql/extensions/ddl_gh_ost/templates/ddl_gh_ost/progress_rebuild_batch.html` + `views.rebuild_batch_status` |
| openpyxl 导出写法与 ASCII 文件名约定 | `sql/extensions/ddl_sync/views/__init__.py::pair_history_export` |
| 现有慢日志→建议的手工搬运链路 | `sql/templates/slowquery.html`（sessionStorage + `location.href='/slowquery_advisor/'`） |
| **soar `-report-type=json` 的真实结构**（`{md5: {RULE: {Item, Severity, Summary, Content, Case, Position}}}`） | 110 prod 实跑（`scripts/_probe_110_soar_json.py`） |
| **soar `-report-type=explain-digest` 的真实输出**（含 `☠️` 标记与 `scalability` 列） | 同上 |
| **soar rewrite 实测**：纯文本规则（or2in/having/orderbynull/distinctstar/rmparenthesis/unionall）不需连库；`star2columns` 需 online-dsn；**多规则同跑会返回 `<nil>`，必须逐条跑** | 同上 |
| **soar `dml2select` 实测**：`UPDATE/DELETE` → 等价只读 SELECT | 同上 |
| **soar 启发式规则共 125 条 / 18 个域**（COL 19、CLA 16、ARG 12、KEY 10、FUN 9、RES 9、JOI 8、TBL 8、SUB 6…） | 同上（`scripts/_probe_110_soar_rules.py`，`-list-heuristic-rules`） |
| **soar 0.11.0 误报实测**：`WHERE ... NOT IN (子查询) AND 条件` 被误报 `CLA.001`「最外层 SELECT 未指定 WHERE 条件」 | 同上 |
| `engine.query()` 的 `autocommit(True)` / `max_execution_time` 默认 0 / `engine.execute()` 逐条执行路径 | `sql/engines/mysql.py:809 / 805 / 1012-1018` |
| `SqlTuning.exec_sql()` 第 163 行**真执行**原 SQL，守卫仅正则前缀 | `sql/sql_tuning.py:163` + `sql/sql_optimize.py:185-186` |
| sqlparse 0.5.5 的分类能力实测（CTE 准 / UNKNOWN 清单 / 特注释首 token 为 None / 危险子句全是 SELECT） | 本地 `scripts/_probe_sqlparse_classify.py` |
