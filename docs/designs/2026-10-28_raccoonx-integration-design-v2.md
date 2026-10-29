# RaccoonX 接入 Archery · 详细设计（v2 · 决策落地版）

> **性质**：详细设计（可直接动手写代码）
> **版本**：v2 —— 基于 2026-10-28 三个拍板决策重写，**取代** 8/21 的 v1 设计稿
> **作者**：mavis
> **关联**：[实施规划](../plans/2026-10-28-raccoonx-integration-plan.md) · [Phase 0 Runbook](../plans/2026-10-28-raccoonx-phase0-runbook.md) · [决策 changelog](../changelogs/2026-10-28_raccoonx-integration-decisions.md)
> **被取代的旧稿**：[2026-08-21_raccoonx-integration-design.md](./2026-08-21_raccoonx-integration-design.md)（仍保留存档，差异见附录 B）

---

## 📌 阅读前必看：设计确定性分区

这份设计里有一部分**不需要等 Phase 0** 就能开工，另一部分**必须等实测契约出来才能定**。
全文用两个标记区分，**别把 🔶 的部分当成已确定的去写代码**：

| 标记 | 含义 | 现在能做什么 |
|---|---|---|
| ✅ **已确定** | 不依赖 RaccoonX 实测 API 契约 | 直接实现 |
| 🔶 **待实测回填** | 依赖 Phase 0 实测的 API 契约 / 巡检能力 | 先留接口和降级分支，Phase 0 出结论后回填 |

**Phase 0 没跑完之前可以开工的部分**：数据模型、权限、路由骨架、页面框架、部署脚本、测试脚手架、菜单。
**不能开工的部分**：RaccoonX 客户端的具体字段映射、健康分口径、巡检库粒度、finding 字段名。

---

## 📌 Phase 0 实测回填（2026-10-29 · 本节取代全文所有 🔶 标记）

> **Phase 0 已于 2026-10-29 在 134 dev 真跑完成。**
> 完整证据：[**2026-10-29_raccoonx-api-probe.md**](./2026-10-29_raccoonx-api-probe.md) ·
> 结论摘要：[2026-10-29_raccoonx-phase0-results.md](../changelogs/2026-10-29_raccoonx-phase0-results.md)
>
> ⚠️ **本节结论优先于全文任何 🔶 段落。** 下面 6 处 🔶 已被实测值取代。

### ① 全文 🔶 逐条回填

| 位置 | 原 🔶 假设 | **实测真值** |
|---|---|---|
| §1.3 #4 章节口径 | "章节口径待 Phase 0 实测后定 UI" | ✅ **巡检章节管理是 RaccoonX 的既有功能**（`inspection_template` / `inspection_chapter` / `inspection_query` 三表，实测 24 模板 / 379 章节 / 830 查询）→ **不做 UI 的结论成立** |
| §1.3 #5 `template` 字段 | "字段是否存在、叫什么都不知道" | ✅ RaccoonX 侧有 `template_id`（`run_mysql` 支持 `db_info.get('template_id')`），但 **API 不暴露该参数** → 只能走 builtin 模板 → **Archery 侧不暴露模板选择** |
| §1.3 #9 版本 | "锁 v26.10.27.1（Phase 0 实测版本为准）" | ✅ **实测确认 v26.10.27.1**（`version.json` + `/api/v1/health` 双重确认）|
| §1.3 #10 健康分 | "若无上游健康分则 Archery 侧自算" | ⚠️ **上游有**（`total_score` + `risk_breakdown` 四档）**但 MySQL 上恒为 100/pass，与真实 issue 数不符** → **仍按原方案由 Archery 侧自算** |
| §3.2 API Key 从哪取 | "待实测回填" | ✅ Web UI **API Key 管理页**（菜单 `apikey`）· 底层 SQLite + `sha256` · 格式 `dk-` + hex48 · **需绑定 `user_id`**，否则 MCP 侧拒绝 |
| §3.3 `db_name` 字段 | "如果 RaccoonX 只支持整实例巡检，库这一维就是空的" | ✅ **确认：MySQL 就是整实例巡检** —— `database` 只对 pg/tidb/oracle/oceanbase 生效 → **「库选择」下拉框在 MySQL 场景做不了** |
| §3.3 `inspect_section` | "占位不暴露 UI" | ✅ **维持占位** |
| §3.3 `db_names` 逗号串 | "一次能不能巡多个库待实测" | ✅ **不能** —— MySQL 实例级，天然覆盖实例下所有库 → **逗号串设计仍然成立**（记录巡检覆盖范围）|
| §5.4 `trigger_inspect()` payload | "`db_name`? `database`? `schema`?" | ⚠️ **都不对** —— payload 里**没有库字段**（MySQL）→ **`db_name`/`section` 两个参数应删除** |
| §5.4 `FIELD_ALIASES` | "多候选兜底" | ✅ 实测固定：`task_id` / `status` / `result` / `report_path` / `total_score` / `risk_breakdown` —— 可简化为直取 |
| §5.2 finding 字段名 | "待实测" | ❌ **本文假设全错** —— 实测是 `col1`(名称) / `col2`(等级) / `col3`(描述) / `col4`(优先级) / `col5`(负责人) / `fix_sql`(修复 SQL) |
| §5.5 资源表 | "常驻估 500MB~1GB"、"巡检估 1~5 分钟" | ✅ **实测常驻 120 MB / 峰值 253 MB / 磁盘 947 MB / 巡检 3~11 秒** |
| §5.5 首次启动 | "配置文件位置、API Key 入口、报告落盘路径待实测" | ✅ 落盘在 `data/`（8 个 SQLite + `reports/`）· 报告名 `MySQL巡检报告_{label}_{ts}.docx` · **首次启动建 24 套模板要 2~3 分钟** |

### ② ⚠️ 实测新发现的两个硬问题（本文未预见，必须改设计）

**问题 1 —— API 的 `findings` / `total_score` 不可信**

上游把问题清单放在 `context['auto_analyze']`，但 `_parse_inspect_result()` 只找 `findings` / `issues`
→ **API 返回的 `findings` 恒空、`total_score` 恒 100**（实测同一时刻真实有 5 条 issue，含 1 个 HIGH）。

→ **Archery 侧不能读 API 的 `findings`**，必须改从
`data/pro_data/pro_history.db` → `inspection_history` → `auto_analyze`（JSON 数组，含 `fix_sql`）取，
或解析 Word 报告。

**问题 2 —— ⚠️ 生死线判定 = 结局 C**

RaccoonX 在 MySQL 8.0 上**给不出"加索引"结论**（三条采集路径全断，详见 api-probe §3.2）：
`table_statistics` 表在 8.0 已移除 · MySQL 巡检路径不调 index_health · 全表扫描采集 SQL 无符号减法溢出。

→ **按 runbook 纪律「结局 C 必须认账停手、重新评估」，Phase 1 不许按本文原样开工。**
→ 重新评估的三条路见 api-probe §6（**路 2：Archery 侧自算"缺索引 → CREATE INDEX DDL"**）。

### ③ 本文仍成立的部分

数据模型（3 张表）、权限模型、django-q2 异步机制、前端 5 个页面、复制 SQL 交互规格、
「复制 SQL」作为唯一落地通道（决策 C）、`raw_result` 整存原始返回、**不改上游**原则 —— **全部不变**。

> ⚠️ 唯一需要重新设计的是 **finding 字段映射**（§5.4）和**数据来源**（问题 1）。

---

## 📌 Phase 1 路线修订（路 2 · 2026-10-29 拍板）

> **决策**：Phase 0 判定结局 C 后，决策人拍板 **路 2** ——
> **RaccoonX 退居「巡检事实来源」，「缺索引 → CREATE INDEX DDL」由 Archery 侧自算。**
>
> 完整落档：[2026-10-29_raccoonx-phase1-path2-decision.md](../changelogs/2026-10-29_raccoonx-phase1-path2-decision.md)
> 本节是**实施依据**，与上文冲突处以本节为准。

### A. 三个必须知道的实测结论

**① 数据源换掉 —— 不能读 API 的 `findings`**

| 通道 | 实测 | 判定 |
|---|---|---|
| `GET /api/v1/inspect/{id}` 的 `findings` | **恒空**（上游 key 名错配：`collect_issues` 放 `auto_analyze`，解析层只找 `findings`/`issues`）| ❌ |
| `GET /api/inspection/{task_id}/issues` | API 触发的 task **查不到**（与 Web UI 是两套 registry）| ❌ |
| `GET /api/report_detail/<filename>` | 能取到，但**上游把 `col1/col2/col3` 语义搞反**（实际 col3 才是描述、col4 才是建议）| ❌ |
| **`GET /api/reports`** | 每个报告条目**直接带完整 `auto_analyze`**（JSON 字符串，含 `col1..col5` + `fix_sql`）| ✅ **采用** |

`/api/reports` 单条结构（实测）：
```json
{"auto_analyze":"[{...}]","db_type":"MySQL","health_score":100,
 "high":1,"mid":1,"low":3,"mtime":1793243830.224,
 "name":"MySQL巡检报告_API-archery-probe-1793244638_20261029_113038.docx",
 "risk_level":"healthy","size":299591}
```

> ⚠️ **`/api/reports` 不需要鉴权**（无 key 200 / 错 key 200）→ 部署红线：**只监听回环、不反代、不绑公网**。
> ⚠️ **RaccoonX 的 `high/mid/low` 与 `health_score` 也不可信**（实测 high=1 但真实 HIGH×2）→ Archery 侧自己归一化。

**② 唯一 label 精确匹配（已验证）**

触发时传 `inspector="archery-<archery_task_id>"` → 报告文件名唯一 → 在 `/api/reports` 里按 `name` 精确命中 1 条。
**不需要读 RaccoonX 的 SQLite 文件**（避免跨进程文件读 + WAL 锁）。

**③ finding 字段映射整体重写**

| v2 原假设 | **实测真值** |
|---|---|
| `title` / `description` / `level` / `suggested_sql` | **`col1` / `col3` / `col2` / `fix_sql`** |
| `category` | **RaccoonX 不给** → Archery 侧自归类 |
| severity 三档 | **四档**：`col2` 有中文档位（`高风险`/`中风险`/`低风险`/`建议`）**和**英文（`HIGH`/`LOW`/`MEDIUM`）→ 都要归一 |
| 优先级 / 负责人 | `col4` / `col5` → 存 `extra` |

### B. 数据模型：3 张表 → **4 张表**

```
ext_inspect_task ──1:N──> ext_inspect_finding      （RaccoonX 巡检问题）
        │
        └──────1:N──> ext_inspect_index_advice    （★ 新增：Archery 侧算出的索引建议）
ext_inspect_schedule（M2M ext_inspect_task）
```

```python
class InspectIndexAdvice(models.Model):
    """Archery 侧自算的缺索引建议（路 2 核心产物）"""

    id = models.AutoField(primary_key=True)
    task = models.ForeignKey(InspectTask, on_delete=models.CASCADE,
                             related_name="index_advices", verbose_name="巡检任务")
    level = models.CharField("级别", max_length=8, choices=LEVEL_CHOICES, default="medium")
    ## 受影响对象: "db.table.column"
    affected_object = models.CharField("受影响对象", max_length=256)
    affected_table = models.CharField("表", max_length=128, db_index=True)
    affected_column = models.CharField("字段", max_length=128, db_index=True)
    ## 建议 DDL —— 决策 C 后的唯一落地通道
    suggested_sql = models.TextField("建议建索引 DDL")
    ## 证据: 命中的 SQL 摘要 / 扫描行数 / 返回行数 / 过滤率
    evidence_sql = models.TextField("命中 SQL", default="", blank=True)
    rows_examined = models.BigIntegerField("扫描行数", null=True, blank=True)
    rows_sent = models.BigIntegerField("返回行数", null=True, blank=True)
    filter_ratio = models.FloatField("过滤率", null=True, blank=True)
    exec_count = models.BigIntegerField("执行次数", null=True, blank=True)
    ## 现有索引情况（说明为什么缺）
    existing_indexes = models.JSONField("现有索引", default=list, blank=True)
    extra = models.JSONField("原始字段", default=dict, blank=True)
    created_at = models.DateTimeField("创建时间", auto_now_add=True)

    class Meta:
        db_table = "ext_inspect_index_advice"
        indexes = [
            models.Index(fields=["task", "level"], name="idx_inspect_advice_task"),
            models.Index(fields=["affected_table"], name="idx_inspect_advice_tbl"),
        ]
```

> ⚠️ **同样不加唯一约束**（DBA-bug 51 的教训）：同一张表的同一个字段，可能被多条不同 SQL 命中 → 多条建议合法。

### C. ★ 新增模块：`services/index_advisor.py`（路 2 核心）

```python
def collect_high_scan_sql(conn, limit=50) -> list:
    """从 performance_schema 取高扫描 SQL（修掉上游的无符号溢出）"""
    # ✅ 必须 CAST(... AS SIGNED) —— 上游原 SQL 因 BIGINT UNSIGNED 减法溢出报 ERROR 1690

def is_false_positive(sql: str) -> tuple:
    """假阳性过滤：返回 (是否排除, 排除原因) —— 排除原因要落库，详情页可追溯"""

def parse_where_columns(sql: str, default_schema: str) -> list:
    """解析 WHERE 条件里的列。只支持单表简单等值/范围条件；
       JOIN / 子查询 / 函数包裹 / OR 混合 → 解析不出来就跳过，不猜"""

def missing_index_columns(conn, schema, table, columns) -> list:
    """比对 information_schema.STATISTICS，找出没有索引覆盖的列"""

def build_create_index_ddl(schema, table, columns, indexes) -> str:
    """生成 CREATE INDEX DDL"""
```

