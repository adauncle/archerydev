# RaccoonX API 契约实测（Phase 0 产出）

- **实测日期**：2026-10-29
- **实测机器**：134 dev（`root@172.20.2.134`）· RaccoonX **v26.10.27.1**（tarball 部署）· MySQL **8.0.22**
- **结论**：**项目成立，但 RaccoonX 在 MySQL 8.0 上给不出"加索引"结论** —— 判定落在 **结局 C**，
  按 runbook §1 处置 = **停下来重新评估**（三条路见 §6）。
  **Phase 0 的价值在于：把"能不能做"从推测变成了有据可依的判断，避免 8/19 重演。**

---

## 0. TL;DR

| 项 | 实测结论 |
|---|---|
| **生死线判定** | **结局 C** —— 库级给不出"缺索引 / 加索引"结论（两条采集路径均断），但给得出冗余索引、基线、锁等待等巡检事实 |
| **断点位置** | **采集层，不是分析层** —— 分析规则本身正确（已用构造 context 验证可产出"建议添加合适索引"） |
| **API 契约可用性** | ⚠️ **4 个端点里 2 个字段不可信**：`findings` 恒空、`total_score` 恒 100（实际 5 个 issue 含 1 个 HIGH）|
| **资源实测** | 常驻 **120 MB** · 巡检峰值 **253 MB** · 磁盘 **947 MB** → **110 prod 同机可行（3.5 倍余量）** |
| **对 Archery 的影响** | Archery 侧**不能依赖 API 的 `findings`/`total_score`**，必须改从 `pro_history.inspection_history.auto_analyze` 取 issue 清单 |

---

## 1. 四个端点的真实契约

### 1.1 `GET /api/v1/health`

```json
{"active_tasks":5,"ok":true,"status":"healthy","timestamp":"2026-10-29T11:18:11.111904","version":"v26.10.27.1"}
```

| 字段 | 类型 | 实测说明 |
|---|---|---|
| `ok` | bool | 恒 `true` |
| `status` | str | `healthy` |
| `version` | str | `v26.10.27.1`（与上游 tag 一致）|
| `active_tasks` | int | 在跑的巡检任务数 |
| `timestamp` | str | ISO8601 本地时间 |

### 1.2 `POST /api/v1/inspect` —— 触发巡检

**请求头**：`X-API-Key: <key>`（也接受 `Authorization: Bearer <key>`）

**请求体**（实测接受的字段，逐个核对过源码）：

| 字段 | 必填 | 默认 | 实测说明 |
|---|---|---|---|
| `db_type` | ✅ | — | `mysql`/`mariadb`/`pg`/`oracle`/`dm`/`sqlserver`/`tidb`…；`postgresql` 会自动标准化为 `pg` |
| `host` | ✅ | — | |
| `port` | | 按类型默认（mysql=3306）| |
| `user` | | 按类型默认（mysql=root）| |
| `password` | | `''` | **直连凭据**，不是 `datasource_id` ✅ 与设计 v2 一致 |
| `database` | | 见下 | **只有 pg/tidb/oracle/oceanbase/ivorysql 等会传**；**MySQL 不传 → 巡检是实例级的** |
| `service_name` / `sid` / `sysdba` | | | Oracle 专用 |
| `inspector` | | `api-v1` | 巡检人标识，会写进报告文件名与封面 |
| `mode` | | `sync` | `sync`=同步等结果；`async`=立刻返回 `task_id` |
| `timeout` | | `300` | 同步模式超时秒数 |
| `ssh` | | | 跳板机 `{host,port,user,password,key_file}` |
| ~~`db_name`~~ | ❌ | — | **不存在**（设计 v2 的假设错误）|
| ~~`sql`~~ | ❌ | — | **不存在** → 巡检 API **不接受单条 SQL** |

**实测三种"指定库"变体全部无效**（`database` / `db_name` / `database+schema`），结果完全一致：
`categories=0, findings=0, total_score=100` —— 因为 MySQL 本来就是实例级巡检。

**响应（async）**：
```json
{"message":"巡检已触发","ok":true,"status":"running","task_id":"2393e680"}
```

### 1.3 `GET /api/v1/inspect/{task_id}` —— 任务结果

