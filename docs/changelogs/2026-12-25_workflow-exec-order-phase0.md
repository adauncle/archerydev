# 上线工单顺序（上线批次）—— Phase 0 数据模型与骨架

- 日期：2026-12-25
- 类型：功能开发（Phase 0，新增独立 Django app）
- 关联设计：`docs/designs/2026-12-18_workflow-exec-order-design.md` §3 / §4.4 / §13
- 关联规划：`docs/designs/2026-12-18_workflow-exec-order-dev-plan.md` §2
- 架构图：`docs/designs/2026-12-18_workflow-exec-order-diagram.html`（本阶段同步更新）
- 验证环境：**134 dev**（唯一真跑场地）；**110 prod 零变更**

---

## 1. 本阶段交付什么

| # | 交付 | 落位 |
|---|------|------|
| 0.1 | app 骨架 | `sql/extensions/release_batch/{__init__.py,apps.py}` |
| 0.2 | 三张表 | `sql/extensions/release_batch/models.py` |
| 0.3 | 批次状态**实时派生**（不落库） | 同上 `derive_status()` |
| 0.4 | 迁移 | `sql/extensions/release_batch/migrations/0001_initial.py` |
| 0.5 | admin 注册 | `sql/extensions/release_batch/admin.py` |
| 0.6 | 不变式落进模型 | `models.py`（唯一约束 / 锁定判定 / 前置成员 / bypass 校验） |
| 0.7 | **卡点全局开关**（生产救火通道） | `archery/settings.py`：`CUSTOM_RELEASE_BATCH_GATE_ENABLED`（默认 on） |
| 0.8 | 单测 | `tests/test_release_batch_models.py` |

## 2. 数据模型

### 2.1 `ReleaseBatch`（上线批次）

| 字段 | 说明 |
|------|------|
| `name` / `demand_url` / `remark` | 批次名（建议"日期 + 功能名"）/ 上线单链接 / 备注 |
| `group_id` | **主组**，决定批次默认可见范围（批次可跨组收工单） |
| `policy` | 卡点强度：`strict`（默认）/ `permissive` / `warn` |
| `created_by` / `created_by_display` / `create_time` / `finish_time` | 归属与时间 |
| `is_aborted` / `abort_reason` / `abort_time` | **人工中止**标志（见 §3.1 的说明） |

**不设 `status` 列** —— 批次状态由成员工单的工单状态实时派生（`derive_status()`）。

### 2.2 `ReleaseBatchItem`（批次成员）

| 字段 | 说明 |
|------|------|
| `batch` | FK → `ReleaseBatch`（CASCADE） |
| `workflow` | FK → `sql.SqlWorkflow`（CASCADE，**unique** ⇒ 一个工单最多属于一个批次） |
| `seq` | 顺序号 1..N（**不建唯一约束** —— 靠"整段重排"保证连续，见 §3.2） |
| `bypass` / `bypass_reason` | 插队豁免；`bypass=True` 时**原因必填**（模型层校验） |
| `note` | 该工单在批次里的说明（如"第 2 步：建表"） |
| `create_time` / `update_time` | |

### 2.3 `ReleaseBatchLog`（操作留痕）

`batch` / `operation_type`（create · add_item · remove_item · reorder · bypass · unbatch · abort · policy_change）
/ `operation_info` / `before_seq` / `after_seq` / `operator` / `operator_display` / `create_time`。

## 3. 关键设计决定

### 3.1 `aborted` 用标志位表达，不混进派生状态

设计稿 §3.4 说批次状态"由成员工单状态实时派生、不设 status 字段"，
但 `aborted`（批次被人为中止）**不是派生值**，是人工事件。
⇒ 用独立的 `is_aborted` 标志位 + `abort_reason` / `abort_time` 表达，
派生时 `aborted` 优先级最高。避免把"派生态"与"人工态"塞进同一个字段（状态存两处必然打架）。

状态优先级（`derive_status()`）：`aborted` → `executing`（有成员 executing/queuing）→
`exception`（有成员 exception/abort）→ `finished`（全部 finish）→ `pending`。

### 3.2 `seq` 不建唯一约束

设计稿 §5.2 明确"不做单点改 seq（会撞唯一约束），一律整段重排" ——
若建了 `(batch, seq)` 唯一约束，整段重写在事务中途就会撞约束。
⇒ `seq` 只加普通索引，**连续性靠整段重排这条约定保证**，并由 Phase 2 的 reorder + 单测守住。

### 3.3 app 常驻，卡点靠开关

`sql/extensions/release_batch` **无条件**进 `INSTALLED_APPS`（设计稿 §3.1）——
表结构随 app 走，分期上线时不用反复改 `INSTALLED_APPS`；
**卡点**本身由 `CUSTOM_RELEASE_BATCH_GATE_ENABLED` 控制（默认 on）。

### 3.4 卡点全局开关（生产救火通道）