#### C.1 三类必须过滤的假阳性（实测踩到）

| 假阳性 | 实测样本 | 规则 |
|---|---|---|
| **计数查询** | `SELECT COUNT(*) FROM big_scan WHERE create_time >= ?` | 聚合函数 `COUNT/SUM/AVG/MIN/MAX` 出现在最外层 → 排除（索引不改变聚合结果）|
| **写操作** | `INSERT INTO big_scan (...)` | `INSERT/UPDATE/DELETE/REPLACE` → 排除 |
| **元数据查询** | `SHOW ...` / `information_schema.*` / `performance_schema.*` / `mysql.*` | 排除 |

> **这是路 2 最大的风险点**：过滤不全 → 给 DBA 一堆没用的建索引建议 → 业务不信 → **重演 8/19**。
> → 过滤规则**写死 + 配单测 + 排除原因落库**（详情页显示「为什么这条没建议」）。

#### C.2 列解析的边界（**只做能确定的，不猜**）

| 支持 | 不支持 → 跳过并记录原因 |
|---|---|
| `WHERE col = ?` | `JOIN` 涉及多表 → 只在单表时解析 |
| `WHERE col > / >= / < / <= ?` | 子查询 / `EXISTS` |
| `WHERE col IN (...)` | 函数包裹的列（`DATE(create_time) = ?`）|
| `WHERE a = ? AND b = ?` | `OR` 混合的复杂条件 |

→ 解析不出来的 SQL **不出建议**（宁可少给，不可给错）。**但 RaccoonX 的 issue 清单照常展示**。

### D. 客户端与解析层改动

```python
class RaccoonXClient:
    # ✅ 新增：按唯一 label 精确匹配取 issue 清单
    def fetch_issues_by_report(self, report_name: str) -> list:
        """GET /api/reports → 按 name 精确匹配 → json.loads(auto_analyze)"""
    # ❌ 删掉：trigger_inspect 的 db_name / section 参数（MySQL 实例级，实测无效）
    # ✅ 新增：trigger_inspect(..., inspector="archery-<task_id>")
```

**issue 归一化**（`services/issue_normalizer.py`）：
```python
LEVEL_MAP = {
    "高风险": "high", "HIGH": "high", "高": "high",
    "中风险": "medium", "MEDIUM": "medium", "中": "medium",
    "低风险": "low", "LOW": "low", "低": "low",
    "建议": "info", "INFO": "info",
}
```

> ⚠️ **`col2` 的档位是中英文混用的**（基线类用英文 `HIGH`/`LOW`，规则类用中文 `高风险`/`中风险`）→ 必须两套都映射。

**健康分口径（不变，但基于自归一化的计数）**：
`penalty = high×8 + medium×3 + low×1 + info×0` → `score = max(0, 100 - penalty)`
→ **不能用** RaccoonX 的 `health_score` / `high` / `mid` / `low`（实测不可信）。

### E. 部署红线新增一条

| # | 红线 | 原因 |
|---|---|---|
| **12** | **RaccoonX 端口只监听回环，不做反代、不绑公网** | `/api/reports` **未鉴权**，返回巡检历史（含库地址、issue 详情、`fix_sql`）|

### F. 工期重估

v2 原估 **4.5~5 天** → 路 2 后 **≈ 6 天**（索引建议模块 +1 天）。

---

## 0. 一页纸速览

| 项 | 结论 |
|---|---|
| **做什么** | Archery 内置数据库巡检：业务 RD 点一下看到自己库的风险条目，**把建议 SQL 复制出来**，人工提进现有 DDL 工单 |
| **不做什么** | ❌ 不做巡检→工单自动联动（决策 C） ❌ 不嵌 RaccoonX 监控大屏（决策 A） ❌ 不碰 RaccoonX 自带工单闭环 |
| **RaccoonX 定位** | **后端巡检引擎**，对最终用户不可见（决策 A），Archery 只通过 REST API 调它 |
| **新增表** | **3 张**（不是 8/21 的 4 张 —— 砍掉数据源映射表）|
| **新增 perm** | 4 个（`view/add/change/delete_inspecttask`）|
| **新增页面** | Phase 1：3 个 · Phase 2：2 个 |
| **前端形态** | Django template + 手写 CSS + 原生 JS（**沿用 ddl_gh_ost / ddl_sync 既有形态，不引 Vue/Element UI**），图表用**本地已存在的** `common/static/echarts/echarts.min.js` |
| **部署形态** | RaccoonX 裸机 systemd（`/opt/raccoonx/`，端口 5003）· **不需要 nginx 反代**（决策 A 的直接收益）|
| **工时** | Phase 1 ≈ 4~5 天 · Phase 2 ≈ 3 天 |
| **最大风险** | 巡检给不出"建议加索引"（8/19 的 SQLAdvisor / SOAR 就是这么被否的）→ 由 Phase 0 生死线判定 |
| **开工硬约束** | **Phase 0 没跑完，Phase 1 不许开工** |

---

## 1. 设计前提

### 1.1 三个已拍板决策（2026-10-28）

| # | 议题 | 结论 | 对本设计的直接影响 |
|---|---|---|---|
| ① | 巡检发现的��险，闭环在哪一边做 | **C · 只做展示** | Phase 3 工单联动**整块不做**；「复制 SQL」从附赠功能**升级为核心交互**（§4.4 给了完整规格）|
| ② | 接入范围 | **A · 只做巡检** | 不嵌监控大屏 → **不写 iframe、不做 SSO、不做 nginx 反代**；RaccoonX 对用户不可见 |
| ③ | Phase 0 何时执行 | **暂不执行** | API 契约仍是假设 → 全文用 ✅/🔶 分区标记；Phase 1 开工前必须先跑 Phase 0 |

### 1.2 从 8/21 设计稿继承（仍然成立）

| 继承项 | 说明 |
|---|---|
| **Extension 隔离** | 新建 `sql/extensions/sql_inspect/`，跟 `ddl_gh_ost/` 同级，不改上游文件 |
| **权限模型** | 4 个标准 perm + `{% if perms %}` 菜单渲染 + `instancepermission` 做实例隔离 —— 与 8/12 gh-ost 任务管理（commit `c80c1ad`）完全一致 |
| **页面前端形态** | Django template 继承 `base.html` + 手写 CSS，不引入新框架 |
| **AI 默认关** | 8/19 数据出境教训：不配任何云端 LLM / 云知识库 API Key |
| **服务账号统一 `archery`** | 8/19 权限教训：工具装 `/opt/` 下、服务用 `archery` 用户跑 |
| **发版纪律** | 134 dev 验证 → commit → scp 推 110 prod → md5 校验 → 重启双服务 → 只读复核 |

### 1.3 本版**推翻**的 8/21 内容（逐条 + 原因）

| # | 8/21 写法 | 本版改成 | 原因 |
|---|---|---|---|
| 1 | 4 张表（含 `ext_inspect_datasource_map`）| **3 张表，砍掉映射表** | RaccoonX 触发 payload 是**直连凭据**（`db_type/host/port/user/password`），不是 `datasource_id`。不需要维护 Archery↔RaccoonX 的映射，省一张表 + 省一个同步脚本 + 消灭"双维护"风险 |
| 2 | `threading.Thread` 起轮询线程 | **django-q2 `async_task` + 可重入轮询** | 110 prod 是 gunicorn 多 worker（当前 5 个），worker 被杀 / HUP 时后台线程连带消失，任务永远卡在"巡检中" |
| 3 | `AESDecryptor().decrypt(instance.password)` 解密 | **`instance.get_username_password()`** | 8/21 写错了。`Instance` 用的是 `django-mirage-field` 的 `EncryptedCharField` + `PasswordMixin`，正确入口是 `get_username_password()`（见 `sql/models.py`）|
| 4 | 模板 / 深度（基础·标准·深度）三档 | **不做这个概念** | RaccoonX 实际是**巡检章节管理**（每种库可独立增删/排序/启停章节），跟"深度三档"不是一回事。🔶 章节口径待 Phase 0 实测后定 UI |
| 5 | 巡检模板 `template` 字段 | 🔶 **待实测** | 同上，字段是否存在、叫什么都不知道。先留字段但不暴露 UI |
| 6 | 端点 `GET /share/{id}` 免登录报告 | **不直接给用户开** | 免登录链接 = 无鉴权公开面。Archery 侧改成**只存 URL 不外链**，或由 DBA 在 admin 里按需取 |
| 7 | Phase 3 工单联动 | **整块删除** | 决策 C |
| 8 | 数据源同步脚本 `sync_raccoonx_datasources` | **删除** | 同 #1 |
| 9 | `version v26.8.15.0` | 🔶 **锁 v26.10.27.1**（Phase 0 实测版本为准）| v26.8.15.0 已落后 3 个版本；且 GitHub 默认分支已从 `master` 变 `main` |
| 10 | 健康分"上游直接给" | 🔶 **若无上游健康分则 Archery 侧自算** | 官方 README 全文**没提过健康分**，8/21 的 `health_score` 字段是设计者自己加的 |

### 1.4 硬约束（写进 Phase 1 开工检查表）

> **Phase 0 没跑完，Phase 1 不许开工。**

理由三条，每条都能独立致命：

1. **契约风险** —— 本规划纠正的 3 处偏差全是**拿 README 推的、不是实测的**（`datasource_id` vs 直连凭据 / `health_score` 是否存在 / `db_name` 字段叫什么）。任何一条不符，客户端代码整体重写。
2. **价值风险** —— 更糟的情况是写完才发现巡检根本给不出"建议加索引"，那 4~5 天全白搭。8/19 的 SQLAdvisor（IN 多值报错 / 单表 SEGFAULT）和 SOAR（给 100 分 OK 但没 add index 建议）**都是"装上了但业务上没用"被否**。
3. **投入风险** —— Phase 0 判定的是"**要不要做这个项目**"，Phase 1 解决的是"**怎么做**"。判定没做就开工，是同一个错误的两个版本。

---

## 2. 总体架构

### 2.1 系统上下文

```
┌──────────────────────────────────────────────────────────────────────────┐
│  浏览器 (业务 RD / DBA)                                                  │
│  └── Archery 页面「数据库巡检」  ← 唯一入口，RaccoonX Web UI 对用户不可见  │
└───────────────────────────────┬──────────────────────────────────────────┘
                                │ HTTP (Archery 侧边栏, 登录态)
┌───────────────────────────────▼──────────────────────────────────────────┐
│  Archery (gunicorn 多 worker + qcluster)                                 │
│  ┌────────────────────────────────────────────────────────────────┐      │
│  │ sql/extensions/sql_inspect/                                    │      │
│  │  views.py      页面 + AJAX 端点                                 │      │
│  │  tasks.py      django-q2 异步执行 + 轮询                        │      │
│  │  services/     client / credentials / result_parser / health   │      │
│  │  models.py     ext_inspect_task / _finding / _schedule          │      │
│  └───────────────┬────────────────────────────────┬───────────────┘      │
│                  │ REST (127.0.0.1:5003)          │                     │
│  ┌───────────────▼─────────────┐  ┌─────────────▼──────────────┐      │
│  │ ext_inspect_task            │  │ Archery 元库 (MySQL)        │      │
│  │ ext_inspect_finding         │  │  instance / instanceperm   │      │
│  │ ext_inspect_schedule        │  │  SysConfig (API Key 加密)   │      │
│  └─────────────────────────────┘  └────────────────────────────┘      │
└──────────────────────────────┬──────────────────────────────────────────┘
                               │ 直连凭据 (内存明文, 8/12 已接受)
┌──────────────────────────────▼──────────────────────────────────────────┐
│  业务 MySQL 实例  (master/slave, 110 prod 含 6446 端口转发的 cluster)     │
└──────────────────────────────────────────────────────────────────────────┘

┌──────────────────────────────────────────────────────────────────────────┐
│  RaccoonX (裸机 systemd, /opt/raccoonx/, 端口 5003, 用户 archery)       │
│  ├─ 巡检引擎 (344+ 规则, MySQL 35+)                                      │
│  ├─ 报告生成 (Word / PDF, 自动脱敏)                                     │
│  └─ AI: 全部关闭 (8/19 数据出境教训)                                     │
└──────────────────────────────────────────────────────────────────────────┘
```

### 2.2 组件清单

| 组件 | 位置 | 职责 | 新建/复用 |
|---|---|---|---|
| RaccoonX 服务 | `/opt/raccoonx/` | 巡检引擎 + 报告 | 新建（Phase 0 装）|
| RaccoonX 客户端 | `services/raccoonx_client.py` | 4 个端点 + 契约容错 | 新建 |
| 凭据解密 | `services/credentials.py` | 解 instance 凭据 + 真实端口探测 | 新建（端口探测逻辑**复用** `ddl_gh_ost/services/db.py` 的思路）|
| 结果解析 | `services/result_parser.py` | 原始 JSON → finding 列表 | 新建 |
| 健康分 | `services/health_score.py` | 无上游健康分时的自算口径 | 新建 |
| 异步执行 | `tasks.py` | django-q2 触发 + 可重入轮询 | 新建 |
| 定时调度 | `tasks.py::add_inspect_schedule` | `django_q.tasks.schedule` | 复用 `dingtalk_oa/tasks.py` 同款写法 |
| 通知 | `services/notify.py` | 高风险 / 日报推钉钉 | 复用 `dingtalk_oa` driver |
| 页面 | `templates/sql_inspect/*.html` | 5 个页面 | 新建（形态复用 `ddl_sync`）|
| 图表 | `common/static/echarts/echarts.min.js` | 趋势看板折线图 | **复用（本地已有，零外网）** |

