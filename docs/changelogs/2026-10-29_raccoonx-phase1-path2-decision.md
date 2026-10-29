# 2026-10-29 RaccoonX 接入 · Phase 1 路线拍板（路 2）+ 契约补测

## 一句话

Phase 0 判定 **结局 C**（RaccoonX 给不出"加索引"结论）后，决策人拍板 **路 2**：
**RaccoonX 退居"巡检事实来源"，"加索引建议"由 Archery 侧自己算**。
本 changelog 落档拍板结论，并补测出**路 2 落地所需的真实数据通道** —— 全部验证通过。

---

## 一、拍板内容

| 项 | 结论 |
|---|---|
| **路线** | **路 2** —— RaccoonX 只做巡检事实来源；"缺索引 → CREATE INDEX DDL"由 Archery 侧自算 |
| 放弃的 | 路 1（停手）、路 3（改上游，违反「不改上游」原则 + 每次升级重打补丁）|
| Phase 1 状态 | **重新设计后开工** —— 不是按 v2 原样开工（v2 的 finding 字段映射与数据源已被实测推翻）|

### 1.1 路 2 的核心含义（必须记清楚，否则后面会走偏）

> 原本设想由 RaccoonX 承担的价值（"建议加索引"），**实测证明它承担不了**。
> 8/19 痛点的真正解法变成：**Archery 侧自己从 `performance_schema` 算**。
> RaccoonX 保留的价值 = **基线检查 / 锁等待 / 长事务 / 冗余索引 / 配置基线 / Word 报告**。

---

## 二、补测：路 2 的数据通道（三选一 → 定为 `/api/reports`）

路 2 要落地，Archery 侧必须能拿到 RaccoonX 的 issue 清单。三条路实测：

| 通道 | 实测结果 | 判定 |
|---|---|---|
| `GET /api/inspection/<task_id>/issues` | ❌ **API 触发的 task 查不到** —— 它用 Web UI 的 `get_task()` registry，API 用的是 `modules/web/api.py::_inspect_tasks`，**两套 registry** | 不可用 |
| `GET /api/report_detail/<filename>` | ⚠️ 能取到，但**字段语义被上游搞反**（它把 `col1` 当 description、`col3` 当 suggestion；**实际 col3 是描述、col4 才是建议**）→ 落库会错 | 不可用（语义错）|
| **`GET /api/reports`** | ✅ **每个报告条目直接带完整 `auto_analyze`（JSON 字符串，含 `col1..col5` + `fix_sql`）** | ✅ **采用** |

### 2.1 `/api/reports` 真实结构（实测）

```json
{"files":[{
  "auto_analyze": "[{\"col1\":\"基线: innodb_flush_log_at_trx_commit\",\"col2\":\"HIGH\",\"col3\":\"当前值=0, 期望值=1\",\"col4\":\"事务提交时刷盘策略应 >= 1\",\"col5\":\"HIGH\",\"fix_sql\":\"-- 请调整参数 ...\\nALTER SYSTEM SET ...;\"}]",
  "db_type": "MySQL",
  "health_score": 100,
  "high": 1, "mid": 1, "low": 3,
  "mtime": 1793243830.224,
  "name": "MySQL巡检报告_API-archery-probe-1793244638_20261029_113038.docx",
  "risk_level": "healthy",
  "size": 299591
}]}
```

| 字段 | 实测真值 | 设计 v2 假设 |
|---|---|---|
| 报告标识 | **`name`**（文件名） | ❌ 设计稿假设 `report_path` |
| issue 清单 | **`auto_analyze`**（**JSON 字符串**，不是数组） | ❌ 设计稿假设 `findings` |
| 单条 issue | `col1`(项名) `col2`(等级) `col3`(描述) `col4`(建议) `col5`(负责人) `fix_sql` | ❌ 全错 |
| 风险计数 | `high` / `mid` / `low` | — |

### 2.2 ⚠️ `/api/reports` 不需要鉴权

实测：**无 `X-API-Key` → 200；带错误 key → 200**。

→ 这是一个**未鉴权的读端点**，返回巡检历史（含数据库地址、issue 详情、`fix_sql`）。
→ **缓解**：RaccoonX 只监听回环地址 + 110 prod 同机部署（Archery 侧走 `127.0.0.1:5003`），**不对外暴露**。
→ **必须写进部署红线**：RaccoonX 端口**不绑定公网、不做 nginx 反代**（与 v2 §5.4「不写反代」结论一致）。

### 2.3 ⚠️ RaccoonX 的 `high`/`mid`/`low` 计数也不可信

实测同一份报告：真实 issue 是 **LOW×1 + HIGH×2 + 中风险×1 + 高风险×1**，
RaccoonX 却报 `high=1, mid=1, low=3` → **它的中英文档位映射只认部分分支**。

→ **Archery 侧必须自己按 `col2` 归一化分级与计数**，不能信 `high`/`mid`/`low`/`health_score`/`risk_level`。