```json
{"created_at":"2026-10-29T11:17:07.246731","db_type":"mysql","host":"172.20.2.134","ok":true,
 "result":{"categories":[],"db_type":"mysql","duration_seconds":3.0,"findings":[],
           "host":"172.20.2.134:3306","inspected_at":"2026-10-29T11:17:10.233166",
           "report_path":"MySQL巡检报告_API-phase0-final_20261029_111707.docx",
           "risk_breakdown":{"critical":0,"high":0,"low":0,"medium":0},
           "risk_level":"pass","total_score":100},
 "status":"completed","task_id":"2393e680"}
```

> ⚠️ **`findings` / `categories` / `total_score` / `risk_level` 四个字段对 MySQL 全部不可信**，见 §2。

### 1.4 `GET /api/v1/inspects?limit=N` —— 任务列表

```json
{"count":3,"ok":true,"tasks":[
 {"created_at":"2026-10-29T11:17:07.246731","db_type":"mysql","host":"172.20.2.134",
  "risk_level":"pass","status":"completed","task_id":"2393e680","total_score":100},
 ...]}
```

任务列表也带 `total_score` / `risk_level` —— 同样不可信。

### 1.5 附：API Key 机制（设计 v2 未覆盖）

| 项 | 实测 |
|---|---|
| 存储 | `data/pro_data/api_keys.db`（SQLite），表 `api_keys` |
| 哈希算法 | `sha256(key)` hex |
| Key 格式 | `dk-` + `secrets.token_hex(24)` |
| 字段 | `id` / `name` / `key_hash` / `key_prefix` / `created_at` / `last_used_at` / `is_active` / `user_id` |
| 创建入口 | `POST /api/v1/admin/keys`（需 admin 登录态）；`user_id` 未绑定时 MCP 侧会拒绝 |
| ⚠️ 权限坑 | `api_keys.db` 若属主不是服务运行用户 → `_get_key_db()` 里的 `ALTER TABLE`+`commit` 写失败 → **API 全挂 500** |

---

## 2. 三个待确认结论（runbook §8）

| # | 问题 | 实测结论 | 对 Phase 1 的影响 |
|---|---|---|---|
| 1 | **健康分存在吗？** | ✅ **存在** —— `total_score` + `risk_breakdown`（low/medium/high/critical 四档） | **推翻**设计 v2"无则 Archery 侧自算"的假设。但 ⚠️ **MySQL 上恒为 100/pass，与实际 issue 数不符** → 不可直接用 |
| 2 | **巡检怎么指定库？** | ⚠️ **MySQL 不支持指定库** —— 巡检是**实例级**（`database` 字段只对 pg/tidb/oracle/oceanbase 生效） | 详情页"库选择"下拉框在 MySQL 场景**做不了**，只能按实例展示 |
| 3 | **API Key 怎么拿/怎么配？** | ✅ Web UI 有 API Key 管理页（菜单 `apikey`），底层是 SQLite + sha256 | Archery 侧用 `SysConfig()` 存 Key，值为 `dk-` 开头的明文（上游只存哈希，不可反查）|

### 2.1 ⚠️ 额外发现的契约缺口（设计 v2 完全没料到的）

**`findings` 恒空的根因是上游的 key 名错配**：

```
collect_issues()  →  问题清单放在 context['auto_analyze']
_parse_inspect_result()  →  只找 risk_data['findings'] 或 risk_data['issues']
                            ↑ 两个 key 都不存在 → 恒空
```

**真实 issue 清单在两个地方（实测可取）**：

| 载体 | 位置 | 内容 |
|---|---|---|
| **SQLite 巡检历史** | `data/pro_data/pro_history.db` → 表 `inspection_history` → 列 `auto_analyze`（JSON 数组）| ✅ **推荐**，结构化，含 `fix_sql` |
| **Word 报告** | `data/reports/MySQL巡检报告_*.docx` → "第 25 章 风险与建议 → 智能分析问题明细"表 | 可读但要解析 docx |

**`auto_analyze` 数组元素的真实结构**（设计 v2 的 finding 字段名**全部错误**）：