### 2.3 一次巡检的完整时序

```
业务 RD                Archery web            django-q2            RaccoonX        业务 MySQL
   │                       │                      │                    │                │
   │ ① 点"一键巡检"        │                      │                    │                │
   │──────────────────────>│                      │                    │                │
   │                       │ ② 建 task(status=queued)                     │                │
   │                       │ ③ async_task(run_inspect, task_id)            │                │
   │                       │─────────────────────>│                    │                │
   │ ④ 返回"已提交"        │                      │                    │                │
   │<──────────────────────│                      │                    │                │
   │                       │                      │ ⑤ 解 instance 凭据 │                │
   │                       │                      │ ⑥ POST /api/v1/inspect (直连凭据)    │
   │                       │                      │───────────────────>│                │
   │                       │                      │                    │ ⑦ 连库读元数据  │
   │                       │                      │                    │───────────────>│
   │                       │                      │ ⑦' task_id         │                │
   │                       │                      │<───────────────────│                │
   │                       │                      │ ⑧ 存 raccoonx_task_id, status=running│
   │                       │                      │                    │                │
   │                       │                      │ ⑨ 排轮询任务(poll_inspect)            │
   │                       │                      │ ⑩ GET /api/v1/inspect/{id}           │
   │                       │                      │───────────────────>│                │
   │                       │                      │ ⑪ status=running → 继续排下一次轮询   │
   │                       │                      │   status=done → 解析                │
   │                       │                      │ ⑫ 写 finding + health_score         │
   │                       │                      │ ⑬ status=success, finished_at       │
   │ ⑭ 列表页轮询 /api/task_status/ 看到 success                     │                │
   │<──────────────────────│                      │                    │                │
```

**关键点**：

- ③ 之后 HTTP 请求**立即返回**，不阻塞浏览器（巡检可能跑几分钟）
- ⑨⑪ 轮询是**可重入的 qcluster task**（每次执行完若未结束就再排一个），不是长驻线程 —— worker 被杀不丢任务
- ⑨ 轮询有**最大轮次**（默认 120 次 × 5s = 10 分钟），超了标 `failed` 并写明原因

### 2.4 明确的边界（不做什么）

| 不做 | 原因 |
|---|---|
| 巡检 → Archery 工单自动联动 | 决策 C |
| iframe 嵌 RaccoonX 监控大屏 | 决策 A |
| RaccoonX Web UI 的用户入口 / SSO | 决策 A（对用户不可见）|
| nginx 反代 `/raccoonx/` | 决策 A 的直接收益 —— 没有用户入口就不需要反代面 |
| 数据源映射表 + 同步脚本 | 触发 payload 是直连凭据，不需要 |
| 巡检结果的自动执行（自动改库）| 巡检是只读诊断；任何变更走 Archery 现有工单流程 |
| 云端 LLM / AI 诊断 | 8/19 数据出境教训 |

---

## 3. 后端设计

### 3.1 目录结构

```
sql/extensions/sql_inspect/
├── __init__.py
├── apps.py                          # SqlInspectConfig
├── models.py                        # 3 张表
├── urls.py                          # app_name = "sql_inspect"
├── views.py                         # 页面视图 + AJAX 端点
├── admin.py                         # admin 后台
├── tasks.py                         # django-q2 异步 + 轮询 + schedule
├── migrations/
│   ├── __init__.py
│   ├── 0001_initial.py              # task + finding
│   └── 0002_inspect_schedule.py     # schedule
├── services/
│   ├── __init__.py
│   ├── raccoonx_client.py           # REST 客户端
│   ├── credentials.py               # 凭据解密 + 真实端口探测
│   ├── result_parser.py             # 原始 JSON → finding
│   ├── health_score.py              # 健康分口径
│   └── notify.py                    # 钉钉通知
├── templates/sql_inspect/
│   ├── task_list.html               # Phase 1
│   ├── task_detail.html             # Phase 1
│   ├── _start_modal.html            # Phase 1（一键巡检弹窗）
│   ├── schedule_list.html           # Phase 2
│   └── dashboard.html               # Phase 2（趋势看板）
└── management/commands/
    └── check_inspect_service.py     # 只读体检工具（巡检链路自检）
```

### 3.2 配置项

**约定**：全部走 `env()`，不硬编码；凭据类走 `SysConfig()` 加密存储（`common/config.py`）。

```python
## CUSTOM-MODIFIED: RaccoonX 数据库巡检 二次开发 —— 接入配置 @ 2026-10-28 @ mavis
## 关联设计: docs/designs/2026-10-28_raccoonx-integration-design-v2.md §3.2
## 默认 False: 本功能依赖外部 RaccoonX 服务, 没装就开会导致菜单可见但一点就报错
CUSTOM_SQL_INSPECT_ENABLED = env("CUSTOM_SQL_INSPECT_ENABLED", default=False)
if CUSTOM_SQL_INSPECT_ENABLED:
    INSTALLED_APPS += ("sql.extensions.sql_inspect.apps.SqlInspectConfig",)

## RaccoonX 服务地址 (只走本机回环, 不对外暴露)
RACCOONX_API_URL = env("RACCOONX_API_URL", default="http://127.0.0.1:5003")
## API Key: 优先读 SysConfig('raccoonx_api_key'), 为空时回退到这个 env
RACCOONX_API_KEY = env("RACCOONX_API_KEY", default="")
## 单次 HTTP 超时(秒)
CUSTOM_SQL_INSPECT_TIMEOUT = env("CUSTOM_SQL_INSPECT_TIMEOUT", default=30)
## 轮询间隔(秒)
CUSTOM_SQL_INSPECT_POLL_INTERVAL = env("CUSTOM_SQL_INSPECT_POLL_INTERVAL", default=5)
## 最大轮询次数 (5s * 120 = 10 分钟)
CUSTOM_SQL_INSPECT_MAX_POLL = env("CUSTOM_SQL_INSPECT_MAX_POLL", default=120)
```

> ⚠️ **踩坑提示（8/21 踩过的）**：`env()` 第二个位置参数是 **cast 不是 default** —— 必须用关键字
> `env("X", default=...)`，否则 `'bool' object is not callable` 启动崩溃。

**SysConfig 兜底链**（`services/raccoonx_client.py`）：

```python
def _get_api_key() -> str:
    """API Key 取值链: SysConfig(加密存) -> env -> 空
    关联 8/18 教训: 配置项用 SysConfig().set() 写, 自动加密, 不要 SQL UPDATE 明文
    """
    try:
        from common.config import SysConfig
        v = SysConfig().get("raccoonx_api_key")
        if v:
            return v
    except Exception:
        pass
    return getattr(settings, "RACCOONX_API_KEY", "") or ""
```

**🔶 待实测回填**：`raccoonx_api_url` 是否需要指向非回环地址、API Key 从 RaccoonX 哪个界面取。

### 3.3 数据模型（3 张表）

#### ER

```
┌────────────────────────────┐          ┌────────────────────────────┐
│  ext_inspect_task          │   1:N   │  ext_inspect_finding       │
├────────────────────────────┤─────────>├────────────────────────────┤
│ 🔑 id                      │          │ 🔑 id                      │
│ → instance_id (FK)         │          │ → task_id (FK)             │
│ db_name                    │          │ level (high/medium/low)    │
│ raccoonx_task_id           │          │ category                   │
│ status                     │          │ title                      │
│ health_score               │          │ description                │
│ risk_high/medium/low       │          │ suggested_sql              │
│ report_url                 │          │ affected_object            │
│ raw_result (JSON)          │          │ affected_rows              │
│ duration_seconds           │          │ extra (JSON)               │
│ error_message              │          │ created_at                 │
│ created_by (FK User)       │          └────────────────────────────┘
│ created_at / finished_at   │
└────────────────────────────┘
          ▲
          │ M2M
┌─────────┴──────────────────┐
│  ext_inspect_schedule       │
├────────────────────────────┤
│ 🔑 id                       │
│ name                        │
│ ↔ instances (M2M)           │
│ cron_expression             │
│ enabled                     │
│ notify_high_risk            │
│ notify_daily_report         │
│ last_run_at / last_run_task │
│ created_by (FK User)        │
│ created_at                  │
└────────────────────────────┘
```

#### 3.3.1 `ext_inspect_task`

```python
class InspectTask(models.Model):
    """巡检任务（一次巡检 = 一条记录）"""

    STATUS_CHOICES = [
        ("queued", "排期中"),
        ("running", "巡检中"),
        ("success", "已完成"),
        ("failed", "失败"),
        ("cancelled", "已取消"),
    ]

    id = models.AutoField(primary_key=True)
    instance = models.ForeignKey(Instance, on_delete=models.CASCADE, verbose_name="实例")
    db_name = models.CharField("数据库", max_length=64, default="", blank=True)
    # 🔶 巡检章节/模板: 字段名待 Phase 0 实测, 先留不暴露 UI
    inspect_section = models.CharField("巡检章节", max_length=64, default="", blank=True)

    # RaccoonX 端
    raccoonx_task_id = models.CharField("RaccoonX 任务ID", max_length=64, default="", blank=True)
    report_url = models.CharField("报告链接", max_length=512, default="", blank=True)

    # 结果
    status = models.CharField("状态", max_length=16, choices=STATUS_CHOICES, default="queued")
    health_score = models.IntegerField("健康分", null=True, blank=True)
    risk_high = models.IntegerField("高风险数", default=0)
    risk_medium = models.IntegerField("中风险数", default=0)
    risk_low = models.IntegerField("低风险数", default=0)
    duration_seconds = models.IntegerField("耗时(秒)", null=True, blank=True)
    error_message = models.TextField("失败原因", default="", blank=True)
    ## 原始返回整存: 上游契约变更时可离线重解析, 不用重跑巡检
    raw_result = models.JSONField("原始结果", default=dict, blank=True)

    # 元数据
    created_by = models.ForeignKey(User, on_delete=models.PROTECT, verbose_name="创建人")
    created_at = models.DateTimeField("创建时间", auto_now_add=True)
    finished_at = models.DateTimeField("完成时间", null=True, blank=True)

    class Meta:
        db_table = "ext_inspect_task"
        verbose_name = "巡检任务"
        verbose_name_plural = verbose_name
        indexes = [
            models.Index(fields=["instance", "db_name", "-created_at"], name="idx_inspect_task_inst"),
            models.Index(fields=["status", "-created_at"], name="idx_inspect_task_status"),
            models.Index(fields=["-created_at"], name="idx_inspect_task_created"),
        ]
```

**设计说明**：

| 字段 | 为什么这么设计 |
|---|---|
| `db_name` 允许空 | 🔶 待实测 —— 如果 RaccoonX 只支持整实例巡检，库这一维就是空的；**不要因为"必须有库名"而卡住触发** |
| `raw_result` JSONField | **关键设计**：上游契约会变（已实测过 3 个版本迭代）。整存原始返回 → 契约升级时**离线重解析**即可，不用重跑巡检（重跑要几十分钟） |
| `report_url` 存但不给用户 | 免登录链接是无鉴权公开面（§1.3 #6），只存 URL，DBA 在 admin 里按需取 |
| `created_by` 用 `PROTECT` | 跟 `ddl_gh_ost` 一致：人走了任务记录不能被级联删掉 |
| `inspect_section` 空字段 | 🔶 Phase 0 回填。先占位，**不暴露 UI**，避免臆造"深度三档" |

#### 3.3.2 `ext_inspect_finding`

```python
class InspectFinding(models.Model):
    """巡检风险条目（一条 finding = 一个可复制的问题）"""

    LEVEL_CHOICES = [("high", "高"), ("medium", "中"), ("low", "低")]

    id = models.AutoField(primary_key=True)
    task = models.ForeignKey(InspectTask, on_delete=models.CASCADE,
                             related_name="findings", verbose_name="巡检任务")
    level = models.CharField("级别", max_length=8, choices=LEVEL_CHOICES, default="low")
    category = models.CharField("类别", max_length=64, default="", blank=True)
    title = models.CharField("标题", max_length=256, default="", blank=True)
    description = models.TextField("详情", default="", blank=True)
    ## 建议 SQL: 决策 C 后这是**唯一落地通道**, 字段必须能装下完整 DDL
    suggested_sql = models.TextField("建议 SQL", default="", blank=True)
    ## 受影响对象: 如 "hly_accesscard.accesscard_black_detail.create_time"
    affected_object = models.CharField("受影响对象", max_length=256, default="", blank=True)
    affected_rows = models.BigIntegerField("影响行数", null=True, blank=True)
    extra = models.JSONField("原始字段", default=dict, blank=True)

    class Meta:
        db_table = "ext_inspect_finding"
        verbose_name = "巡检风险条目"
        verbose_name_plural = verbose_name
        indexes = [
            models.Index(fields=["task", "level"], name="idx_inspect_finding_task"),
            models.Index(fields=["category"], name="idx_inspect_finding_cat"),
        ]
```

