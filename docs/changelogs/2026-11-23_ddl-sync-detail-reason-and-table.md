# 源工单详情页的跨库同步块 —— 跳过原因被吞 / wf#None / 文案不准 / 表名「未识别」

> **日期**：2026-11-23
> **发现场景**：业务方在生产工单 #5113 详情页看到「共触发 4 个镜像工单」，但 4 条全是
>   `wf#None () → /`、状态「跳过 (白名单不含/黑名单含, 不生成镜像工单)」、表「(未识别)」
> **影响面**：**所有源工单详情页的跨库同步块**（19 个 MySQL 库对 + 2 个 Doris 库对，
>   生产已有 58 条 DdlSyncHistory 记录会命中）
> **性质**：**纯展示层缺陷**，不产生错数据、不影响同步判定（白/黑名单判定逻辑一行未动）

## 1. 现象

生产工单 #5113 详情页（`/detail/5113/`）的「📡 DDL 跨库同步 - 已配置」块：

```
本工单已配置跨库同步, 共触发 4 个镜像工单:
  • 镜像工单 wf#None () → /   · 状态 跳过 (白名单不含/黑名单含, 不生成镜像工单) · 表 (未识别)
  • 镜像工单 wf#None () → /   · 状态 跳过 (白名单不含/黑名单含, 不生成镜像工单) · 表 (未识别)
  • 镜像工单 wf#None () → /   · 状态 跳过 (白名单不含/黑名单含, 不生成镜像工单) · 表 (未识别)
  • 镜像工单 wf#None () → /   · 状态 跳过 (白名单不含/黑名单含, 不生成镜像工单) · 表 (未识别)
```

DBA 看到的是 4 条「不认识的东西」，既不知道**为什么**跳过，也不知道涉及**哪张表**。

### 1.1 先澄清：这不是 E6 修复失效

#5113 的原始 SQL 是 **4 条 UPDATE**（不是 DELETE、不是 ALTER）：

```sql
-- 审批编号：202611201826000392487,程阳提交的数据调用、优化;领导好！……望领导审批为感！
update accesscard_cardaccount set vehicle_id = 561629019049623555 where id = 1867106456340332559;
update accesscard_obuinfo      set vehicle_id = 561629019049623555 where id = 1867106456340398095;
update accesscard_cardaccount set vehicle_id = 1417944875378737160 where id = 1867065181704683535;
update accesscard_obuinfo      set vehicle_id = 1417944875378737160 where id = 1867065181704749071;
```

Doris 放行矩阵只放行 `ADD COLUMN` + `DELETE`（Phase 1 设计时定的），
**UPDATE 一律 skipped 是符合设计的**。

且这 4 条 history（id=55~58）的 `created_at = 2026-11-23 11:01:11`，
在 E6 修复上线（10:52 重启）**之后** —— 说明这 4 条就是新代码产生的，
新代码对这段 SQL 拆出 4 条语句、kind 全是 `other`，与生产 4 条 history 完全对上。

⇒ **E6 修复是生效的**，本截图暴露的是**另一个层面的缺陷（展示层）**。

## 2. 根因（4 处）

### 2.1 D1 —— 跳过的**真实原因被吞掉**（最严重，误导 DBA）

`sql/templates/detail.html` 渲染状态用的是：

```django
{{ h.get_sync_status_display }}
```

这是 `DdlSyncHistory.SYNC_STATUS_CHOICES` 的**固定中文描述**：
「跳过 (白名单不含/黑名单含, 不生成镜像工单)」。

而这条记录的真实原因在 `h.error_message` 里
（`Doris 侧只同步 ADD COLUMN 与 DELETE, 该语句已跳过`）—— **模板压根没渲染 error_message**。

⇒ DBA 看到「白名单不含/黑名单含」会去查白名单，
但真实原因**根本没走到名单那一步**（这次压根没到）。

### 2.2 D2 —— `wf#None () → /`