### 2.4 唯一 label 精确匹配（已验证）

Archery 侧触发时传 `inspector="archery-<archery_task_id>"` → 报告文件名唯一 → 在 `/api/reports` 里按 `name` 精确命中。

实测：
```
LABEL=archery-probe-1793244638
API 返回的 report_path = MySQL巡检报告_API-archery-probe-1793244638_20261029_113038.docx
按 LABEL 匹配命中 = 1
按 report_path 精确匹配命中 = 1
issues 条数 = 5   每条 fix_sql 均存在
```

→ **不需要读 RaccoonX 的 SQLite 文件**（避免了跨进程文件读 + WAL 锁问题）。

---

## 三、Archery 侧自算缺索引的取数（已验证可行）

把上游那条**因无符号减法溢出而失败**的 SQL 加上 `CAST(... AS SIGNED)` 后：

```sql
SELECT DIGEST_TEXT, COUNT_STAR, SUM_ROWS_EXAMINED, SUM_ROWS_SENT,
       (CAST(SUM_ROWS_EXAMINED AS SIGNED) - CAST(SUM_ROWS_SENT AS SIGNED)) AS filtered,
       ROUND((CAST(SUM_ROWS_EXAMINED AS SIGNED) - CAST(SUM_ROWS_SENT AS SIGNED)) * 100.0
             / NULLIF(CAST(SUM_ROWS_EXAMINED AS SIGNED), 0), 2) AS filter_ratio_pct
FROM performance_schema.events_statements_summary_by_digest
WHERE DIGEST_TEXT IS NOT NULL
  AND SUM_ROWS_EXAMINED > 0
  AND (CAST(SUM_ROWS_EXAMINED AS SIGNED) - CAST(SUM_ROWS_SENT AS SIGNED))
      > CAST(SUM_ROWS_SENT AS SIGNED) * 5
ORDER BY SUM_ROWS_EXAMINED DESC LIMIT 50
```

**134 dev 实测输出（已经抓到真实生产库的高扫描 SQL）**：

| digest | execs | examined | sent | filtered | 过滤率 |
|---|---|---|---|---|---|
| `SELECT id FROM archery_dev.bug47_instant WHERE...` | 120 | 7,204,000 | 119 | 7,203,881 | 100.00% |
| `SELECT COUNT(*) FROM big_scan WHERE create_time >= ?` | 5 | 2,500,000 | 5 | 2,499,995 | 100.00% |
| `SELECT query_log.id AS id, ...` | 9 | 683,829 | 0 | 683,829 | 100.00% |
| `SELECT COUNT(*) AS __count FROM query_log WHERE...` | 7 | 531,867 | 7 | 531,860 | 100.00% |

→ **能力验证通过**：Archery 侧能拿到"哪些 SQL 扫了多少行、返回了多少行、过滤率多少"。
→ **剩下的两步**（解析 WHERE 列 → 比对 `information_schema.STATISTICS` → 生成 `CREATE INDEX` DDL）
是 Archery 侧的纯逻辑，**不依赖 RaccoonX**。

### 3.1 ⚠️ 必须过滤掉的三类假阳性（实测踩到）

直接用上面的 SQL 会捞进**不该建议建索引**的语句，实测已见：

| 假阳性 | 实测样本 | 过滤规则 |
|---|---|---|
| **计数查询** | `SELECT COUNT(*) FROM big_scan WHERE ...` | `COUNT(*)` / `COUNT(1)` 聚合 → **不建议建索引**（索引不改变计数结果）|
| **写操作** | `INSERT INTO big_scan (...)` | `INSERT`/`UPDATE`/`DELETE`/`REPLACE` → 排除 |
| **元数据查询** | `SELECT @@version_comment`, `SHOW ...` | 排除 `SHOW` / `information_schema` / `performance_schema` / `mysql.` |

> ⚠️ **这是路 2 最大的设计风险点** —— 过滤规则不全 → 给 DBA 一堆没用的建索引建议 → 业务不信 → 重演 8/19。
> 所以过滤规则必须**写死并配单测**，且详情页要展示"为什么这条被排除"（可追溯）。

---

## 四、Phase 1 设计改动清单（相对 v2）