> ⚠️ **唯一约束的教训（来自 DBA-bug 51）**：**不要**给明细表加 `(task, category, title)` 唯一约束。
> 一个巡检任务里同一条规则命中多张表是**合法场景**（RaccoonX 一次巡检整个库，
> "缺索引"规则会命中 N 张表 → N 条 title 相同、category 相同的 finding）。
> 加约束会让第二个 create 抛 `IntegrityError` 把整个事务回滚 → 引入比原 bug 更严重的新 bug。
> DBA-bug 51 的教训是"**docstring 里的唯一约束防重可能是空头支票**" —— 这里反过来：**不该加的别加**。

#### 3.3.3 `ext_inspect_schedule`

```python
class InspectSchedule(models.Model):
    """定时巡检配置（Phase 2）"""

    id = models.AutoField(primary_key=True)
    name = models.CharField("名称", max_length=128)
    instances = models.ManyToManyField(Instance, verbose_name="实例")
    db_names = models.CharField("数据库(逗号分隔, 空=全部)", max_length=1024, default="", blank=True)
    cron_expression = models.CharField("cron 表达式", max_length=64, default="0 3 * * *")
    notify_high_risk = models.BooleanField("高风险通知", default=True)
    notify_daily_report = models.BooleanField("日报通知", default=True)
    enabled = models.BooleanField("启用", default=True)
    last_run_at = models.DateTimeField("最近执行", null=True, blank=True)
    last_run_task = models.ForeignKey(InspectTask, null=True, blank=True,
                                      on_delete=models.SET_NULL, verbose_name="最近任务")
    created_by = models.ForeignKey(User, on_delete=models.PROTECT, verbose_name="创建人")
    created_at = models.DateTimeField("创建时间", auto_now_add=True)

    class Meta:
        db_table = "ext_inspect_schedule"
        verbose_name = "定时巡检"
        verbose_name_plural = verbose_name
```

> `db_names` 用逗号分隔字符串而不是 M2M —— 巡检库清单是配置性质的，且 🔶 待实测"一次能不能巡多个库"，
> 用字符串便于在 Phase 0 结论出来后灵活调整（真要 M2M 再改也不迟）。

#### 3.3.4 Migration 计划

| Migration | 内容 | 110 prod 兼容性 |
|---|---|---|
| `0001_initial.py` | `ext_inspect_task` + `ext_inspect_finding` | `JSONField` 需 MySQL ≥ 5.7.8 ✅（110 prod 是 5.7.44）· index 名前缀 16 字符内 ✅ |
| `0002_inspect_schedule.py` | `ext_inspect_schedule` | M2M 中间表 ✅ |

**110 prod 上线前必做**：在 5.7 实例上演练 `migrate`（跟 ddl_gh_ost 8/18 演练同套路）。

### 3.4 RaccoonX 客户端

```python
# sql/extensions/sql_inspect/services/raccoonx_client.py
"""
RaccoonX REST 客户端.

## 契约说明 (2026-10-28)
本文件的 payload / 字段名依据官方 README (v26.10.x) 编写, **尚未实测**。
Phase 0 (docs/plans/2026-10-28-raccoonx-phase0-runbook.md §7) 实测后回填。
回填时只改 FIELD_ALIASES 和 payload 构造, 不要改调用方。

## 契约容错原则
上游 API 漂移是常态 (实测过 3 个版本迭代)。客户端**不许因为字段缺失而崩**:
- 取值一律走 _pick(data, *keys) —— 多候选字段名, 第一个命中就用
- 拿不到就降级为 None / 空, 由上层决定是标 failed 还是记 0
- 原始返回整存到 task.raw_result, 便于离线重解析
"""

import logging
import time

import requests
from django.conf import settings

logger = logging.getLogger("default")

# 🔶 待实测回填: 字段名候选 (第一个命中即用)
FIELD_ALIASES = {
    "task_id": ("task_id", "id", "data.task_id"),
    "status": ("status", "state", "data.status"),
    "findings": ("findings", "items", "results", "data.findings"),
    "severity": ("severity", "level", "risk_level"),
    "category": ("category", "rule_type", "type", "module"),
    "title": ("title", "name", "rule_name"),
    "description": ("description", "detail", "content", "message"),
    "suggested_sql": ("suggested_sql", "suggestion", "sql", "fix_sql", "recommendation"),
    "affected_object": ("affected_object", "object", "table_name", "target"),
    "affected_rows": ("affected_rows", "rows", "row_count"),
    "report_url": ("report_url", "share_url", "share", "report"),
    "health_score": ("health_score", "score", "health"),
}


class RaccoonXError(Exception):
    """RaccoonX 调用失败。区分类型, 便于上层决定重试还是直接 failed。"""
    def __init__(self, message, *, status=None, retryable=False):
        super().__init__(message)
        self.status = status
        self.retryable = retryable


def _pick(data, *keys):
    """按候选字段名依次取值, 支持 'a.b' 嵌套路径。取不到返回 None。"""
    if not isinstance(data, dict):
        return None
    for key in keys:
        cur = data
        ok = True
        for part in key.split("."):
            if isinstance(cur, dict) and part in cur:
                cur = cur[part]
            else:
                ok = False
                break
        if ok and cur is not None:
            return cur
    return None


class RaccoonXClient:
    """RaccoonX REST API 客户端 (4 个核心端点 + 1 个分享链接)"""

    def __init__(self, base_url=None, api_key=None, timeout=None):
        self.base_url = (base_url or getattr(settings, "RACCOONX_API_URL", "")
                         or "http://127.0.0.1:5003").rstrip("/")
        self.api_key = api_key or _get_api_key()
        self.timeout = timeout or getattr(settings, "CUSTOM_SQL_INSPECT_TIMEOUT", 30)

    def _request(self, method, path, *, json_body=None, retries=2):
        headers = {"X-API-Key": self.api_key, "Content-Type": "application/json"}
        url = "%s%s" % (self.base_url, path)
        last_exc = None
        for attempt in range(retries + 1):
            try:
                resp = requests.request(method, url, headers=headers, json=json_body,
                                        timeout=self.timeout)
            except requests.RequestException as exc:
                last_exc = RaccoonXError("连接 RaccoonX 失败: %s" % exc, retryable=True)
                time.sleep(1 + attempt)
                continue
            if resp.status_code == 401:
                raise RaccoonXError("RaccoonX API Key 无效 (401)", status=401)
            if resp.status_code >= 500:
                last_exc = RaccoonXError("RaccoonX 5xx: %s" % resp.status_code,
                                        status=resp.status_code, retryable=True)
                time.sleep(1 + attempt)
                continue
            if resp.status_code >= 400:
                raise RaccoonXError("RaccoonX 4xx %s: %s" % (resp.status_code, resp.text[:500]),
                                    status=resp.status_code)
            try:
                return resp.json() if resp.text else {}
            except ValueError:
                return {"_raw_text": resp.text[:2000]}

        raise last_exc or RaccoonXError("RaccoonX 调用失败")

    # ---------- 4 个核心端点 ----------

    def health(self):
        """GET /api/v1/health —— 体检用, 不带任何凭据"""
        return self._request("GET", "/api/v1/health", retries=0)

    def trigger_inspect(self, creds, db_name="", section="", mode="async"):
        """POST /api/v1/inspect —— 触发巡检

        🔶 待实测: payload 字段名以官方 README 为准 (直连凭据, 非 datasource_id)。
        真实结构待 Phase 0 §7 实测回填 —— 回填时**只改这个方法**。
        """
        body = {
            "db_type": "mysql",
            "host": creds["host"],
            "port": creds["port"],
            "user": creds["user"],
            "password": creds["password"],
            "mode": mode,
        }
        if db_name:
            body["db_name"] = db_name          # 🔶 字段名待实测
        if section:
            body["section"] = section          # 🔶 字段名待实测
        return self._request("POST", "/api/v1/inspect", json_body=body)

    def get_task(self, raccoonx_task_id):
        """GET /api/v1/inspect/{task_id} —— 查任务状态 + 结果"""
        return self._request("GET", "/api/v1/inspect/%s" % raccoonx_task_id)

    def list_tasks(self, limit=50):
        """GET /api/v1/inspects —— 近期任务列表 (看板/排障用)"""
        return self._request("GET", "/api/v1/inspects?limit=%d" % limit)
```

**🔶 待实测回填点清单**（Phase 0 §7 出结论后逐条填）：

| # | 待实测 | 回填位置 |
|---|---|---|
| 1 | 触发 payload 的真实字段名（`db_name`? `database`? `schema`?）| `trigger_inspect()` |
| 2 | 异步模式下返回的 task id 字段名 | `FIELD_ALIASES["task_id"]` |
| 3 | 任务状态枚举值（`running`/`success`/`failed`? 还是 `pending`/`done`?）| `result_parser.is_terminal()` |
| 4 | findings 数组在响应里的路径 | `FIELD_ALIASES["findings"]` |
| 5 | severity 的真实取值（`high`/`HIGH`/`critical`?）| `result_parser.normalize_level()` |
| 6 | 建议 SQL 的字段名 | `FIELD_ALIASES["suggested_sql"]` |
| 7 | 报告分享链接的字段名 | `FIELD_ALIASES["report_url"]` |
| 8 | 有没有健康分 | `services/health_score.py` 走"自算"分支还是"直取"分支 |

### 3.5 凭据解密与传递

```python
# sql/extensions/sql_inspect/services/credentials.py
"""
从 Archery Instance 解出连接凭据, 交给 RaccoonX.

## 8/21 设计稿写错了的地方
8/21 用的是 `AESDecryptor().decrypt(instance.password)` —— **错的**。
`sql/models.py::Instance` 用的是 django-mirage-field 的 `EncryptedCharField`,
正确入口是 `PasswordMixin.get_username_password()`。

## 8/31 踩过的坑: 端口转发
110 prod 有 6 个 instance 配的是 6446 端口 (SSH 隧道 / 端口转发),
MySQL 真实 listen 的是 3306。gh-ost 1.1.10 严格检查 @@port == connection port, 不一致直接 FATAL。
RaccoonX 走 pymysql 大概率没这么严, 但**我们探测真实端口再传, 避免它自己踩坑**。
探测逻辑复用 ddl_gh_ost/services/db.py 的思路, 探测失败 fallback 用 instance 配置的 port。
"""

import logging
from typing import Optional

import pymysql

logger = logging.getLogger("default")


def _detect_actual_mysql_port(host, port, user, password) -> Optional[int]:
    """探测 MySQL 真实 listen 端口 (短连接 + SELECT @@port)。失败返回 None。"""
    try:
        conn = pymysql.connect(host=host, port=port, user=user, password=password,
                               connect_timeout=3, autocommit=True)
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT @@port")
                row = cur.fetchone()
            if row:
                return int(row[0])
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        logger.warning("探测 MySQL 真实端口失败 %s:%s err=%s", host, port, exc)
    return None


def get_inspect_creds(instance) -> dict:
    """取巡检用凭据。

    Returns: {"host": str, "port": int, "user": str, "password": str}
    """
    user, password = instance.get_username_password()
    host, port = instance.host, instance.port

    actual_port = _detect_actual_mysql_port(host, port, user, password)
    if actual_port and actual_port != port:
        logger.info("instance %s 配置 port=%s 但 MySQL 实际 listen %s, 巡检用真实端口",
                    instance.instance_name, port, actual_port)
        port = actual_port
    elif actual_port is None:
        logger.warning("instance %s 探测真实端口失败, fallback 用配置 port=%s",
                       instance.instance_name, port)

    return {"host": host, "port": port, "user": user, "password": password}
```

**安全约定**：

| 项 | 做法 |
|---|---|
| 密码落盘 | ❌ 绝不。只在内存传给 RaccoonX 客户端，请求结束即释放 |
| 密码进日志 | ❌ 绝不。`logger` 只打 host/port/user，**不打 password** |
| 密码进 `raw_result` | ❌ 绝不。原始返回里若有凭据，解析时过滤 |
| 密码进 `extra` | ❌ 绝不。finding 的 extra 只存业务字段 |
| 内存明文风险 | 跟 gh-ost 现状一致，8/12 已接受；后续可换只读账号 + SSH 跳板 |

### 3.6 异步执行（django-q2）