`DdlSyncHistory.target_workflow` 是 `on_delete=SET_NULL` 的 FK，
**skipped / failed 时就是 None**（没生成镜像工单）。

模板无条件渲染：

```django
wf#{{ h.target_workflow_id }} ({{ h.target_workflow.workflow_name }})
→ <code>{{ h.target_workflow.instance.instance_name }} / {{ h.target_workflow.db_name }}</code>
```

- `{{ h.target_workflow_id }}` 为 None → 渲染成字符串 **"None"** → `wf#None`
- `{{ h.target_workflow.workflow_name }}` 在 None 时**静默渲染成空串** → `()`
- 同理 `instance.instance_name` → 空 → 目标位置只剩 `/`

### 2.3 D3 —— 「共触发 N 个镜像工单」与事实不符

N 取的是 `{{ ddl_sync_as_source|length }}` = **history 记录条数**，
不是镜像工单数。#5113 这 4 条全是 skipped、`target_workflow` 全是 None，
**实际镜像工单数 = 0**，页面却说「共触发 4 个镜像工单」。

### 2.4 D4 —— 表名显示「(未识别)」

Doris 分支的 `_extract_doris_statements()` 只对 `ADD COLUMN` / `DELETE` 提取表名，
`UPDATE` / `DROP` / `INSERT` 等一律 `table=""` → history 落库 `"(未识别)"`。

`CREATE INDEX` 之前已经被补过表名（见 `2026-09-17` 的处理，注释里写着
「记成 "(未识别)" 等于没线索」），但 `UPDATE` 这类**没补**。

⇒ #5113 这 4 条明明涉及 2 张明确的表
（`accesscard_cardaccount` / `accesscard_obuinfo`），
而且这两张**都在 pair=22 的 144 张白名单里**、Doris 对应表也都存在，
页面却显示「(未识别)」。

## 3. 修法

### 3.1 D1 —— 渲染真实原因

模板在状态标签后追加 `h.error_message`（有才显示），红色标注。

### 3.2 D2 —— 按 target_workflow 有无分支渲染

```django
{% if h.target_workflow_id %}
    镜像工单 <a ...>wf#{{ h.target_workflow_id }} (...)</a> → <code>实例 / 库</code>
{% else %}
    <span class="text-muted">未生成镜像工单</span>
{% endif %}
```

### 3.3 D3 —— 文案改准 + 状态徽标按实际情况

- 文案：`共 N 条同步判定, 其中 M 条已生成镜像工单`
  （N = history 条数，M = `target_workflow_id` 非空的条数，**由 view 统计后传进 context**）
- 徽标：`联动中` → 全部跳过时改成 `已判定`，alert 由 `warning` 降为 `info`

### 3.4 D4 —— 补表名（两处，共用一套判据）

1. **写时补**（源头）：`_extract_doris_statements()` 的「其它语句」分支，
   对 `UPDATE` / `DROP TABLE` / `INSERT|REPLACE INTO` / `CREATE TABLE` 也提取表名。
   ⚠ **只影响审计展示，不影响同步判定**：这类语句 `supported=False`，
   `_should_sync` 根本不会被调用，白/黑名单判定逻辑一行未动。
2. **渲染时兜底**（历史数据）：历史 history 行的 `table_name` 已经是 `"(未识别)"`，
   存量不改库；view 渲染前用 `h.ddl_text` 在**内存里**重新解析补上
   （补在渲染前的内存里，历史数据不用刷库 —— 跟 E3 审计日志 schema 归一化同一套路）。

解析函数 `_extract_statement_table(statement, loose=False)` 放在
`sync_trigger.py`，**写时用锚定匹配（loose=False）、渲染时用行首搜索（loose=True）**：
历史脏数据里注释被劈坏后中文说明会粘在语句前面（锚定匹配不上），
行首搜索能捞回来。**同一套 regex、两种应用方式，不另写第二份规则。**

## 4. 影响面