```json
{
  "col1": "基线: innodb_flush_log_at_trx_commit",
  "col2": "HIGH",
  "col3": "当前值=0, 期望值=1",
  "col4": "事务提交时刷盘策略应 >= 1",
  "col5": "HIGH",
  "fix_sql": "-- 请调整参数 innodb_flush_log_at_trx_commit\nALTER SYSTEM SET innodb_flush_log_at_trx_commit = 1 SCOPE=BOTH;"
}
```

| 设计 v2 假设 | **实测真值** |
|---|---|
| `title` / `description` / `severity` / `category` / `repair_sql` | **`col1` / `col3` / `col2` / `col4` / `fix_sql`**（`col4` 是处理优先级，`col5` 是负责人）|
| severity 三档 | **两套并存**：`col2` 用中文档位（`高风险`/`中风险`/`低风险`/`建议`），基线类用英文（`HIGH`/`LOW`/`MEDIUM`）|

---

## 3. 生死线验证结果（决定项目做不做）

### 3.1 测试场景（复刻 8/19 痛点）

| 项 | 实测 |
|---|---|
| 探测库 | `raccoonx_probe`（新建，独立，不碰 `archery_prod`）|
| 测试表 | `big_scan`：**50 万行**，`create_time` **故意不建索引** |
| 索引情况 | `SHOW INDEX` → **只有 PRIMARY**（1 个）|
| 全表扫描确认 | `EXPLAIN` → `type=ALL, key=NULL, rows=500000, Using where` ✅ **全表扫描成立** |
| performance_schema 记录 | `SELECT COUNT(*) FROM big_scan WHERE create_time >= ?` → `execs=5, rows_examined=2,500,000, rows_sent=5` |
| 原始形态记录 | `SELECT id,biz_type,payload FROM big_scan WHERE create_time >= ?` → `execs=3, rows_examined=1,500,000, rows_sent=1,241,190` |

### 3.2 第 1 问：库级能不能发现"缺索引"？—— ❌ **不能**

**三条可能路径，全部实测断掉**：

**路径 A —— `analyze_mysql_indexes` 的 `missing_indexes`（字段级缺索引）**

```python
# modules/inspection/index_health.py:122 缺失索引分析
cursor.execute("""
    SELECT OBJECT_SCHEMA, OBJECT_NAME, COUNT_READ, COUNT_FETCH
    FROM performance_schema.table_statistics      # ← MySQL 8.0 已移除此表
    WHERE OBJECT_SCHEMA NOT IN ('mysql','information_schema','performance_schema','sys')
    ORDER BY COUNT_READ DESC LIMIT 20
""")
```
实测：
```
ERROR 1146 (42S02): Table 'performance_schema.table_statistics' doesn't exist
```
→ 异常被 `except Exception: high_access_tables = []` 吞掉 → 缺索引循环**永不执行**
→ **MySQL 8.0 上 `missing_indexes` 恒为空**（MySQL 5.7 才有该表，8.0 对应 `table_io_waits_summary_by_table`）

**路径 B —— MySQL 巡检路径压根不调 index_health**

```
modules/inspection/engine.py:1084  self.context['index_health_result'] = None
modules/inspection/engine.py:1087  from modules.inspection.index_health import analyze_dm_indexes   ← 只有 dm8
```
→ `engine.py` 里 `index_health_result` **只对 DM8 赋值**，MySQL 分支不调
→ 即使修了路径 A 的表名，MySQL 巡检也拿不到它

**路径 C —— `smart_analyze_mysql` 的"全表扫描 SQL"规则（这才是真正对口的规则）**

```python
# modules/inspection/analyzer.py:17 慢查询深度分析
sq_result = context.get('slow_query_result', {})
full_scan = sq_result.get('full_table_scan_sql', [])
if full_scan:
    issues.append({'col1': f'发现 {scan_count} 条全表扫描 SQL', 'col2': '高风险',
                   'col3': f'最严重 SQL 扫描了 {rows_scanned} 行但只返回 {rows_sent} 行，过滤率 {...}%，建议添加合适索引', ...})
```
采集 SQL（`modules/inspection/slow_query.py`，`mysql_top_full_table_scan`）：
```sql
SELECT ..., (SUM_ROWS_EXAMINED - SUM_ROWS_SENT) AS rows_filtered, ...
FROM performance_schema.events_statements_summary_by_digest
WHERE DIGEST_TEXT IS NOT NULL
  AND SUM_ROWS_EXAMINED > 0
  AND (SUM_ROWS_EXAMINED - SUM_ROWS_SENT) > SUM_ROWS_SENT * 5
```
实测：
```
ERROR 1690 (22003): BIGINT UNSIGNED value is out of range in
('SUM_ROWS_EXAMINED' - 'SUM_ROWS_SENT')
```
→ 两个列都是 `BIGINT UNSIGNED`，**只要结果集里有任意一行 examined < sent，无符号减法就溢出报错**
→ **整条查询失败 → `full_table_scan_sql` 恒为空 → 规则永不触发**