```python
# sql/extensions/sql_inspect/tasks.py
"""
巡检异步执行。

## 为什么用 django-q2 而不是 threading (偏差 3 的修正)
110 prod 是 gunicorn 多 worker (当前 5 个)。`threading.Thread` 起的后台线程
在 worker 被杀 / 重启 / HUP 时会**连带消失** → 任务永远卡在"巡检中"。

## 轮询为什么设计成"可重入"
不写长循环, 而是: 执行一次轮询 → 若未结束, **再排一个** qcluster task。
这样任何一个 worker 挂掉都不会丢任务 (下一个 task 照样跑),
且天然支持超时兜底 (轮次计数)。
"""

import logging

from django_q.tasks import async_task, schedule

from .models import InspectTask, InspectSchedule
from .services.credentials import get_inspect_creds
from .services.raccoonx_client import RaccoonXClient, RaccoonXError
from .services.result_parser import parse_result

logger = logging.getLogger("default")

TERMINAL_STATUSES = ("success", "failed", "cancelled")
POLL_GROUP = "sql-inspect"


def start_inspect_task(task_id: int, user_id: int = None):
    """HTTP 端点调用: 建 task + 排异步任务, 立即返回"""
    from django.contrib.auth.models import User
    from django.utils import timezone

    user = User.objects.get(pk=user_id) if user_id else None
    task = InspectTask.objects.create(
        instance_id=..., db_name=..., status="queued", created_by=user,
    )
    async_task(
        "sql.extensions.sql_inspect.tasks.run_inspect",
        task.id,
        group=POLL_GROUP,
        timeout=-1,
    )
    return task


def run_inspect(task_id: int):
    """执行一次巡检: 调 RaccoonX 触发 + 落 task_id + 排下一次轮询"""
    from django.utils import timezone

    task = InspectTask.objects.filter(pk=task_id).first()
    if task is None:
        logger.warning("run_inspect: task %s 不存在", task_id)
        return
    if task.status not in ("queued", "running"):
        return

    try:
        creds = get_inspect_creds(task.instance)
        client = RaccoonXClient()
        resp = client.trigger_inspect(creds, db_name=task.db_name)
        rc_id = resp.get("task_id") or resp.get("id")
        if not rc_id:
            raise RaccoonXError("RaccoonX 未返回 task_id: %s" % str(resp)[:300])
        task.raccoonx_task_id = str(rc_id)
        task.status = "running"
        task.save(update_fields=["raccoonx_task_id", "status"])
    except Exception as exc:  # noqa: BLE001
        logger.exception("run_inspect 触发失败 task=%s", task_id)
        task.status = "failed"
        task.error_message = "触发巡检失败: %s" % exc
        task.finished_at = timezone.now()
        task.save(update_fields=["status", "error_message", "finished_at"])
        return

    # 排下一次轮询
    schedule_poll(task.id, 0)


def schedule_poll(task_id: int, poll_count: int = 0):
    """排一次轮询任务"""
    async_task(
        "sql.extensions.sql_inspect.tasks.poll_inspect",
        task_id,
        poll_count,
        group=POLL_GROUP,
        timeout=-1,
    )


def poll_inspect(task_id: int, poll_count: int = 0):
    """轮询一次: 查状态 → 未结束就再排一次; 结束就解析落库"""
    import time
    from django.conf import settings
    from django.utils import timezone

    interval = getattr(settings, "CUSTOM_SQL_INSPECT_POLL_INTERVAL", 5)
    max_poll = getattr(settings, "CUSTOM_SQL_INSPECT_MAX_POLL", 120)

    task = InspectTask.objects.filter(pk=task_id).first()
    if task is None or task.status in TERMINAL_STATUSES:
        return

    time.sleep(interval)

    try:
        client = RaccoonXClient()
        data = client.get_task(task.raccoonx_task_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("poll_inspect 查询失败 task=%s err=%s", task_id, exc)
        if poll_count + 1 >= max_poll:
            task.status = "failed"
            task.error_message = "RaccoonX 轮询超时 (%d 次): %s" % (max_poll, exc)
            task.finished_at = timezone.now()
            task.save(update_fields=["status", "error_message", "finished_at"])
        else:
            schedule_poll(task_id, poll_count + 1)
        return

    rc_status = (data.get("status") or "").lower()
    if rc_status in ("success", "done", "completed", "finished"):
        _finalize(task, data)
    elif rc_status in ("failed", "error", "cancelled"):
        task.status = "failed"
        task.error_message = str(data.get("error") or data.get("message") or "RaccoonX 巡检失败")
        task.finished_at = timezone.now()
        task.save(update_fields=["status", "error_message", "finished_at"])
    else:
        if poll_count + 1 >= max_poll:
            task.status = "failed"
            task.error_message = "RaccoonX 巡检超时 (%d 次 × %ds)" % (max_poll, interval)
            task.finished_at = timezone.now()
            task.save(update_fields=["status", "error_message", "finished_at"])
        else:
            schedule_poll(task_id, poll_count + 1)


def _finalize(task, data):
    """终态: 解析结果落库"""
    from django.utils import timezone
    try:
        parse_result(task, data)
        task.status = "success"
    except Exception as exc:  # noqa: BLE001
        logger.exception("解析巡检结果失败 task=%s", task.id)
        task.status = "failed"
        task.error_message = "解析结果失败: %s" % exc
    task.finished_at = timezone.now()
    task.save()
```

> ⚠️ **DBA-bug 51 的教训在这里适用**：本文件里的 `save()` 全部用 `update_fields=` 显式限定字段，
> 避免"改一个无关字段也触发整条业务流"那类问题。轮询链路虽然目前没有 post_save 钩子，
> 但**现在限定好，将来加钩子时不会踩坑**。

### 3.7 结果解析 + 健康分

```python
# sql/extensions/sql_inspect/services/result_parser.py
"""
RaccoonX 原始返回 → Archery finding 列表.

🔶 字段名以 FIELD_ALIASES 多候选兜底, 真实契约待 Phase 0 实测回填.
"""

import logging

from .raccoonx_client import FIELD_ALIASES, _pick

logger = logging.getLogger("default")

LEVEL_ALIASES = {
    "critical": "high", "error": "high", "fatal": "high", "high": "high", "严重": "high",
    "warn": "medium", "warning": "medium", "middle": "medium", "medium": "medium", "中": "medium",
    "info": "low", "low": "low", "notice": "low", "提示": "low", "低": "low",
}

# 绝不能进 extra 的敏感 key (防止上游把凭据回吐)
SENSITIVE_KEYS = {"password", "passwd", "pwd", "secret", "token", "api_key", "apikey"}


def normalize_level(raw) -> str:
    """severity 归一化成 high/medium/low"""
    if raw is None:
        return "low"
    return LEVEL_ALIASES.get(str(raw).strip().lower(), "low")


def _sanitize(obj):
    """递归剔除敏感 key"""
    if isinstance(obj, dict):
        return {k: _sanitize(v) for k, v in obj.items()
                if k.lower() not in SENSITIVE_KEYS}
    if isinstance(obj, list):
        return [_sanitize(v) for v in obj]
    return obj


def parse_result(task, data):
    """把 RaccoonX 返回解析成 finding + 统计, 落库"""
    from ..models import InspectFinding
    from .health_score import compute_health_score

    # 原始整存 (已脱敏) —— 契约升级时可离线重解析
    task.raw_result = _sanitize(data)

    raw_findings = _pick(data, *FIELD_ALIASES["findings"]) or []
    if not isinstance(raw_findings, list):
        raw_findings = []

    # 幂等: 重解析时先清掉旧 finding, 避免重复
    task.findings.all().delete()

    high = medium = low = 0
    for item in raw_findings:
        if not isinstance(item, dict):
            continue
        level = normalize_level(_pick(item, *FIELD_ALIASES["severity"]))
        title = str(_pick(item, *FIELD_ALIASES["title"]) or "")[:256]
        desc = str(_pick(item, *FIELD_ALIASES["description"]) or "")
        sql = str(_pick(item, *FIELD_ALIASES["suggested_sql"]) or "")
        obj = str(_pick(item, *FIELD_ALIASES["affected_object"]) or "")[:256]
        rows = _pick(item, *FIELD_ALIASES["affected_rows"])
        try:
            rows = int(rows) if rows is not None else None
        except (TypeError, ValueError):
            rows = None

        InspectFinding.objects.create(
            task=task, level=level, category=str(_pick(item, *FIELD_ALIASES["category"]) or "")[:64],
            title=title, description=desc, suggested_sql=sql,
            affected_object=obj, affected_rows=rows, extra=_sanitize(item),
        )
        if level == "high":
            high += 1
        elif level == "medium":
            medium += 1
        else:
            low += 1

    task.risk_high, task.risk_medium, task.risk_low = high, medium, low

    # 健康分: 上游有就用上游的, 没有就自算
    upstream_score = _pick(data, *FIELD_ALIASES["health_score"])
    if isinstance(upstream_score, (int, float)):
        task.health_score = max(0, min(100, int(upstream_score)))
    else:
        task.health_score = compute_health_score(high, medium, low)

    report = _pick(data, *FIELD_ALIASES["report_url"])
    if report:
        task.report_url = str(report)[:512]

    task.save(update_fields=["raw_result", "risk_high", "risk_medium", "risk_low",
                              "health_score", "report_url"])
```

```python
# sql/extensions/sql_inspect/services/health_score.py
"""
健康分口径 (Archery 侧自算分支).

## 为什么要有自算分支
官方 README 全文**没提过健康分** —— 上游很可能没有这个输出。
口径由我们自己定, 好处是: DBA 说了算, 不受上游改算法影响。

## 口径 (2026-10-28 定版)
    penalty = high * 8 + medium * 3 + low * 1
    score   = max(0, 100 - penalty)

解读:
  - 0 个问题            → 100 分
  - 1 个高风险         → 92 分
  - 5 高 + 5 中 + 10 低 → 100 - (40+15+10) = 35 分
  - high 的权重是中风险 2.67 倍, 体现"高风险优先"

口径变更必须写 changelog, 不许静默改 —— 看板的历史趋势依赖口径稳定。
"""


def compute_health_score(high: int, medium: int, low: int) -> int:
    penalty = (high or 0) * 8 + (medium or 0) * 3 + (low or 0) * 1
    return max(0, 100 - penalty)
```

### 3.8 权限与实例隔离

**4 个 perm**（Django admin 自动注册，**0 业务代码**）：

| Perm | 用途 | 默认谁有 |
|---|---|---|
| `sql_inspect.view_inspecttask` | 看菜单 + 列表 + 详情 | DBA 手动勾 |
| `sql_inspect.add_inspecttask` | 一键巡检（发起）| DBA 手动勾 |
| `sql_inspect.change_inspecttask` | 取消 / 重跑 / 定时配置 | 仅 DBA + admin |
| `sql_inspect.delete_inspecttask` | 删除历史任务 | 仅 DBA + admin |

**实例隔离**（跟 gh-ost 任务管理完全一致）：

```python
def _is_inspect_admin(user):
    """DBA / DBA组长 / superuser 走全量, 其他按 instance 权限过滤"""
    if user.is_superuser:
        return True
    return user.groups.filter(name__in=("DBA", "DBA组长")).exists()


def visible_instances(user):
    """返回当前用户可见的 Instance queryset"""
    qs = Instance.objects.all()
    if _is_inspect_admin(user):
        return qs
    return qs.filter(id__in=user.instancepermission_set.values_list("instance_id"))
```

**菜单挂载**（`common/templates/base.html`，跟 `ddl_sync` 同款守卫）：

```django
{# CUSTOM-MODIFIED: RaccoonX 数据库巡检 菜单 @ 2026-10-28 @ mavis #}
{# 关联设计: docs/designs/2026-10-28_raccoonx-integration-design-v2.md §3.8 #}
{# 分配: DBA 在 admin 后台 /admin/auth/group/<id>/change/ 勾选 "Can view inspect task" #}
{% if user.is_superuser or perms.sql_inspect.view_inspecttask %}
    <li>
        <a href="#"><i class="fa fa-heartbeat fa-fw"></i> 数据库巡检<span class="fa arrow"></span></a>
        <ul class="nav nav-second-level collapse">
            <li><a href="{% url 'sql_inspect:task_list' %}"><i class="fa fa-list fa-fw"></i> 巡检任务</a></li>
            <li><a href="{% url 'sql_inspect:schedule_list' %}"><i class="fa fa-clock-o fa-fw"></i> 定时配置</a></li>
            <li><a href="{% url 'sql_inspect:dashboard' %}"><i class="fa fa-dashboard fa-fw"></i> 趋势看板</a></li>
        </ul>
    </li>
{% endif %}
```

> ⚠️ **模板注释必须单行** —— Django 的 `{# ... #}` **只支持单行**，多行会整段当正文输出，
> 页面直接显示 `{# ... #}` 源码。仓库里已有扫描脚本 `scripts/check_multiline_tpl_comments.py`，提交前跑一遍。

### 3.9 URL 路由

```python
# sql/extensions/sql_inspect/urls.py
from django.urls import path
from . import views

app_name = "sql_inspect"

urlpatterns = [
    # Phase 1 页面
    path("task_list/", views.task_list, name="task_list"),
    path("detail/<int:task_id>/", views.task_detail, name="task_detail"),
    # Phase 2 页面
    path("schedule/", views.schedule_list, name="schedule_list"),
    path("dashboard/", views.dashboard, name="dashboard"),
    # AJAX 端点
    path("api/start/", views.api_start, name="api_start"),
    path("api/task_status/<int:task_id>/", views.api_task_status, name="api_task_status"),
    path("api/copy_sql/<int:task_id>/<int:finding_id>/", views.api_copy_sql, name="api_copy_sql"),
    path("api/cancel/<int:task_id>/", views.api_cancel, name="api_cancel"),
    path("api/rerun/<int:task_id>/", views.api_rerun, name="api_rerun"),
]
```

```python
# archery/urls.py (新增段)
## CUSTOM-MODIFIED: RaccoonX 数据库巡检 二次开发 —— 接入 URL 路由 @ 2026-10-28 @ mavis
## 关联设计: docs/designs/2026-10-28_raccoonx-integration-design-v2.md §3.9
if getattr(settings, "CUSTOM_SQL_INSPECT_ENABLED", False):  # pragma: no cover
    urlpatterns += [
        path("sql_inspect/", include(("sql.extensions.sql_inspect.urls", "sql_inspect"),
                                     namespace="sql_inspect")),
    ]
```