`CUSTOM_RELEASE_BATCH_GATE_ENABLED`（默认 **on**）：置 `off` 时 `check_gate` 一律放行，
卡点整体旁路，其它功能不受影响。卡点上线后若误拦了正常工单，
改 `.env` 这一项 + 重启 gunicorn 与 qcluster 即可放开 —— **不改代码、不发版**。
切换动作写 Audit 日志；Phase 4 发布时该取值写进发布记录，救火路径进 runbook。

## 4. 不变式落点（设计稿 §3.5）

| # | 不变式 | 落点 |
|---|--------|------|
| 1 | 一个工单最多属于一个批次 | `workflow` 字段 `unique=True`（DB 级） |
| 2 | 同批次内 `seq` 连续 1..N、无重复 | 不建唯一约束（§3.2），靠整段重排 + Phase 2 单测 |
| 3 | 已 executing/finish/exception 的成员顺序锁定 | `ReleaseBatchItem.is_locked()`（Phase 2 的 reorder 调用它） |
| 4 | `bypass=True` 必须填原因 | `ReleaseBatchItem.save()` 校验，缺原因抛 `ValidationError` |
| 5 | 卡点判定只看同批次内 `seq` 更小的成员 | `ReleaseBatchItem.predecessors()`（Phase 1 的 `check_gate` 直接用） |

## 5. 验证（134 dev 实跑结果）

| 项 | 结果 |
|----|------|
| 迁移 | `release_batch.0001_initial` **OK**；三张表 `release_batch` / `release_batch_item` / `release_batch_log` 建好 |
| 新增单测 | **17 passed**（`tests/test_release_batch_models.py`） |
| 全量回归 | 慢查 202 + 新增 17 = **219 passed** |
| `manage.py check` | `System check identified no issues` |
| dev 服务重启 | `archery-prod-gunicorn` / `archery-prod-qcluster` 均 **active**；`/login/` 200、`/admin/` 与慢查页 302（未登录跳转，正常）；日志无 traceback |
| 端到端往返 | 建批次 → 写留痕 → 派生状态（pending → aborted）→ 删除，**零残留** |
| 110 prod | **零变更**（Phase 4 才发布） |

## 6. 过程中撞到的问题（两条，都已处理）

### 6.1 `sql` app 的**既有迁移漂移**（本次不动它）

第一次跑 `makemigrations` 时，Django 顺带为 **`sql` app** 生成了一个迁移：

```
sql/migrations/0009_alter_permission_options_sqlexportworkflow_group_id_and_more.py
  + Add field group_id to sqlexportworkflow
  + Add field group_name to sqlexportworkflow
```

⇒ 直接 `migrate` 报 `Duplicate column name 'group_id'`。
根因：**不是本次改动引起的** —— `sqlexportworkflow.group_id/group_name` 这些列
早由 `sql/extensions/sqlexport/migrate_perm_2026_10_*.py` 手工脚本入库，
但对应的迁移状态**从未记录**，所以 `sql` app 的模型状态与迁移历史一直对不上（10 月起就存在）。

**处理**（本次范围外的东西不动）：

1. **不提交** `sql/0009` —— 它属于上游 app 的 schema 变更，不属本功能；
2. 把本功能迁移的依赖**手工钉到既有的** `('sql', '0008_v0_slowquery_analyzer_perm')`
   （`SqlWorkflow` 早在 0008 之前就存在，依赖它完全正确）；
3. dev 上移除自动生成的 `sql/0009`（不让它挡着 `migrate`）。

⚠️ **遗留**：漂移本身还在 —— 以后任何人在 dev 跑 `makemigrations` 仍会看到它。
这属于 `sql` app 的历史账，**Phase 4 发布 prod 前要单独处理**
（prod 库若同样是手工加过列，prod 侧保持仓库里没有 `sql/0009` 即可；
若 prod 没有这些列，则要先补一个真实的迁移）。

### 6.2 `FK(unique=True)` 的 Django 警告（W342）

`ReleaseBatchItem.workflow` 写成 `ForeignKey(unique=True)` 时 Django 提示
"Setting unique=True on a ForeignKey has the same effect as using a OneToOneField"。
⇒ 直接改成 `OneToOneField`（**DB 结构完全一致**，就是"FK + 唯一约束"），
语义也更贴设计稿的不变式 1（"一个工单最多属于一个批次"），警告消失。

## 7. 边界

- 本阶段**只有数据模型**，没有卡点、没有页面、没有路由 —— 卡点与看板在 Phase 1；
- `seq` 的"整段重排"实现在 Phase 2（`services/reorder.py`），本阶段只把不变量与校验位准备好；
- 批次功能默认**不可见**（无路由、无菜单），不会影响现有工单流程；
- `sql` app 的既有迁移漂移**不在本次范围内**，但 Phase 4 发布前必须处理（见 §6.1）。