- **只改展示层**：`sql/templates/detail.html`（模板）+ `sql/views.py`（context 统计与兜底）
  + `sql/extensions/ddl_sync/services/sync_trigger.py`（补表名，不改判定）
- **同步判定零变化**：白/黑名单判定、`_should_sync`、Doris 放行矩阵全部不动
- **历史数据零改动**：只补内存里的展示值，**不 UPDATE 任何一行 history**
- **既有 history 记录**：生产现有 58 条，其中表名为「(未识别)」的会被渲染时兜底补上

## 5. 验证

### 5.1 单测（134 dev）

新增 `tests/test_ddl_sync_detail_reason_and_table.py`（17 项），全过：

| 用例 | 覆盖 |
|---|---|
| `test_extract_table_from_update` | ★ UPDATE 表名解析 |
| `test_extract_table_from_update_with_schema` | 带 schema / 反引号 |
| `test_extract_table_from_drop` | DROP TABLE 表名解析 |
| `test_extract_table_from_insert` | INSERT / REPLACE INTO 表名解析 |
| `test_extract_table_from_create` | CREATE TABLE 表名解析 |
| `test_extract_table_returns_empty_for_unknown` | 认不出就返空 |
| `test_loose_mode_recovers_table_from_dirty_history` | ★ loose 模式能从历史脏数据捞回表名 |
| `test_doris_branch_now_fills_table_for_update` | ★ 生产 wf#5113 的 4 条 UPDATE 表名全解析出来 |
| `test_doris_branch_update_still_not_supported` | ★ 同步判定零变化（仍 unsupported） |
| `test_doris_branch_delete_and_add_column_unchanged` | DELETE / ADD COLUMN 行为不变 |
| `test_doris_branch_alter_still_fills_table` | ALTER 表名提取没被改坏 |
| `test_mysql_route_alter_extraction_unchanged` | MySQL 路线一行未动 |
| `test_template_renders_real_reason` | ★ D1：模板必须渲染 error_message |
| `test_template_branches_on_target_workflow` | ★ D2：必须按 target_workflow 有无分支 |
| `test_template_counts_mirror_workflows_separately` | ★ D3：文案区分两种计数 |
| `test_template_has_no_wf_none_literal` | ★ 模板里不许留 `wf#None` 字面量（见 §5.4 踩坑） |
| `test_view_provides_mirror_count_and_table_fallback` | view 要给计数 + 做渲染前兜底 |

### 5.2 134 dev 端到端真跑（25/25）

脚本 `scripts/_doris_p2_e8_drill.py`。造**真实**源工单 + `SqlWorkflowContent` +
`WorkflowAudit` + `DdlSyncHistory`，用 Django test client 打**真实路由** `/detail/<id>/`，
断言**渲染出来的 HTML**。

**场景 A —— 4 条全 skipped（生产 wf#5113 的形态，`target_workflow=None`）**

渲染结果：

```
📡 DDL 跨库同步 - 已配置   [已判定]
本工单已配置跨库同步, 共 4 条同步判定, 其中 0 条已生成镜像工单:
  • 未生成镜像工单 · 状态 [跳过 (...)]
      · 原因 Doris 侧只同步 ADD COLUMN 与 DELETE, 该语句已跳过
      · 表 accesscard_x
  • ... (共 4 条)
```

| 断言 | 结果 |
|---|---|
| 详情页 HTTP 200 | ✅ |
| 渲染出真实跳过原因（D1） | ✅ |
| 整页不再出现 `wf#None`（D2） | ✅ |
| 显示「未生成镜像工单」（D2） | ✅ |
| 文案是「条同步判定」+「条已生成镜像工单」（D3） | ✅ |
| 旧的错误文案「共触发 N 个镜像工单」已消失（D3） | ✅ |
| 徽标是「已判定」而不是「联动中」（D3） | ✅ |
| 表名不再显示「(未识别)」，是真实表名（D4） | ✅ |
| 计数正确 —— 4 条判定 / 0 条镜像工单 | ✅ |