**AJAX 端点契约**（前端用，统一 `{"status": 0/1, "msg": "...", "data": {...}}`）：

| 端点 | 方法 | 入参 | 出参 | perm |
|---|---|---|---|---|
| `api/start/` | POST | `instance_id`, `db_name` | `{task_id}` | add |
| `api/task_status/<id>/` | GET | — | `{status, health_score, risk_high, risk_medium, risk_low, progress_hint}` | view |
| `api/copy_sql/<task_id>/<finding_id>/` | GET | — | `{suggested_sql, title, category, level, affected_object}` | view |
| `api/cancel/<id>/` | POST | — | `{ok}` | change |
| `api/rerun/<id>/` | POST | — | `{task_id}` | add |

> `api/copy_sql` 的设计意图：**前端不要把 SQL 直接塞进 HTML**（转义/XSS 风险 + 复制不完整）。
> 前端点"复制"→ AJAX 拿原文 → 写进剪贴板 → 同时填充可编辑文本区。

### 3.10 admin 后台

```python
# sql/extensions/sql_inspect/admin.py
from django.contrib import admin
from django.utils.html import format_html
from .models import InspectTask, InspectFinding, InspectSchedule


@admin.register(InspectTask)
class InspectTaskAdmin(admin.ModelAdmin):
    list_display = ("id", "instance", "db_name", "status_badge", "health_score",
                    "risk_summary", "created_by", "created_at", "finished_at")
    list_filter = ("status", "instance", "-created_at")
    search_fields = ("id", "db_name", "raccoonx_task_id", "created_by__display")
    raw_id_fields = ("instance", "created_by")
    readonly_fields = ("raccoonx_task_id", "status", "health_score", "risk_high",
                       "risk_medium", "risk_low", "duration_seconds", "raw_result",
                       "error_message", "created_at", "finished_at")
    date_hierarchy = "created_at"
    ordering = ("-id",)

    def status_badge(self, obj):
        color = {"queued": "#E6A23C", "running": "#409EFF", "success": "#67C23A",
                 "failed": "#F56C6C", "cancelled": "#909399"}.get(obj.status, "#909399")
        return format_html('<span style="background:{};color:#fff;padding:2px 8px;'
                           'border-radius:4px;font-size:12px;">{}</span>',
                           color, obj.get_status_display())
    status_badge.short_description = "状态"


@admin.register(InspectFinding)
class InspectFindingAdmin(admin.ModelAdmin):
    list_display = ("id", "task", "level", "category", "title", "affected_object")
    list_filter = ("level", "category")
    search_fields = ("title", "description", "affected_object", "suggested_sql")
    raw_id_fields = ("task",)


@admin.register(InspectSchedule)
class InspectScheduleAdmin(admin.ModelAdmin):
    list_display = ("id", "name", "cron_expression", "enabled", "last_run_at", "created_by")
    list_filter = ("enabled",)
    filter_horizontal = ("instances",)
    raw_id_fields = ("created_by", "last_run_task")
```

**只读体检工具**（跟 `scripts/check_audit_flow_perms.py` 同款思路，常驻可跑）：

```bash
cd /opt/archery/prod && venv/bin/python manage.py shell < scripts/check_inspect_service.py
```

输出：RaccoonX 服务可达性 / API Key 有效性 / 实例凭据可解密率 / 最近任务状态分布 / 卡在 running 的僵尸任务。

### 3.11 通知（Phase 2）

复用 `sql/extensions/dingtalk_oa/` 的 driver：

```python
# services/notify.py
def notify_high_risk(task):
    """高风险立即推钉钉"""
    highs = task.findings.filter(level="high")
    if not highs:
        return
    lines = [f"🔴 巡检高风险 · {task.instance.instance_name}/{task.db_name or '全实例'}"]
    for f in highs[:10]:
        lines.append(f"  - {f.title}  [{f.affected_object}]")
    # 复用 dingtalk_oa driver 发送, 失败只记日志不阻断
```

---

## 4. 前端设计

### 4.1 技术选型（**为什么不引 Vue/Element UI**）

| 方案 | 结论 | 理由 |
|---|---|---|
| **Django template + 手写 CSS + 原生 JS** | ✅ **采用** | 跟 `ddl_gh_ost` / `ddl_sync` 4 个 extension 完全同构；`{% extends 'base.html' %}` 直接继承登录态/侧边栏/权限上下文；无构建步骤，发版即改即生效 |
| Vue + Element UI | ❌ 不采用 | 项目主前端是 Vue2+Element UI，但 **extension 层从来没这么做过**。在 extension 里引 Vue 要额外处理构建产物、静态资源挂载、CDN 不可用（内网）的 Element UI 资源 —— 成本高、收益低 |
| iframe 嵌 RaccoonX | ❌ 不采用 | 决策 A |
| CDN 引 Element UI | ❌ 绝对不用 | 内网环境引 CDN 会垮版（本项目 HTML 交付物已固化为"零外网依赖 + 本地系统字体栈"）|

**图表**：`common/static/echarts/echarts.min.js` **本地已存在** → 趋势看板直接 `{% static 'echarts/echarts.min.js' %}` 引用，零外网。

### 4.2 页面清单与信息架构

| # | 页面 | 路由 | Phase | perm | 角色 |
|---|---|---|---|---|---|
| P1 | 巡检任务列表 | `sql_inspect:task_list` | 1 | view | 全部 |
| P2 | 巡检详情 | `sql_inspect:task_detail` | 1 | view | 全部 |
| P3 | 一键巡检弹窗 | `sql_inspect:api_start` (POST) | 1 | add | 全部 |
| P4 | 定时配置 | `sql_inspect:schedule_list` | 2 | change | DBA |
| P5 | 趋势看板 | `sql_inspect:dashboard` | 2 | view | 全部（DBA 看全量）|

### 4.3 P1 巡检任务列表

```
数据库巡检                                          [+ 一键巡检]      ← add perm 才显示
┌────────────┬────────────┬───────────┬──────────┬──────────────────────────┐
│ 实例       │ 库         │ 状态      │ 健康分   │ 风险  │ 操作                     │
├────────────┼────────────┼───────────┼──────────┼──────────────────────────┤
│ 业务库     │ hly_card   │ ● 已完成  │   62     │ 3高5中 │ 详情  复制SQL  重跑     │
│ 业务库     │ hly_log    │ ● 巡检中  │    -     │   -   │ 详情  取消              │
│ 业务库     │ (全实例)   │ ● 失败    │    -     │   -   │ 详情  重跑  错误原因    │
└────────────┴────────────┴───────────┴──────────┴──────────────────────────┘
筛选: [实例▼] [状态▼] [时间范围▼] [关键词🔍]        每页 20 条  ‹ 1 2 3 ›
```

**实现要点**：

| 项 | 做法 |
|---|---|
| 统计卡 | 顶部 4 张小卡：总任务 / 巡检中 / 高风险库数 / 平均健康分（跟 `ddl_gh_ost/task_list.html` 同款）|
| 列表 | Django `Paginator`（`?page=`），**不是** 前端分页 |
| 筛选 | GET 参数驱动（`?instance=&status=&q=&days=`），跟 `ddl_sync/pair_list.html` 一致 |
| 状态刷新 | 有 running 任务时，前端每 5s 调 `api/task_status/<id>/`，**只刷状态列**，不整页 reload |
| 轮询上限 | 连续 5 分钟仍 running → 停止轮询，提示"请刷新页面" |
| 权限 | 非 DBA 的实例列表由 `visible_instances(user)` 过滤 |

### 4.4 P2 巡检详情页（**决策 C 的核心落地页**）

```
业务库 / hly_card  ·  健康分 62  ·  巡检时间 2026-10-28 19:00  ·  耗时 42s
RaccoonX 任务: rcnx_a1b2c3  ·  [重新巡检]

┌── 高风险 (3) ──────────────────────────────────────────────────┐
│ ● 缺失索引 · hly_card.accesscard_black_detail.create_time       │
│   影响: 预估全表扫描 4,973,120 行                                │
│   规则: MySQL-Index-002   级别: high                            │
│   ┌──────────────────────────────────────────────────────────┐   │
│   │ CREATE INDEX idx_bd_create_time                          │   │
│   │   ON accesscard_black_detail (create_time);              │   │
│   └──────────────────────────────────────────────────────────┘   │
│   [📋 一键复制]  [✏️ 编辑]     提工单请到「SQL 上线」→ 库表变更  │   ← 决策 C
└──────────────────────────────────────────────────────────────────┘
┌── 中风险 (5) ──────────────────────────────────────────────────┐
│ ● 字符集不统一 · hly_card.accesscard_log ...                     │
│   [📋 一键复制]  [✏️ 编辑]                                      │
└──────────────────────────────────────────────────────────────────┘
┌── 低风险 (2) ──────────────────────────────────────────────────┐
└──────────────────────────────────────────────────────────────────┘

[下载完整报告（Word）]  ← 仅 DBA 可见, 免登录链接不外链
```

#### 复制 SQL 交互规格（**本项目唯一的落地通道，必须做扎实**）

| # | 需求 | 规格 |
|---|---|---|
| 1 | **一键复制** | 点「📋 一键复制」→ AJAX 取 `suggested_sql` 原文 → `navigator.clipboard.writeText()`。**必须带 `document.execCommand('copy')` 降级**（内网老 Chrome / http 非 https 场景 clipboard API 不可用）|
| 2 | **复制成功反馈** | 按钮变绿 + 文案变「✓ 已复制」2 秒后还原。**不能只弹 alert**（打断阅读）|
| 3 | **可编辑** | SQL 展示在一个 `<textarea readonly>` 里，点「✏️ 编辑」去掉 readonly。**编辑后能重新复制**（复制的是编辑后的内容）|
| 4 | **保留上下文** | 复制按钮旁边必须能看到：**规则名 + 级别 + 受影响对象**。只复制一段 SQL 而不说依据，贴到工单里没人知道为什么 |
| 5 | **提工单指引** | 固定文案：「提工单请到『SQL 上线』→ 库表变更」。**不做自动联动**（决策 C），但**要给得出下一步在哪** —— 纯复制不给路径，等于把负担全推给用户 |
| 6 | **空 SQL 兜底** | `suggested_sql` 为空时，复制按钮禁用，提示「该条目无修复 SQL，仅供参考」|
| 7 | **多语句** | 一条 finding 含多条 SQL 时，原样复制全部（分号分隔），不擅自截断 |
| 8 | **XSS** | SQL 通过 AJAX 取，**不塞进 innerHTML**。页面展示用 `textContent` 或 `value` 赋值 |

#### finding 卡片字段映射

| 页面元素 | 数据来源 | 缺失时 |
|---|---|---|
| 级别圆点 | `level` | 灰点 + "未知" |
| 标题 | `title` | "（无标题）" |
| 类别 | `category` | 整块隐藏 |
| 描述 | `description` | 整块隐藏 |
| 影响行数 | `affected_rows` | 整块隐藏 |
| 受影响对象 | `affected_object` | 显示 "—" |
| SQL 框 | `suggested_sql` | 显示「无修复 SQL」+ 禁用复制 |
| 规则名 | `extra.get("rule_id")` / `extra.get("rule_name")` | 显示 "—" |

### 4.5 P3 一键巡检弹窗

```
┌─ 一键巡检 ─────────────────────────────────────┐
│ 实例:  [业务库 (172.20.2.9:6446)          ▼]  │
│ 库:    [hly_card / hly_log / (全实例)    ▼]  │
│                                               │
│ 巡检范围说明:                                  │
│   · 仅读取元数据与统计信息, 不修改任何数据      │
│   · 巡检期间会在目标库上执行只读查询          │
│                                               │
│              [取消]      [开始巡检]            │
└───────────────────────────────────────────────┘
```

**实现要点**：

| 项 | 规格 |
|---|---|
| 实例下拉 | 选项来自 `visible_instances(user)`，**后端过滤后再给前端**（不在前端过滤）|
| 库下拉 | 🔶 待实测 —— 能不能指定库取决于 RaccoonX 能力。先按"能指定"做（传 `db_name`），Phase 0 结论出来后调整 |
| 巡检章节 | 🔶 **不做 UI**。8/21 的"模板/深度三档"是臆造概念，本版不画 |
| 提交 | POST `api/start/` → 成功后跳任务列表 + toast「已提交，巡检在后台执行」|
| 防止重复提交 | 同一 instance + db_name 已有 running 任务时，后端拒绝并提示 |
| 进行中的提示 | 弹窗顶部显示「当前有 N 个任务在跑」|

### 4.6 P4 定时配置（Phase 2，仅 DBA）

```
定时巡检配置                                    [+ 新建定时]
┌──────────────┬──────────┬─────────────┬──────────────────────────┐
│ 名称         │ 实例     │ cron        │ 操作                     │
├──────────────┼──────────┼─────────────┼──────────────────────────┤
│ 核心库日检   │ 3 个     │ 0 3 * * *   │ 编辑  删除  立即跑       │
│ 全量周检     │ 全部     │ 0 2 * * 0   │ 编辑  删除  立即跑       │
└──────────────┴──────────┴─────────────┴──────────────────────────┘
```