**端到端复验（真实巡检，不是构造）**：
```
issue 条数 = 5
1. [LOW]       基线: expire_logs_days
2. [HIGH]      基线: innodb_flush_log_at_trx_commit
3. [HIGH]      基线: validate_password.policy
4. [中风险]    发现 10 条高锁等待 SQL
5. [高风险]    innodb_flush_log_at_trx_commit=0
★ 索引相关结论存在 = False
```

### 3.3 但"索引设计不合理"是能发现的 ✅

直接调 `analyze_mysql_indexes(conn)` 的实测结果：

```json
{"missing_count": 0, "redundant_count": 20, "unused_count": 0,
 "total_indexes": 271, "db_size_gb": 0.44}
```

冗余索引检出的 20 条**精准命中真实冗余**（含生产库）：
```
archery_dev.accesscard_black_detail
  idx_account_id_black_type / idx_card_id_balck_type → 列 black_type 被同时覆盖
archery_prod.ext_ddl_ghost_task
  ext_ddl_gho_status_598b5a_idx / ext_ddl_ghost_task_status_3252470b → 列 status 被同时覆盖
```

### 3.4 第 2 问：能不能对具体 SQL 给"加索引"建议？—— ❌ **不能**

| 判据 | 实测 |
|---|---|
| API 有无 `sql` 参数 | ❌ 没有（§1.2）|
| `fix_sql` 给的是什么 | `-- 查看全表扫描 SQL：SELECT DIGEST_TEXT ... -- 建议：分析 SQL 添加合适索引` ← **是让你自己去查的查询，不是 CREATE INDEX DDL** |
| `index_advisor.py` 能不能用 | 在 `modules/intelligence/specialists/` 下 —— 属 AI 专家模块，而**决策 ③ 已定 AI 不做** |

### 3.5 判定：结局 C

| runbook §1 结局 | 判据 | 实测 |
|---|---|---|
| A | 库级能发现缺索引 | ❌ **不能**（三条路径全断）|
| B | 还能对具体 SQL 给加索引建议 | ❌ 不能 |
| **C** | **库级不能，只给通用规则** | ✅ **命中**（基线 / 锁等待 / 刷盘策略 / 字符集 / 冗余索引 —— 比"通用规则"丰富，但**恰恰给不出 8/19 要的加索引建议**）|
| D | 工具没用 | ❌ 不是（巡检维度确实丰富）|

> **runbook §1 的纪律：「结局 C 和 D 必须认账停手，不能降级标准硬着头皮上。」**
> 本次判定 = **C**。**Phase 1 不许按原设计开工**，必须先走 §6 的重新评估。

### 3.6 但分析层是对的 —— 断的是采集层（这决定了 §6 的路 3 成本）

用**构造的正确 context** 直接调 `smart_analyze_mysql`：

```json
{
  "col1": "发现 1 条全表扫描 SQL",
  "col2": "高风险",
  "col3": "最严重 SQL 扫描了 1500000 行但只返回 1241190 行，过滤率 17.3%，建议添加合适索引",
  "col4": "高",
  "col5": "DBA",
  "fix_sql": "-- 查看全表扫描 SQL：\nSELECT DIGEST_TEXT, COUNT_STAR, SUM_ROWS_EXAMINED, SUM_ROWS_SENT\nFROM performance_schema.events_statements_summary_by_digest\nWHERE DIGEST_TEXT IS NOT NULL\nORDER BY SUM_ROWS_EXAMINED DESC LIMIT 10;\n-- 建议：分析 SQL 添加合适索引，或使用 STRAIGHT_JOIN / FORCE INDEX 强制使用索引"
}
```