**场景 B —— 1 条 syncing（有镜像工单）**

```
📡 DDL 跨库同步 - 已配置   [联动中]
本工单已配置跨库同步, 共 2 条同步判定, 其中 1 条已生成镜像工单:
  • 未生成镜像工单 · 状态 [跳过 (...)] · 原因 Doris 侧只同步 ... · 表 accesscard_obuinfo
  • 镜像工单 wf#10154 ([镜像] ...) → doris / ods · 状态 [同步中 (...)] · 表 accesscard_cardaccount
```

| 断言 | 结果 |
|---|---|
| 有镜像工单时显示 `wf#` 链接 | ✅ |
| 显示目标实例 / 库 | ✅ |
| 整页不再出现 `wf#None` | ✅ |
| 计数正确 —— 2 条判定 / 1 条镜像工单 | ✅ |
| 徽标是「联动中」 | ✅ |
| 跳过那条也显示真实原因 + 「未生成镜像工单」 | ✅ |
| 历史「(未识别)」行被渲染前兜底补成真实表名 | ✅ |

**同步判定零变化**（S3）：UPDATE 仍 `unsupported`、跳过原因不变、`kind` 仍是 `other`。

**清理**：演练工单 / content / audit / history / 库对全清干净 ——
history 16 → 16，工单 128 → 128。

### 5.3 回归（134 dev）

- **ddl_sync 相关全量**：**161 passed**（原 144 + 新增 17）
- **全仓**：见 §5.5

### 5.4 实战踩坑 —— HTML 注释会原样输出到页面

修 D2 时在模板里加了一行注释：

```django
<!-- 2) target_workflow 为 None 时不渲染 'wf#None () -> /' -->
```

**HTML 注释会原样进渲染结果** —— 于是渲染出来的页面里出现了 4 处 `wf#None`
（标题、页头、模板注释、JS 变量），
断言「整页不再出现 `wf#None`」反而**被自己的注释绊住**，
第一次演练报 2 个 FAIL（假阴性）。

定位办法：把 `wf#None` 在整页 HTML 里的出现位置逐个打出来看上下文
（`scripts/_e8_probe_wf_none.py`），一眼就能看出是注释和工单名，不是渲染逻辑。

修法：注释改写成不含该字面量；并补一条单测
`test_template_has_no_wf_none_literal` 锁住 —— **HTML 注释不是隐形的**，
写注释时别把断言要查的字符串原样写进去。

### 5.5 全仓回归（134 dev）

- **611 passed / 7 failed / 11 deselected**（`--deselect tests/test_sql_inspect_tasks.py`）
- 7 个 failed 全在 `tests/test_dingtalk_oa_integration.py` 与 `tests/test_dingtalk_person_notifier.py`，
  报错是 `ext_group_dingtalk_auditor` 外键 1452 —— **钉钉 OA 线既有测试夹具 bug**，
  与本次改动无关，与 E6 基线记录的完全同款 7 条
- 数字对账：E6 基线 594 + 本次新增 17 = **611**，完全吻合

## 6. 关联文件

- `sql/templates/detail.html` —— 4 处展示修
- `sql/views.py` —— `ddl_sync_mirror_count` 统计 + 渲染前表名兜底
- `sql/extensions/ddl_sync/services/sync_trigger.py` —— `_extract_statement_table` + 写时补表名
- `tests/test_ddl_sync_detail_reason_and_table.py` —— 新增单测（17 项）
- `scripts/_doris_p2_e8_drill.py` —— 134 dev 端到端真跑演练（真实页面渲染）
- `scripts/_e8_probe_wf_none.py` —— 定位 `wf#None` 出现位置的探针
- `scripts/_patch_e8_detail.py` —— 补丁脚本（二进制精确替换 + 命中数断言 + 编译校验）
- `docs/changelogs/2026-11-23_ddl-sync-doris-comment-semicolon.md` —— E6（漏识别 DELETE）修复