- 落地方式：`django_q.tasks.schedule(...)`，**schedule 名字 = `sql-inspect-schedule-<id>`**
- 改/删配置时必须 `Schedule.delete(existing)` 再重建（跟 `dingtalk_oa/tasks.py::add_reconcile_schedule` 同款）
- cron 表达式**不做自定义解析器**，直接交给 django-q2（少一个能写错的地方）

### 4.7 P5 趋势看板（Phase 2）

```
数据库巡检 · 趋势总览                     时间范围: [7天▼] [30天▼]

健康分分布:   🟢 优秀(>90) 5   🟡 一般(70-90) 8   🔴 差(<70) 2

Top10 高风险库:
  1. 业务库/hly_card      [3高5中]   62
  2. ...

健康分趋势 (折线, ECharts):
  100 ┤
   80 ┤        ╭─╮
   60 ┤  ╭─────╯ ╰───╮
   40 ┤──╯             ╰──
      └────────────────────
       10-22  10-24  10-26  10-28
```

- 图表：`{% static 'echarts/echarts.min.js' %}`（**本地已有，零外网**）
- 数据来源：`ext_inspect_task` 按天聚合，**Archery 侧算**，不依赖 RaccoonX
- 口径提示：看板底部注明「健康分口径：high×8 + medium×3 + low×1，详见 changelog」

### 4.8 UI 规范

| 项 | 规范 |
|---|---|
| 颜色 | 高 `#F56C6C` / 中 `#E6A23C` / 低 `#909399` / 成功 `#67C23A` / 主色 `#409EFF`（沿用 Element UI 色板，跟 `ddl_gh_ost` 一致）|
| 字体 | 继承 `base.html`，**不自定义字体栈**（本项目已固化"零外网字体依赖"）|
| 类名前缀 | `sqlins-`（如 `.sqlins-list-card`），**不跟 `gh-ost-` / `ddlsync-` 冲突** |
| 表格 | `th` 背景 `#fafafa`、`td` padding `12px 14px`、`border-bottom` `#f0f0f0`（照抄 `ddl_gh_ost/task_list.html`）|
| 响应式 | 筛选器用 flex-wrap，窄屏自动换行 |
| 无障碍 | 状态用色块 + 文字，**不只靠颜色**（色盲友好）|

---

## 5. 部署设计

### 5.1 部署拓扑

```
134 dev (172.20.2.134)                110 prod (172.20.2.110)
──────────────────────────            ──────────────────────────
/opt/archery/prod/                    /dbdata/archery_v114_c9236a0/
  venv (py3.11)                         venv (py3.9)
  gunicorn :9003                        gunicorn :9123 (5 worker)
  qcluster                              qcluster
       │                                    │
/opt/raccoonx/  ← systemd                /opt/raccoonx/  ← systemd
  raccoonx.service:5003                   raccoonx.service:5003
  user=archery                           user=archery
  log=/var/log/raccoonx.log              log=/var/log/raccoonx.log
       │                                    │
   只连 127.0.0.1:5003                    只连 127.0.0.1:5003
   (不互相连, 防火墙隔离)                  (不互相连, 防火墙隔离)
```

> ⚠️ **134 与 110 防火墙隔离，不能依赖 134→110 跳转**。RaccoonX 在两台机器上**各装一份**。

### 5.2 RaccoonX 部署

**目录约定**：

| 路径 | 内容 | 属主 |
|---|---|---|
| `/opt/raccoonx/` | 源码 | `archery:archery` |
| `/opt/raccoonx/venv/` | Python 3.11 venv | `archery:archery` |
| `/opt/raccoonx/data/` | SQLite 数据（巡检记录、报告索引）| `archery:archery` |
| `/opt/raccoonx/reports/` | 生成的 Word/PDF 报告 | `archery:archery` |
| `/var/log/raccoonx.log` | 服务日志 | `archery:archery` |

**部署步骤**（完整命令见 [Phase 0 Runbook §3](../plans/2026-10-28-raccoonx-phase0-runbook.md)）：

```bash
# 1) 拉代码 (tarball 优先, git 1.8.3.1 太老)
curl -fSL --connect-timeout 20 --max-time 600 -o /tmp/raccoonx.tar.gz \
  https://codeload.github.com/fiyo/DBCheck/tar.gz/refs/tags/v26.10.27.1
tar -xzf /tmp/raccoonx.tar.gz -C /opt && mv /opt/DBCheck-v26.10.27.1 /opt/raccoonx

# 2) 独立 venv (不要污染 Archery 的 venv)
/usr/local/bin/python3.11 -m venv /opt/raccoonx/venv
/opt/raccoonx/venv/bin/pip install -U pip setuptools wheel \
  -i https://mirrors.aliyun.com/pypi/simple/ --trusted-host mirrors.aliyun.com

# 3) 依赖 (必须换镜像, pypi 官方源实测极慢)
/opt/raccoonx/venv/bin/pip install -r requirements.txt \
  -i https://mirrors.aliyun.com/pypi/simple/ --trusted-host mirrors.aliyun.com \
  --timeout 120 --retries 5

# 4) 目录权限
mkdir -p /opt/raccoonx/data /opt/raccoonx/reports
chown -R archery:archery /opt/raccoonx
touch /var/log/raccoonx.log && chown archery:archery /var/log/raccoonx.log
```

**systemd unit**（跟 goinception 同套路）：

```ini
[Unit]
Description=RaccoonX (DBCheck) Database Inspection Tool
After=network.target

[Service]
Type=simple
User=archery
Group=archery
WorkingDirectory=/opt/raccoonx
ExecStart=/opt/raccoonx/venv/bin/python /opt/raccoonx/web_ui.py
Environment="PYTHONUNBUFFERED=1"
Environment="PYTHONIOENCODING=utf-8"
Restart=always
RestartSec=5
StandardOutput=append:/var/log/raccoonx.log
StandardError=append:/var/log/raccoonx.log

[Install]
WantedBy=multi-user.target
```

```bash
systemctl daemon-reload && systemctl enable raccoonx && systemctl start raccoonx
sleep 5 && systemctl is-active raccoonx     # 期望: active
curl -sS -m 10 http://127.0.0.1:5003/api/v1/health
```

**首次启动**：Web UI 要交互建管理员（`admin/admin123`）→ **立刻改密码** → 生成 API Key → **AI 全部关掉**。

**🔶 待实测**：RaccoonX 的配置文件位置、API Key 生成入口、章节管理入口、报告落盘路径。

### 5.3 Archery 侧部署

| 步骤 | 命令 | 校验 |
|---|---|---|
| 1. 装代码 | 134 dev 走 git；110 prod 走 **scp**（非 git 仓库）| md5 双向比对 |
| 2. 建表 | `manage.py migrate sql_inspect` | `SHOW TABLES LIKE 'ext_inspect%'` 3 张 |
| 3. 配 env | `CUSTOM_SQL_INSPECT_ENABLED=True` + `RACCOONX_API_URL` + `RACCOONX_API_KEY` | `manage.py shell` 读 `settings` 确认 |
| 4. 配 API Key | `SysConfig().set("raccoonx_api_key", "<key>")` | `SysConfig().get(...)` 回读一致 |
| 5. 授权 | admin 后台给 DBA 组勾 4 个 perm | `_is_inspect_admin` 返回 True |
| 6. 重启 | **gunicorn + qcluster 都要重启** | `systemctl is-active` 两个都 active |

> ⚠️ **异步任务改动必须同时重启 gunicorn 与 qcluster** —— 只重启 gunicorn 的话，
> qcluster 里还是旧代码的 worker，巡检任务会跑到旧逻辑上。

```bash
# 134 dev
systemctl restart archery-prod-gunicorn.service archery-prod-qcluster.service
# 110 prod
systemctl restart archery-v114-gunicorn.service archery-v114-qcluster.service
```

### 5.4 nginx 反代

**本版不需要**（决策 A 的直接收益）—— RaccoonX Web UI 不给用户用，Archery 只走回环地址。

运维临时查看用 SSH 隧道：

```bash
ssh -L 5003:127.0.0.1:5003 root@172.20.2.134
# 浏览器打开 http://127.0.0.1:5003
```

> 如果将来决策改成"要嵌大屏"（决策 A → B），再补 nginx 反代段 + 鉴权方案。
> **现在不写**，避免留一个没人用的公开面。

### 5.5 资源与容量

| 项 | 134 dev | 110 prod | 备注 |
|---|---|---|---|
| RaccoonX 常驻内存 | 🔶 待实测（估 500MB~1GB）| 同 | 巡检时瞬时更高 |
| CPU | 巡检时单核跑满（8 核）| 同 | 建议错峰（凌晨 3 点）|
| 磁盘 | 报告产出，估算 < 1GB/月 | 同 | 需保留策略（建议 90 天）|
| 巡检耗时 | 🔶 待实测（50 万行库估 1~5 分钟）| 可能更慢 | **决定轮询上限设置** |
| Archery 侧开销 | 一次巡检 = 1 次 REST 触发 + N 次轮询 | 同 | 可忽略 |

### 5.6 安全与数据出境

| 项 | 措施 |
|---|---|
| **AI / 云端 LLM** | ❌ **绝不配置**任何云端 LLM / 云知识库 API Key（8/19 数据出境教训）|
| RaccoonX 端口 | 只监听 `127.0.0.1:5003`，**不绑 0.0.0.0**（防火墙上也不放行 5003）|
| 数据库密码 | 只在内存传给 RaccoonX，**不落盘 / 不进日志 / 不进 raw_result** |
| API Key | 存 `SysConfig()`（自动加密），**不进 git 跟踪文件** |
| 报告分享链接 | 免登录 = 无鉴权公开面 → **只存 URL，不在页面给用户** |
| 巡检权限 | 巡检需要目标库的**只读账号** —— 建议 DBA 单独建只读账号给巡检用，不复用有写权限的账号 |
| 写操作 | 巡检链路**全程只读**，不产生任何 DDL/DML |

### 5.7 部署顺序与回滚

```
部署顺序 (134 dev 先, 110 prod 后):
  1. Phase 0 跑通 (装 RaccoonX, 验契约, 判生死线)      ← 阻塞项
  2. 134 dev: migrate + 配 env + 重启双服务
  3. 134 dev: 造测试库 → 真跑一次巡检 → 端到端验证
  4. commit + changelog
  5. 110 prod: 备份 → scp → md5 校验 → migrate → 配 env → 重启双服务
  6. 110 prod: 只读验证 (不真跑, 留证据)

回滚:
  - Archery 侧: CUSTOM_SQL_INSPECT_ENABLED=False → 重启 → 菜单消失 (最省事, 不动表)
  - Archery 侧: migrate sql_inspect zero  (清表, 谨慎)
  - RaccoonX 侧: systemctl stop/disable raccoonx + rm -rf /opt/raccoonx
```

---

## 6. 数据库迁移

| Migration | 表 | 110 prod 兼容检查 |
|---|---|---|
| `0001_initial` | `ext_inspect_task`、`ext_inspect_finding` | `JSONField` → MySQL ≥ 5.7.8 ✅（110 prod 5.7.44）· index 名 ≤ 30 字符 ✅ · `db_name` 无 unique ✅ |
| `0002_inspect_schedule` | `ext_inspect_schedule` + M2M 中间表 | ✅ |

**上线前必做**：

1. 在 5.7 实例上演练 `migrate`（跟 ddl_gh_ost 8/18 演练同套路）
2. `makemigrations --check --dry-run` 确认无遗漏 migration
3. 备份：`mysqldump` 相关表（本版首次上线是空表，备份主要是建表前快照）

---

## 7. 测试方案

### 7.1 单元测试（pytest-django）

| 文件 | 覆盖 | 关键用例 |
|---|---|---|
| `tests/test_sql_inspect_client.py` | 客户端 | `_pick` 多候选命中 / 字段缺失降级不崩 / 401 抛错不重试 / 5xx 重试 / 契约变更后 finding 仍能解析 |
| `tests/test_sql_inspect_parser.py` | 结果解析 | severity 归一化（`critical`/`HIGH`/`严重` → high）/ 空 findings / 敏感字段被剔除 / **同一 category+title 多条 finding 不冲突**（不加唯一约束的回归）|
| `tests/test_sql_inspect_health.py` | 健康分 | 0 问题 = 100 / high 权重 / 超过 100 惩罚时截断为 0 / 上游有分时优先用上游 |
| `tests/test_sql_inspect_views.py` | 视图 + 权限 | 4 个 perm 各自的行为 / 业务 RD 只能看到有 instancepermission 的库 / DBA 看全量 / 未登录 302 |
| `tests/test_sql_inspect_tasks.py` | 异步链路 | 触发失败 → failed / 轮询到终态 → 解析落库 / **轮询超上限 → failed** / **任务已终态时再轮询 → 直接 return**（幂等）|

> 💡 **mock 单测的坑（来自 DBA-bug 49/51）**：
> - mock patch 要跟"控制数据"的 fixture **绑在同一个 fixture 里**，否则 patch 根本没装上
> - 新加 `select_for_update` / 事务块时，全 mock 的旧单测会因为替身对象没有 `pk` 而炸 → 用 `isinstance` 分流，替身走 `nullcontext`
> - **回归测试必须证明"它真能抓住那个 bug"**：把实现临时换回坏版本跑一遍，测试必须变红

### 7.2 E2E（134 dev 真跑）

**这是本项目的验收硬标准 —— dry-run 不算数。**