**规则本身完全正确**。要修的是**两处采集 SQL**（各改一行，加 `CAST(... AS SIGNED)` 或 `IF(a>b,a-b,0)`）。

> 顺带发现一个上游文案 bug：文案写"过滤率 17.3%"，实际算的是**返回率**
> （`(1 - rows_sent/rows_scanned) * 100` = 17.3%）。采集 SQL 里本来已经算了 `filter_ratio_pct` 列，analyzer 却没用它、自己重算还搞反了。

---

## 4. 资源实测（替换估算）

| 项 | 原估算 | **实测** | 结论 |
|---|---|---|---|
| 常驻内存 | 400~700 MB | **120.1 MB** | 远低于估算 |
| 巡检峰值内存 | 1.0~1.5 GB | **253.0 MB** | 远低于估算（且**巡检后不回落**）|
| 磁盘（`/opt/raccoonx` 合计）| ~1.1~1.7 GB | **947 MB** | 其中 venv 342 MB + Python 运行时 ~130 MB + 源码 173 MB + drivers |
| `data/` 初始 | < 50 MB | **~1.3 MB** | 6 个 SQLite 库 + 报告目录 |
| CPU | 峰值约 1 核 | 巡检 3~11 秒完成，load 不明显 | 不是瓶颈 |
| 巡检耗时 | — | **3~11 秒**（50 万行表 + 全实例）| 轮询间隔可设 30~60 秒 |

### 4.1 对 110 prod 同机判定的回填

决策 changelog §2.1 的判定表，实测值回填：

| 判定表 | 实测落点 | 结论 |
|---|---|---|
| 空载 < 400 MB / 峰值 < 896 MB | 空载 **120 MB** / 峰值 **253 MB** | ✅ **同机可行，3.5 倍余量** |

> 110 prod available = 896 MB，RaccoonX 巡检峰值 253 MB → **余量约 643 MB**。
> 决策 ②「不做内存腾挪」**不影响同机结论** —— 原估算把需求夸大了 4~6 倍。
> ⚠️ 前提：110 prod 装的必须是**同一套依赖**（本次已锁 22 个包的精确版本，见 §6 的可复现清单）。

### 4.2 6 个 SQLite 库（实测落地，与设计 v2 的清单一致）

```
data/inspection.db               1.2 MB   巡检模板/章节/查询/基线/阈值（24 模板 / 379 章节 / 830 查询 / 267 基线）
data/doc_kb.db                   16 KB    数据库文档知识库
data/drivers.db                  4 KB     JDBC 驱动注册表
data/intelligence_workflow_tasks.db  4 KB
data/pro_metrics.db              4 KB
data/pro_data/um_rbac.db         44 KB    RBAC（12 表）
data/pro_data/pro_history.db     7.2 MB   巡检历史（含 auto_analyze JSON）
data/pro_data/api_keys.db        4 KB     API Key
data/.db_key                     —        数据源密码加密密钥
```

---

## 5. 对设计 v2 的修正（逐条）

| # | 设计 v2 写的 | **实测真值** | 影响 |
|---|---|---|---|
| 1 | finding 字段 `title`/`description`/`severity`/`category`/`repair_sql` | **`col1`/`col3`/`col2`/`col4`/`fix_sql`** | ⚠️ 详情页字段映射必须整体重写 |
| 2 | 健康分"无则 Archery 侧自算" | **上游有** `total_score` + `risk_breakdown` | 但 MySQL 上**恒 100 不可信** → 仍需自算，或改读 `auto_analyze` 自行算 |
| 3 | severity 三档 | **两套并存**（中文档位 / 英文 HIGH-LOW） | 归一化规则要写进 Phase 1 |
| 4 | 巡检 payload 带 `db_name` | **不存在**；MySQL 是**实例级**巡检 | 「库选择」下拉框做不了 |
| 5 | API 响应含完整 findings | **`findings` 恒空**（上游 key 错配）| 数据源改为 `pro_history.auto_analyze` 或解析 docx |
| 6 | `total_score` 可用 | **恒 100 / pass**（实际 5 个 issue 含 1 HIGH）| 不可直接展示 |