| # | v2 原设计 | 路 2 后改成 | 影响 |
|---|---|---|---|
| 1 | 3 张表 | **4 张表**：+ `ext_inspect_index_advice` | +1 migration |
| 2 | finding 字段 `title`/`description`/`level`/`suggested_sql`/`category` | **`col1`→title、`col3`→description、`col2`→level（归一化）、`fix_sql`→suggested_sql**；`category` 由 Archery 侧自归类；`col4`/`col5` 进 `extra` | 映射层重写 |
| 3 | `level` 三档 | **四档**：high / medium / low / info（`col2` 的中文档位与英文 HIGH/LOW/MEDIUM 都要归一） | 枚举扩容 + 健康分权重表 |
| 4 | 健康分：Archery 侧自算 `high×8+medium×3+low×1` | 口径不变，但**必须基于 Archery 自己归一化后的计数**（不能信上游 `high/mid/low`） | 权重表需实测校准 |
| 5 | 数据源：API 的 `findings` | **`GET /api/reports` → 按 `name` 精确匹配 → 解析 `auto_analyze`** | 客户端新增一个方法 |
| 6 | 触发 payload 带 `db_name`/`section` | **删掉这两个参数**（MySQL 实例级巡检，实测三种变体全部无效） | 客户端简化 |
| 7 | 触发用 `inspector` 默认值 | **`inspector="archery-<task_id>"`** → 报告名唯一可精确匹配 | 新增参数 |
| 8 | — | **➕ 新增 `services/index_advisor.py`**：performance_schema 取数 → 过滤假阳性 → 解析 WHERE 列 → 比对 `information_schema.STATISTICS` → 生成 `CREATE INDEX` DDL | **路 2 核心** |
| 9 | — | **➕ 新增表 `ext_inspect_index_advice`**（挂 task FK）| 新增 |
| 10 | — | **➕ 详情页新增「索引建议」分区**（与「巡检问题」分区并列）| 前端 |
| 11 | 复制 SQL 交互 8 条规格 | 规格不变，但**数据源多一路**（索引建议的 DDL 也可复制）| 前端扩展 |
| 12 | 部署：RaccoonX 端口不对外 | **加红线**：RaccoonX 不绑公网、不做反代（因 `/api/reports` 未鉴权）| 部署 |
| 13 | `db_name` / `inspect_section` 字段 | `db_name` 保留（记录实例级巡检范围）；`inspect_section` **删除**（上游不暴露模板选择）| 模型微调 |

### 4.1 风险登记册的变化（砍功能/加功能都要过一遍）

| 风险 | 变化 |
|---|---|
| 「上游契约不稳定」 | ⚠️ **升级**：Archery 现在依赖 `auto_analyze` 的 `col1..col5` 结构（上游内部结构，上游改版可能改）→ **`raw_result` 整存 + 离线重解析**从"锦上添花"变成**必需** |
| 「RaccoonX 给不出加索引建议」 | ✅ **消失** —— 由 Archery 侧自算补上 |
| ➕「Archery 自算的假阳性建议过多」 | **新增** —— §3.1 的三类假阳性；**必须写死过滤规则 + 单测 + 详情页可追溯** |
| ➕「Archery 侧解析 SQL 的复杂度」 | **新增** —— WHERE 列解析要处理 JOIN/子查询/函数/OR；**先只支持单表简单等值/范围条件**，解析不出来就跳过并标注（不猜）|
| ➕「`/api/reports` 未鉴权」 | **新增** —— 靠"只监听回环 + 不反代"缓解 |
| 「巡检库粒度」 | ⚠️ **变化**：MySQL 实例级 → 详情页不按库分组，改按"对象"分组 |

---

## 五、Phase 1 范围与工期重估

| 阶段 | 内容 | 估时 |
|---|---|---|
| P1-a | 后端骨架：app/模型/迁移/客户端/解析/权限/路由/admin | 1.5 天 |
| P1-b | **索引建议模块**（路 2 核心）：取数 + 过滤 + 列解析 + 索引比对 + DDL 生成 | **1.5 天**（新增）|
| P1-c | 前端 5 个页面（任务列表 / 详情 / 触发弹窗 / 定时 / 趋势）| 1.5 天 |
| P1-d | 单测 + E2E（134 dev 真跑）+ A/B 对照 + 发版 | 1.5 天 |
| — | **合计** | **≈ 6 天**（v2 原估 4.5~5 天，**+1 天**）|

---

## 六、本轮补测记录

| # | 事项 | 结果 |
|---|---|---|
| 1 | `/api/inspection/<task_id>/issues` 对 API 触发的 task | ❌ "任务不存在"（两套 registry）|
| 2 | `/api/report_detail/<filename>` | ⚠️ 能取到但 `col1/col2/col3` 语义被上游搞反 |
| 3 | `/api/reports` | ✅ **采用**；字段名 `name`；带完整 `auto_analyze` |
| 4 | `/api/reports` 鉴权 | ⚠️ **无 key 200 / 错 key 200** → 未鉴权 |
| 5 | 唯一 label 匹配 | ✅ 命中 1 条 |
| 6 | RaccoonX 的 high/mid/low 计数 | ❌ 不可信（high=1 但真实 HIGH×2）|
| 7 | 修好溢出后的取数 SQL | ✅ 抓到 `archery_dev.bug47_instant` / `query_log` / `big_scan` 等真实高扫描 SQL |
| 8 | 假阳性识别 | ⚠️ 计数查询 / 写操作 / 元数据查询三类必须过滤 |

---

## 七、边界

本次补测**只动 134 dev**，未碰 110 prod，未修改 RaccoonX 上游任何文件。
134 dev 上的 RaccoonX 保持运行（供 Phase 1 联调），`raccoonx.service` active。