```
用例 E1: 造表 (50 万行, create_time 无索引) → 触发巡检 → 拿到 finding
用例 E2: finding 里有"建议加索引"类条目 → 复制 SQL 是完整可执行的 DDL
用例 E3: 巡检不修改目标库任何数据 (前后 md5 对比关键表)
用例 E4: 任务状态流转 queued → running → success
用例 E5: RaccoonX 停掉后触发 → task 变 failed + 错误原因可读 (不卡 running)
用例 E6: 巡检超时 → 超时兜底标 failed (改小 MAX_POLL 测)
用例 E7: 业务 RD 账号登录 → 只看到自己有权限的库
用例 E8: 复制 SQL 的前端交互 (剪贴板 + 可编辑 + 保留上下文)
```

**A/B 对照**（证明因果，不是走过场）：

| 场景 | 坏版本 | 好版本 |
|---|---|---|
| 契约容错 | 上游把 `severity` 改成 `risk_level` → 解析崩 / 全丢 | 降级解析，finding 数量不变 |
| 权限隔离 | 去掉 instance 过滤 → 业务 RD 能看到全部库 | 隔离生效 |
| 超时兜底 | 去掉 max_poll → 任务永久卡 running | 超时标 failed |

### 7.3 契约回归（Phase 0 产出）

Phase 0 实测后，把真实响应**存成 fixture**：

```
tests/fixtures/raccoonx/
  ├── health.json
  ├── inspect_trigger_response.json
  ├── inspect_running.json
  ├── inspect_success.json
  ├── inspect_failed.json
  └── inspect_list.json
```

之后每次升级 RaccoonX 版本，**拿真机新响应覆盖 fixture 并跑单测** → 契约漂移在测试里暴露，而不是在生产上暴露。

---

## 8. 发版流程（134 dev → 110 prod）

```
【134 dev】 真跑验证
   ├─ 装 RaccoonX (runbook §3)
   ├─ migrate + 配 env + 重启双服务
   ├─ E2E 真跑 8 个用例
   ├─ 回归: pytest tests/test_sql_inspect_*.py
   └─ 全部通过
        ↓
【本地】 commit (changelog 必须同 commit)
   git commit -m "feat(sql-inspect): ..." -m "CHANGELOG: docs/changelogs/...md"
        ↓
【110 prod】 scp 部署 (非 git 仓库)
   1. 备份: mysqldump + 现有代码目录
   2. scp: code + migrations + changelog (逐个文件, 每个 echo PUSHED/FAILED)
   3. md5 双向比对 (本地 vs 远端)
   4. 远端标记数校验: grep -c 'CUSTOM-MODIFIED' <file>  (确认是新版本)
   5. migrate sql_inspect
   6. 配 env + SysConfig API Key
   7. systemctl restart gunicorn + qcluster
   8. systemctl is-active 两个都要 active
   9. 重启后 0 行新日志 0 traceback
  10. 只读验证: 菜单出现 / 体检工具通过 (不真跑巡检)
```

**部署纪律**（照搬 bug51/52 的实战经验）：

| 纪律 | 原因 |
|---|---|
| scp 与 ssh **分开执行** | 混在一起时 ssh 失败会掩盖 scp 的真实状态 |
| 每个文件 scp 后 `echo PUSHED` / `echo FAILED` | 一次 scp 多个文件时中途断了不知道断在哪 |
| 远端必查 `grep -c '<项目标记>'` | 防止传了旧版本 |
| md5 双向比对 | 防止传输截断 |
| **重启 gunicorn + qcluster 两个** | 只重启 gunicorn → qcluster 跑旧代码 |
| 重启后查日志 | `is-active` 只说明进程活着，不说明没报错 |

---

## 9. 风险登记

| 风险 | 等级 | 应对 | 参照教训 |
|---|---|---|---|
| **巡检给不出"建议加索引"** | 🔴 极高 | Phase 0 按 **A/B/C/D 四结局矩阵**判定，C/D 结局直接停 | 8/19 SQLAdvisor / SOAR 双双"装上但没用" |
| **API 契约与假设不符** | 🔴 高 | 客户端多候选字段名 + 降级不崩 + `raw_result` 整存可离线重解析 | 本设计已修正 3 处（凭据 payload / 健康分 / threading）|
| **Phase 0 未跑就开工** | 🔴 高 | 硬约束写进开工检查表 | 8/19 教训（判定没做就施工）|
| **复制 SQL 交互做成摆设** | 🔴 高 | 决策 C 下它是唯一落地通道 → 8 条规格逐条验收（含降级复制、可编辑、保留上下文）| 8/13 教训（默认权限/默认状态都要最小化）|
| **巡检任务卡在 running** | 🟡 中 | django-q2 可重入轮询 + 轮次上限兜底 + 体检工具查僵尸任务 | 偏差 3（threading 在多 worker 下丢任务）|
| **数据出境（云端 LLM）** | 🔴 高 | 不配任何云端 API Key；部署 checklist 显式检查 | 8/19 教训 |
| **密码进日志 / 进 raw_result** | 🟡 中 | 日志只打 host/port/user；`raw_result` 与 `extra` 递归脱敏 | 8/12 现状一致 |
| **免登录报告链接外泄** | 🟡 中 | 只存 URL 不外链；仅 DBA 在 admin 可见 | 免登录 = 无鉴权 |
| **6446 端口转发导致巡检连不上** | 🟡 中 | 探测 `@@port` 真实端口再传（复用 8/31 gh-ost 修法）| 8/31 gh-ost FATAL 事故 |
| **上游迭代快，API 漂移** | 🟡 中 | 锁版本 + 契约 fixture 回归 + 升级必跑 Phase 0 回归 | 8/18 1.10.0→1.14.0 切换历史 bug |
| **巡检吃满 CPU 影响生产** | 🟡 中 | 定时任务错峰（凌晨 3 点）+ 单任务并发限制 + 巡检用只读账号 | 巡检是全库扫描 |
| **110 prod migration 风险** | 🟡 中 | 3 张表 + 5.7 演练 + 备份 | 8/18 五步必做 |
| **业务 RD 权限乱勾** | ⚪ 低 | 默认最小权限，DBA 手动给 | 8/13 教训 |
| **DBA 误以为"复制 SQL"= 自动执行** | ⚪ 低 | UI 上明确写「提工单请到 SQL 上线」+ 复制后 toast 提示 | 决策 C 的语义边界 |

---

## 10. Phase 0 回填清单（跑完后逐条填进本文档）

| # | 待回填项 | 回填章节 | 阻塞什么 |
|---|---|---|---|
| 1 | 触发 payload 真实字段名 | §3.4 `trigger_inspect()` | 客户端能否工作 |
| 2 | 巡检库粒度（能否指定 db_name）| §4.5 一键巡检弹窗 | 弹窗的库下拉 |
| 3 | 巡检章节/模板的真实概念 | §4.5 | 是否要出章节选择 UI |
| 4 | finding 数组路径 + severity 取值 | §3.4 `FIELD_ALIASES` | 结果解析 |
| 5 | 建议 SQL 字段名 + 内容形态（可执行 DDL 还是文字描述）| §3.7 | **复制 SQL 交互能不能落地** |
| 6 | 健康分是否存在 | §3.7 | 走自算还是直取 |
| 7 | 任务状态枚举 | §3.6 `poll_inspect()` | 终态判定 |
| 8 | 报告链接字段 + 落盘路径 | §3.3 `report_url` | 报告下载入口 |
| 9 | API Key 获取入口 | §3.2 | 部署脚本 |
| 10 | 巡检耗时 / 资源占用 | §5.5 | 轮询上限 / 容量规划 |
| 11 | 定时巡检是否支持（服务端）| §4.6 | 定时是客户端排还是服务端排 |
| 12 | **生死线结论（A/B/C/D）** | 全文 | **整个项目做不做** |

---

## 11. 里程碑与工时

| 阶段 | 内容 | 工时 | 阻塞 |
|---|---|---|---|
| **Phase 0** | 装 RaccoonX + 实测契约 + 生死线判定 | 0.5~1 天 | — |
| **Phase 1-a** | 脚手架 + 3 张表 + 权限 + 菜单 + 路由骨架 | 1 天 | Phase 0 |
| **Phase 1-b** | 客户端 + 凭据 + 结果解析 + 健康分 | 1 天 | Phase 0 |
| **Phase 1-c** | 异步链路（django-q2 触发 + 可重入轮询）| 1 天 | Phase 0 |
| **Phase 1-d** | 3 个页面 + **复制 SQL 交互**（8 条规格）| 1.5 天 | Phase 0 |
| **Phase 1-e** | 单测 + E2E + 134 dev 真跑 | 1 天 | Phase 1-a~d |
| **Phase 2** | 定时配置 + 趋势看板 + 钉钉通知 | 3 天 | Phase 1 |
| **Phase 3** | ~~工单联动~~ | **已砍掉**（决策 C）| — |

**Phase 1 合计 ≈ 4.5~5 天**（比 8/21 的 1 周多 1 天，因为复制 SQL 交互按核心交互做扎实了）

---

## 附录 A · 本设计涉及的文件清单

**新建（13 个）**：

```
sql/extensions/sql_inspect/__init__.py
sql/extensions/sql_inspect/apps.py
sql/extensions/sql_inspect/models.py
sql/extensions/sql_inspect/urls.py
sql/extensions/sql_inspect/views.py
sql/extensions/sql_inspect/admin.py
sql/extensions/sql_inspect/tasks.py
sql/extensions/sql_inspect/migrations/0001_initial.py
sql/extensions/sql_inspect/migrations/0002_inspect_schedule.py
sql/extensions/sql_inspect/services/{raccoonx_client,credentials,result_parser,health_score,notify}.py
sql/extensions/sql_inspect/templates/sql_inspect/{task_list,task_detail,_start_modal,schedule_list,dashboard}.html
tests/test_sql_inspect_{client,parser,health,views,tasks}.py
```

**修改（4 个，均带 `## CUSTOM-MODIFIED:` 标记）**：

| 文件 | 改动 |
|---|---|
| `archery/settings.py` | 加 `CUSTOM_SQL_INSPECT_ENABLED` 等 6 个配置 + `INSTALLED_APPS` 注册 |
| `archery/urls.py` | 加 `sql_inspect/` 路由 include |
| `common/templates/base.html` | 加「数据库巡检」菜单块（`{% if perms %}` 守卫）|

**外部部署（不在 git 内）**：

```
/opt/raccoonx/                      # RaccoonX 源码 + venv
/etc/systemd/system/raccoonx.service # systemd unit
/var/log/raccoonx.log                # 日志
```

---

## 附录 B · 与 8/21 设计稿的差异对照（速查）

| 维度 | 8/21 (v1) | 本版 (v2) | 原因 |
|---|---|---|---|
| 表数量 | 4 张 | **3 张** | 触发 payload 是直连凭据，不需要映射表 |
| 数据源同步脚本 | 有 | **删** | 同上 |
| 异步机制 | `threading.Thread` | **django-q2 可重入轮询** | 多 worker 下线程会丢任务 |
| 凭据解密 | `AESDecryptor().decrypt()` | **`instance.get_username_password()`** | v1 写错了，`Instance` 用的是 mirage-field + PasswordMixin |
| MySQL 端口 | 直接用 instance 配置 | **先探测 `@@port` 真实端口** | 110 prod 有 6446 端口转发的 cluster |
| 巡检模板/深度三档 | 有 | **不做** | RaccoonX 实际是"巡检章节管理"，概念不对齐 |
| 健康分 | 假设上游有 | **无则自算**（high×8 + medium×3 + low×1）| README 全文没提健康分 |
| 工单联动 | Phase 3 规划中 | **已砍掉** | 决策 C |
| 复制 SQL | 附赠按钮 | **核心交互，8 条规格** | 决策 C 后是唯一落地通道 |
| nginx 反代 | 有 `/raccoonx/` 段 | **不写** | 决策 A，无用户入口 |
| 报告分享链接 | 直接给用户 | **只存不给** | 免登录 = 无鉴权公开面 |
| 原始返回 | 不存 | **`raw_result` 整存** | 契约升级时可离线重解析，不用重跑巡检 |
| 唯一约束 | — | **明确不加**（明细表）| 同 category+title 多条是合法场景，加约束会整事务回滚 |
| 生死线 | 一问 | **A/B/C/D 四结局矩阵** | 库级巡检 vs 单条 SQL 优化器是两种产品形态 |

---

## 关联

- **实施规划**：[2026-10-28-raccoonx-integration-plan.md](../plans/2026-10-28-raccoonx-integration-plan.md) · [HTML 版](../plans/2026-10-28-raccoonx-integration-plan.html)
- **Phase 0 Runbook**：[2026-10-28-raccoonx-phase0-runbook.md](../plans/2026-10-28-raccoonx-phase0-runbook.md)
- **决策 changelog**：[2026-10-28_raccoonx-integration-decisions.md](../changelogs/2026-10-28_raccoonx-integration-decisions.md)
- **被取代的 v1 设计稿**：[2026-08-21_raccoonx-integration-design.md](./2026-08-21_raccoonx-integration-design.md)
- **8/19 业务痛点原文**：[2026-08-19_110prod-soar-install.md](../changelogs/2026-08-19_110prod-soar-install.md)
- **项目规范**：[customization.md](../customization.md) · [troubleshooting.md](../troubleshooting.md)