---

## 6. 重新评估：三条路（**结局 C 的处置 = 停下来重新评估**）

| 路 | 做法 | 成本 | 价值 | 风险 |
|---|---|---|---|---|
| **路 1 · 停手** | 不做 RaccoonX 接入 | 0 | 0 | 8/19 的痛点（加索引建议）**仍然没有解** |
| **路 2 · Archery 侧自算建议** | RaccoonX 只当**巡检事实来源**（基线/锁等待/冗余索引）；"加索引"由 Archery 从 `performance_schema.events_statements_summary_by_digest` 自己算：取高扫描 SQL → 解析 WHERE 列 → 查 `information_schema.STATISTICS` 有无索引 → 生成 `CREATE INDEX` DDL | 中（Archery 侧写解析器）| ✅ **直击 8/19 痛点**，且 DDL 可走 Archery 现有 DDL 工单 + goinception 审核 | RaccoonX 的独特价值大幅缩水（它给不了建议，只能给事实）；但**它那两处采集 SQL 的逻辑可以直接照抄** |
| **路 3 · 修上游** | 给 fiyo 提 PR 修两处采集 SQL（`slow_query.py` 的无符号减法 + `index_health.py` 的 8.0 表名）+ 让 MySQL 路径调 index_health | 小（改动面 = 2~3 行）| ✅ RaccoonX 恢复"能建议"的能力 | ❌ **违反 AGENTS.md「不改上游文件」**；上游 2026-10-28 当天仍在推 tag → **每次升级都要重打补丁**（长期维护债）|

### 6.1 路 2 的可行性已被本次实测证明

RaccoonX 自己写的那两段逻辑（`slow_query.py` 的采集 SQL + `analyzer.py` 的规则）**实测是有效的**
（§3.6 已用构造 context 验证产出正确结论）。所以路 2 **不是从零开始**，而是：

1. 照抄 `mysql_top_full_table_scan` 的 SQL，**修掉无符号减法**（`CAST(SUM_ROWS_EXAMINED AS SIGNED) - CAST(SUM_ROWS_SENT AS SIGNED)`）
2. 在 Archery 侧补一步：解析 SQL 的 WHERE 列 → 对比 `information_schema.STATISTICS` → 判定缺索引 → 生成 `CREATE INDEX` DDL
3. RaccoonX 保留价值：基线检查、锁等待、长事务、冗余索引、配置基线、Word 报告

> **关键提醒**：路 2 里"补的那一步"（解析 WHERE 列 + 生成 DDL）**正是 runbook §1 判定结局 A 时说的
> 「Archery 侧把'表缺索引'转成可执行的建索引 DDL（这是 Archery 的强项）」**。
> 也就是说 —— **原本设想由 RaccoonX 承担的那部分价值，实测证明它承担不了，只能由 Archery 承担。**

---

## 7. 实测到的坑（全部 Phase 0 真跑踩出来的）

| # | 坑 | 现象 | 解法 |
|---|---|---|---|
| 1 | **Python 3.11.6 没有 `_sqlite3`** | `import sqlite3` → `ModuleNotFoundError: No module named '_sqlite3'` | 源码编译时 `pkg-config` 找不到 `sqlite3.pc` → configure 判 `MODULE__SQLITE3_STATE=disabled` → `Setup` 里 `# _sqlite3` |
| 2 | **重编 Python 会丢 `_ssl`** | CentOS 7 的 `openssl-devel` 是 1.0.2k，Python 3.11 要 ≥1.1.1 | **两者不可兼得** → 实测用**零侵入注入**：把新编的 `_sqlite3.so` 放进 venv 的 site-packages（sys.path 找得到扩展模块），保留原 3.11.6 的 `_ssl` |
| 3 | **全局 `CC`/`CXX` 指向已卸载的 devtoolset-9** | `/etc/profile.d/devtoolset-9.sh` 指向不存在的路径 → 任何源码编译立刻 `Errno 2` | 只在本次命令内覆写为 devtoolset-8（gcc 8.3.1）；**不改机器级配置** |
| 4 | **pip 在 CentOS 7 上选错版本回退编译** | 选了需 glibc 2.28 的新版 → 回退源码编译 → 撞坑 3 → 21 个包全军覆没 | 锁版本 + `--only-binary=:all:` |
| 5 | **`api_keys.db` 属主不是服务用户** | API 全 500（`readonly database`）| `chown -R raccoonx:raccoonx /opt/raccoonx/data` |
| 6 | **自己建 API Key 表结构与上游不一致** | 上游 `_get_key_db()` 会 `ALTER TABLE` 补列，结构不一致会炸 | **直接调上游的 `_get_key_db()` / `_generate_key()` / `_hash_key()` 建 Key** |
| 7 | **首次启动要建 24 套模板 830 条查询** | 5003 要 **2~3 分钟**才监听 | systemd `Restart=always` + 启动后等 30 秒再探活 |
| 8 | **`api_keys.db` 是 `pro_data/` 下的第 8 个 SQLite** | 设计 v2 只列了 7 个 | 以实测为准 |
| 9 | **`mysql_top_full_table_scan` 的无符号减法溢出** | MySQL `ERROR 1690` → 整条采集查询失败 | （上游 bug，见 §3.2 路径 C）|

---

## 8. 134 dev 现状（保留供复测）

| 项 | 值 |
|---|---|
| 安装目录 | `/opt/raccoonx/`（947 MB，tarball v26.10.27.1）|
| venv | `/opt/raccoonx/venv`（Python **3.11.6**，22 个包全锁版本）|
| 补编的 Python | `/opt/raccoonx/python3.11`（3.11.10，独立 prefix，**仅用于提供 `_sqlite3.so`**）|
| systemd | `raccoonx.service`，enabled + active，独立用户 `raccoonx` (uid 993) |
| 端口 | 5003，`GET /api/v1/health` → healthy |
| 凭据（root-only 600）| `/root/raccoonx_admin_pwd.txt`（admin 密码）· `/root/.rx_apikey`（API Key）· `/root/.rx_dbpwd`（MySQL 密码）|
| 测试库 | `raccoonx_probe.big_scan`（50 万行，create_time 无索引）|
| **Archery 影响** | ✅ **零** —— `find /opt/archery/prod -newermt '2026-10-29 10:30'` 结果为空；两个 service 均 active；9003 返回 302 |

### 8.1 可复现的依赖清单（22 个包，全部锁版本 + manylinux_2_17 wheel）

```
flask==3.0.3          flask-socketio==5.3.6   gevent==24.2.1        Werkzeug==3.0.4
pymysql==1.1.1        psutil==5.9.8           PyYAML==6.0.2         cryptography==42.0.8
python-docx==1.1.2    docxtpl==0.16.7         reportlab==4.2.5      openpyxl==3.1.5
PyPDF2==3.0.1         beautifulsoup4==4.12.3  numpy==1.26.4         pandas==2.2.3
apscheduler==3.10.4   requests==2.32.3        croniter==2.0.7       bcrypt==4.2.1
PyJWT==2.9.0          redis==5.0.8            urllib3==2.2.3
gevent-websocket==0.10.1   JPype1==1.5.1
```

---

## 9. 给 Phase 1 的结论

**Phase 1 不许按原设计开工**（runbook §1 纪律：结局 C 必须认账停手、重新评估）。

开工前必须先由决策人拍板 §6 的三条路。拍板为**路 2**时，Phase 1 的范围需要调整为：

| 保留 | 砍掉 / 改 |
|---|---|
| RaccoonX 触发巡检（`POST /api/v1/inspect`）| ❌ 不用 API 的 `findings` / `total_score` |
| 从 `pro_history.auto_analyze` 读 issue 清单 | ❌ 「库选择」下拉框（MySQL 实例级）|
| 展示基线 / 锁等待 / 冗余索引等巡检事实 | ⚠️ finding 字段映射整体重写为 `col1..col5` + `fix_sql` |
| 复制 SQL 交互（决策 C 的落地通道）| ➕ **新增**：Archery 侧自算"缺索引 → CREATE INDEX DDL"（路 2 的核心）|
| Word 报告链接（只存 URL 不外链）| ⚠️ 健康分改为 Archery 侧按 `auto_analyze` 自算（`penalty = high×8 + medium×3 + low×1`）|
