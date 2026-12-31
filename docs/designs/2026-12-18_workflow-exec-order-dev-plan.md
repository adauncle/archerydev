# 上线工单顺序（上线批次）· 开发规划

> **状态**：Phase 0 + Phase 1 + Phase 2 + Phase 3 + **Phase 4** + Phase 5 + Phase 6 + Phase 7 **全部落地**（数据模型 / strict 卡点 / 只读看板 / **加成员·移除成员·调序·插队豁免·留痕·通知** / **工单列表页两列 + 批次筛选** / **110 prod 发布** / **列表页勾选批量加入** / **成员资格放宽到「审批中」** / **删除批次**）—— **Phase 4 已于 2026-12-31 在 110 prod 完整上线**（两段式发布 + 权限授予 DBA/DBA组长 + prod 冒烟全绿 + 列表页两列按权限显隐）
> **置顶位置**：本文是「开发规划」的**唯一权威来源**；设计稿（§0）、速览页、架构图页都只链接它
> 关联设计：`docs/designs/2026-12-18_workflow-exec-order-design.md`
> 架构图：`docs/designs/2026-12-18_workflow-exec-order-diagram.html`
> 闸口：**每阶段开工前先确认**（项目既有约定）；Phase 4 涉及 110 prod，另需逐项授权
> 变更记录：`docs/changelogs/2026-12-25_workflow-exec-order-dev-plan.md`、
> `docs/changelogs/2026-12-25_workflow-exec-order-phase0.md`、
> `docs/changelogs/2026-12-25_workflow-exec-order-phase1.md`、
> `docs/changelogs/2026-12-28_workflow-exec-order-phase2.md`、
> `docs/changelogs/2026-12-28_workflow-exec-order-phase3.md`、
> `docs/changelogs/2026-12-28_workflow-exec-order-phase5.md`、
> `docs/changelogs/2026-12-29_workflow-exec-order-phase6.md`、
> `docs/changelogs/2026-12-31_workflow-exec-order-phase4-precheck.md`、
> `docs/changelogs/2026-12-31_workflow-exec-order-phase4-notify-compat.md`、
> `docs/changelogs/2026-12-31_workflow-exec-order-phase4-mysql57-fk.md`、
> `docs/changelogs/2026-12-31_workflow-exec-order-phase4-deploy-110prod.md`、
> `docs/changelogs/2026-12-31_mysql57-fk-scan.md`、
> `docs/changelogs/2026-12-31_mysql57-fk-baseline-fix.md`

---

## 0. 一页速览

**做什么**：在工单执行链前面加一道顺序卡点。一次上线 = 一个批次，批次内工单有 `seq` 顺序；
顺序不对就执行不了，拦截时明确告诉 DBA「该先执行 wf#xxx」。

**不做什么**：不自动执行工单；不改工单状态机、审批流、gh-ost 启用逻辑、执行引擎、通知链路；
不做跨批次顺序；不做批次级时间窗；不做「一键上线」编排。

**批次是可选的** —— 不建批次 = 行为与现在完全一致（零侵入），这是降低落地阻力的关键。

| 阶段 | 交付 | 主要落位 | 验证 | 前置 | 状态 |
|------|------|----------|------|------|------|
| Phase 0 | 数据模型 + migration + admin + app 骨架 + **全局开关落地** | `sql/extensions/release_batch/` | pytest + dev migrate | — | ✅ **已完成 2026-12-25** |
| Phase 1 | strict 卡点（**auto/manual 同拦**）+ **可新建批次** + 只读看板 + 菜单入口 + 详情页区块 + **定时到点被卡路径** | `services/gate.py` + 2 个上游拦截点 | **134 dev 端到端** | Phase 0 | ✅ **已完成 2026-12-25** |
| Phase 2 | **加成员 / 移除成员** + 顺序调整 + 插队豁免 + 留痕 + 通知 | `services/reorder.py` + `sql/notify.py` | dev 端到端 + pytest | Phase 1 | ✅ **已完成 2026-12-28** |
| Phase 3 | 工单列表页两列 + 批次筛选 + 权限（菜单已在 Phase 1） | `sql/templates/sqlworkflow.html` | dev UI 验证 | Phase 1 | ✅ **已完成 2026-12-28** |
| Phase 5 | 工单列表页**勾选批量加入**（部分成功 + 逐条原因） | `services/reorder.py` + `views.py` + `sqlworkflow.html` | dev 端到端 + pytest | Phase 2 | ✅ **已完成 2026-12-28** |
| Phase 6 | **成员资格放宽到「审批中」**（先把上线顺序排好，等过审再执行） | `services/reorder.py` + `services/gate.py` + 看板/列表页 | dev 端到端 + pytest | Phase 5 | ✅ **已完成 2026-12-29** |
| Phase 7 | **删除批次**（列表页 + 看板入口；原因必填；独立权限码；留痕存活） | `services/reorder.py` + `views.py` + 2 个模板 + 2 个 migration | dev 端到端 + pytest | Phase 6 | ✅ **已完成 2026-12-29** |
| Phase 4 | 110 prod 发布 | 生产目录 | prod 只读预检 → 授权 → 发布 → 冒烟 | Phase 2 + Phase 3 + Phase 5 + Phase 6 + Phase 7 | ✅ **已完成 2026-12-31**（两段式发布 + 权限授予 DBA(3)/DBA组长(14) + prod 冒烟 20/20 + 两列权限化 9/9） |

> **状态只在本文件维护**（本文件是开发规划的唯一权威来源），设计稿 §0 与速览页不重复记进度。

> **Phase 1 必须包含"新建批次"**：否则只读看板没有数据、Phase 1 端到端无从验证。
> "加入工单"（把已有工单塞进批次）属写操作，与调序/插队同批，落在 Phase 2（见设计稿 Q9）。

## 1. 实施顺序与依赖

```
Phase 0 数据模型 ──┬──► Phase 1 strict 卡点 ──┬──► Phase 2 调序/插队/留痕/通知 ──┐
                    │                          └──► Phase 3 列表页/菜单/权限 ──┤
                    └────────────────────────────────────────────────────────────┴──► Phase 4 prod 发布
```

- Phase 1 是**主干**：卡点是这个功能的全部价值，先把"顺序不对就执行不了"立住。
- Phase 2 / Phase 3 可并行推进（分别动 `services/` 与前端模板，互不重叠）。
- Phase 4 必须等 Phase 2、Phase 3 都验完 —— 否则 prod 上会出现"能拦但调不了顺序"的半成品。

## 2. Phase 0 · 数据模型与骨架

### 2.1 交付物

| # | 任务 | 落位 | 说明 |
|---|------|------|------|
| 0.1 | app 骨架 | `sql/extensions/release_batch/{__init__.py,apps.py}` | 常驻 app，**无条件**进 `INSTALLED_APPS`（参照 `sql/extensions/ddl_gh_ost/`） |
| 0.2 | 三张表 | `models.py` | `ReleaseBatch` / `ReleaseBatchItem` / `ReleaseBatchLog`（字段见设计稿 §3.2） |
| 0.3 | 批次状态派生 | `models.py` | **不设 status 字段**，状态由成员工单状态实时派生（设计稿 §3.4） |
| 0.4 | 迁移 | `migrations/0001_*.py` | 标准 `makemigrations` + `migrate` |
| 0.5 | admin 注册 | `admin.py` | 三张表可查 |
| 0.6 | 不变式落进模型 | `models.py` | `unique(workflow)`、`seq` 整段重排约束（见 §2.3） |
| 0.7 | **全局开关落地** | `archery/settings.py`（走 `django-environ`） | `CUSTOM_RELEASE_BATCH_GATE_ENABLED`，默认 **on**；置 `off` 时 `check_gate` 一律 `PASS`（生产救火通道） |
| 0.8 | 单测 | `tests/test_release_batch_models.py` | 模型 + 不变式 + 开关旁路 |

### 2.2 不变式（必须同时体现在模型约束与测试里）

1. 一个工单最多属于一个批次（`unique(workflow)`）；
2. 同批次内 `seq` 连续 1..N、无重复（靠整段重排保证，不靠单点改）；
3. 已进入 `workflow_executing` / `workflow_finish` / `workflow_exception` 的成员**顺序锁定**；
4. `bypass=True` 必须填 `bypass_reason`；
5. 卡点判定只看**同批次内 seq 更小**的成员。

### 2.3 上游文件影响

**无**。`sql/models.py` 一行不动（这是本设计能低成本上线的关键 —— 升级上游时冲突面最小）。

### 2.4 验收

- `pytest tests/test_release_batch_models.py` 全过；
- 134 dev `makemigrations` 无意外变更、`migrate` 干净；
- 反向用例：同批次两个工单 seq 相同 / 同一工单入两个批次 → 都被拒。

### 2.5 完成情况（2026-12-25）

- **已完成**：三张表 + 迁移（`release_batch.0001_initial`）+ admin + 全局开关；
- 单测 **17 passed**；慢查 202 + 新增 17 = **219 passed**；`manage.py check` 无问题；
- dev 重启后双服务 active、页面探活正常、日志无异常；写入—派生—清理往返零残留；
- 迁移依赖钉在既有 `sql.0008`（`sql` app 的历史漂移不在本次范围，见 Phase 0 changelog §6.1，
  **Phase 4 发布 prod 前要单独处理**）。

## 3. Phase 1 · strict 卡点 + 只读看板 + 定时到点被卡路径

### 3.1 交付物

| # | 任务 | 落位 | 说明 |
|---|------|------|------|
| 1.1 | 卡点判定 | `sql/extensions/release_batch/services/gate.py` | `check_gate(workflow)` → `PASS` / `PASS_NOTE` / `BLOCK`；开关关掉时一律 `PASS` |
| 1.2 | 强度三档 | 同上 | `strict`（默认）/ `permissive` / `warn` |
| 1.3 | **拦截点 ①（人工，`mode` 分支之前）** | `sql/sql_workflow.py::execute` | **主卡点**：`auto` 与 `manual` **同拦**。返回错误页（原因 + 该先执行谁 + 看板链接），**工单状态不变、不入队、不删定时任务** |
| 1.4 | **拦截点 ②（定时/队列）** | `sql/utils/execute_sql.py::execute` | 插在 `select_for_update()` + 状态校验之后、置 `workflow_executing` 之前；**二次防线**：兜住绕过 HTTP 直调 |
| 1.5 | 定时到点被卡路径 | 同 1.4 | 不执行 + 标异常 + 写错误说明 + Audit，**不 raise**（见 §3.4；通知在 Phase 2 落地，Phase 1 先靠 Audit 与详情页可见） |
| 1.6 | 只读看板 | `views.py` + `templates/release_batch/{list,detail}.html` | Element UI，不直接执行工单 |
| 1.7 | 工单详情页区块 | `sql/templates/detail.html` | 上一个 / 下一个 / 我的顺序 / 看板链接 |
| 1.8 | **菜单与只读权限** | `archery/urls.py` + 权限迁移 | `view_releasebatch` + 菜单入口**在 Phase 1 就上**（看板是 Phase 1 唯一的对外入口，不能等到 Phase 3） |
| 1.9 | **新建批次（最小可用）** | `views.py` + 列表页模板 | 名称 / 需求链接 / 主组 / 卡点强度；权限 `add_releasebatch`。**Phase 1 必须有它**，否则看板无数据、端到端无从验证 |

### 3.2 卡点契约

```python
check_gate(workflow) -> PASS | PASS_NOTE | BLOCK(reason)
```

| 返回 | 条件 | 行为 |
|------|------|------|
| `PASS` | 不在批次 / 前置成员全部 `workflow_finish` | 放行，行为与现在完全一致 |
| `PASS_NOTE` | `bypass=True` | 放行 + 标注「已插队」 |
| `BLOCK` | 存在未完成的前置成员 | 拦截 + 报「该先执行 wf#xxx」 |

**校验顺序**：先 `can_execute` / `on_correct_time_period`（权限、时间窗），**再**顺序卡点 ——
权限不通过时不泄露批次信息。

### 3.3 拦截话术（必须给出"该先执行谁"，不是只说"顺序不对"）

> 该工单属于上线批次「会员中心 v2 上线」，当前顺序 **3/8**。
> 前面还有 2 个工单未完成：**wf#150（顺序 1）**、**wf#151（顺序 2）**。
> 请先完成它们，或到批次看板调整顺序。

### 3.4 定时执行到点但顺序不对（无人值守，不能静默跳过、也不能硬跑）

处理顺序（在 `execute_sql.execute` 内，**状态校验之后、置 `workflow_executing` 之前**）：

1. 卡点不通过 ⇒ **不进入执行**，自行收尾：
   - 工单状态 → `workflow_exception`；
   - `error_message` 写明「顺序未满足：批次「X」，当前应先执行 **wf#152（顺序 3/8）**」；
   - `SqlWorkflowContent.execute_result` 写入同样的错误说明（详情页直接可见）；
   - 写一条 Audit 日志（执行结束 / 异常）；
   - 发通知（Phase 2 落地通知通道，Phase 1 先留日志）。
2. **不 raise** —— 否则 django-q 任务失败后 `execute_callback` 不回写，
   状态会永远停在 `workflow_timingtask`，DBA 看不到任何提示。
3. 恢复路径：
   - **定时工单**：调整好顺序后，在详情页**重新设定一次定时执行** → 到点再跑；
   - **人工工单**：卡点只在 HTTP 层拦截，**状态压根不变**，调完顺序直接再点即可。

> 已知副作用：卡点不通过时 `execute_callback`（django-q hook）会抛一次无害的错 ——
> 状态与结果已在 `execute` 里落库，正确性不受影响，只是 django-q 任务列表里会看到一条 failed 记录。

### 3.5 gh-ost 工单

批次里可以有启用了 gh-ost 的工单。其"完成"= **切表完成**，
最终由 `poller._finalize_task()` → `_sync_workflow_status()` 把 workflow 置 `workflow_finish`
⇒ **卡点判定天然成立，无需特殊处理**（切表前长时间 executing，后续工单一直等 = 顺序依赖的期望行为）。

### 3.6 上游文件影响（3 个，都要加注释头）

| 文件 | 改动 | 注释头 |
|------|------|--------|
| `sql/sql_workflow.py` | `execute()` 前置卡点 | `## CUSTOM-MODIFIED: <reason> @ <date> @ <author>` |
| `sql/utils/execute_sql.py` | `execute()` 前置卡点 + 定时被卡收尾 | 同上 |
| `sql/templates/detail.html` | 上线批次区块 | 同上 |

### 3.7 验收（134 dev 端到端，真跑）

**用例 A · 错序被拦 → 调序 → 放行**
1. 造 3 个工单入同一批次（seq 1/2/3），全部审批通过；
2. 直接点 seq=3 的「立即执行」→ 被拦，页面出现「该先执行 wf#xx」；
3. 核对**工单状态没变**（不是异常、不是取消）；
4. 调顺序把 wf#3 提到 seq=1 → 再点 → 放行执行。

**用例 B · 定时到点被卡**
1. 造一个定时工单放在 seq=2，前面放一个未完成工单；
2. 等到点（或把定时调到最近）→ 核对：状态 = `workflow_exception`、
   `error_message` 写明应先执行谁、详情页能看到同样的错误说明、有 Audit 记录；
3. 核对**没有真的执行**（无执行结果、无 SQL 报错）。

**用例 C · 零侵入**：不建批次的工单，执行路径与改动前完全一致。

**用例 D · 线下手工执行同样被拦（评审补齐）**：`mode=manual` 会把工单直接置 `workflow_finish`，
不拦就等于给卡点开后门 —— 对 seq=3 的工单点「线下手工执行」⇒ 应**被卡住**，
且**工单状态不变**（不能变成 `workflow_finish`）。

**用例 E · 开关旁路**：把 `CUSTOM_RELEASE_BATCH_GATE_ENABLED` 置 `off`（测试环境用环境变量或覆盖）⇒
同样的错序执行**放行**（其它功能不受影响）⇒ 置回 `on` 恢复拦截。

### 3.8 完成情况（2026-12-25）

- **已交付**：`services/gate.py`（卡点判定）+ `services/board.py`（看板取数 / 可见范围 / 跨组打码）
  + 只读看板与新建批次 + 工单详情页区块 + 菜单与 4 个权限码 + 权限迁移 + 两个开关；
- **单测**：卡点 21 项 + 视图 12 项；慢查 219 + 新增 33 = **252 passed**；
- **134 dev 端到端真跑**（真实 HTTP 打运行中的 gunicorn + 真实 django-q 队列）：
  主用例 **16/16**、定时到点被卡 **5/5**、开关旁路 **2/2**、残留检查 **1/1**，**全部 PASS**；
- **A/B 对照**：同一份数据、同一路径 —— 开关 off ⇒ 放行；开关 on ⇒ 拦截；
- **迁移**：`release_batch.0002_releasebatch_perm` 应用成功（4 个权限码幂等建好）；
- **零残留**：测试工单 / 批次 / 成员 / 留痕 / 假实例 / django-q 排期全部清理干净；gunicorn 日志 0 条 traceback；
- **110 prod**：零改动。

> 落地细节、偏差说明与踩坑记录见 `docs/changelogs/2026-12-25_workflow-exec-order-phase1.md`。

## 4. Phase 2 · 顺序调整 + 插队豁免 + 留痕 + 通知

| # | 任务 | 落位 | 说明 |
|---|------|------|------|
| 2.0 | **加成员 / 移除成员** | `views.py` + `services/reorder.py` | 加入工单（追加到末尾）、移除成员（**触发整段重排**）；候选只限有权限查看的工单（设计稿 §5.5） |
| 2.1 | 整段重排 | `services/reorder.py` | `reorder(batch, item, target_seq)`：取出全部成员 → 摘出目标 → 插入目标位 → **整段重写 seq = 1..N**（单事务，避免唯一约束冲突） |
| 2.2 | **并发控制** | 同上 | 重排事务内 `select_for_update()` 锁**批次行**（批次可跨组 ⇒ 多人可能同时调序），再读成员、整段重写、写留痕，全程一个事务 |
| 2.3 | 交互 | `templates/release_batch/detail.html` | 每行给 `上移 / 下移 / 置顶 / 置底 / 移到第 N 位`；批次头部给「加入工单」「新建批次」 |
| 2.4 | 可调范围 | `services/reorder.py` | 未开始 → 全部可重排；进行中 → 仅未开始成员可重排；已执行 → 锁定只读 |
| 2.5 | 插队豁免 | 同上 | `bypass=True` + **原因必填**；豁免只对该工单生效；看板顶部显示插队计数；可撤销 |
| 2.6 | **环提示** | 同上 + 看板 | 顺序被调成环时，看板顶部标出该批次存在环，卡点话术提示"检测到顺序互相等待"（设计稿 §4.1） |
| 2.7 | 留痕 | `models.py`（`ReleaseBatchLog`）+ 看板「操作记录」页签 | 谁、何时、从第几位到第几位、为什么 |
| 2.8 | 通知 | `sql/notify.py` | 新增 `notify_for_release_batch(event)`，**复用**既有通道（钉钉/飞书/企微/邮件/webhook），不新建通道 |
| 2.9 | 通知开关 | 系统配置 | 独立阶段位，默认开 |

**通知事件与收件人**

| 事件 | 内容 | 收件人 |
|------|------|--------|
| 顺序被调整 | 「批次 X 的执行顺序已调整：wf#153 从第 4 位移到第 3 位（原因）」 | 成员工单的提交人 + 批次创建人 |
| 工单被卡 | 「批次 X 的 wf#152 未执行：顺序未满足，应先执行 wf#150」 | 该工单提交人 + 批次创建人 |
| 定时到点被卡 | 「批次 X 的 wf#152 定时执行未执行：顺序未满足…」 | 同上 |

**验收**：dev 端到端（重排后 seq 连续、已执行成员不可改、bypass 必填原因、通知到达）
+ pytest（重排的事务原子性、锁定校验）。

**完成情况（2026-12-28）**：本阶段全部交付并已在 **134 dev 端到端真跑**。
- 端到端 **36 / 36 PASS**（真实 HTTP 打运行中的 gunicorn + 真实 DB + 真实通知通道）；
- pytest **29 项全过**；全量回归 276 passed；
- 落点与原计划的差异（可重排段的判定形式、通知开关的形态、看板用 Bootstrap 3）见
  `docs/changelogs/2026-12-28_workflow-exec-order-phase2.md` §3 / §4；
- **踩坑（必读）**：`Model.delete()` 会把实例 pk 置 `None` ⇒ "删完再按 id 过滤剩余成员"会**过滤不掉已删成员**
  ⇒ 整段重排静默失效。修法是"先算剩余成员，再删"。见该 changelog §6。

## 5. Phase 3 · 列表页两列 + 筛选 + 菜单 + 权限

| # | 任务 | 落位 | 说明 |
|---|------|------|------|
| 3.1 | 工单列表页两列 | `sql/templates/sqlworkflow.html` | 新增「上线批次」「顺序」两列 + 批次筛选下拉（该页实际是 **bootstrap-table**，非 Element UI —— 落地按实际栈写，偏差见 Phase 3 changelog §4） |
| 3.2 | 菜单与筛选联动 | `archery/urls.py` + 菜单配置 | 菜单入口**已在 Phase 1 落地**；本阶段做工单列表页的批次筛选与看板跳转联动 |
| 3.3 | 权限 | 权限迁移 | `view_releasebatch`（看板菜单）、`change_releasebatch`（顺序调整）；建批次可用 `add_releasebatch` 或复用 `sql.sql_submit` |
| 3.4 | 可见范围 | `views.py` | 按**批次主组**判定：超管/审计员全量；有 `sql_review` 或 `sql_execute_for_resource_group` 的看本组；其他人只看自己提交的 |
| 3.5 | 跨组打码 | `views.py` | 批次**允许**跨组收工单，但别的组的成员工单仍按其自身权限判定：无权查看的成员只看得到工单号与状态，名称/实例/库名打码 |

**验收**：dev UI 验证（不同角色看同一批次，可见范围与打码符合预期）。

**完成情况（2026-12-28）**：本阶段全部交付并已在 **134 dev 端到端真跑**。
- 端到端 **12 / 12 PASS**（功能开：两列取值 + 批次筛选 + 看板跳转权限）；
- **A/B 对照 6 / 6 PASS**：把 `CUSTOM_RELEASE_BATCH_ENABLED` 置 `False` 并重启 ⇒
  列表页无筛选下拉、无两列、接口行无批次字段；还原后 `.env` 与原件**逐字节一致**；
- pytest **11 项全过**；全量回归 **287 passed**；
- **与本节原写的两处偏差**（已落地，详见 Phase 3 changelog §3/§4）：
  ① 任务 3.1 的 "Element UI `el-table`" —— 该页实际是 **bootstrap-table**，按实际栈加列；
  ② 任务 3.5 的"跨组打码" —— 列表页**不对批次名打码**（与详情页区块同口径：
  能看工单就能看到它的批次上下文），只对"跳看板链接"设限；
- **110 prod**：零改动。

## 6. Phase 4 · 110 prod 发布

| 步 | 动作 | 约束 |
|----|------|------|
| 1 | 只读预检 | 核对 prod 现状（Python/Django/MySQL 版本、服务单元、迁移状态、现有同名表/路由），**不写任何东西** |
| 2 | 取得授权 | 生产变更需**当轮明确同意**；本阶段还要逐项授权（备份 / 落位 / migrate / 重启） |
| 3 | 备份 | 被覆盖文件与 `.env` 单独备份目录，留 md5 |
| 4 | 落位 | 新增 app + 被改的上游文件，`chown`/`chmod` 与现网一致，SELinux 上下文核对 |
| 5 | migrate | 只跑本功能的迁移；先在 dev 验过同一份迁移能干净应用 |
| 6 | 重启 | gunicorn **与** django-q worker 都要重启（生产模式不热加载） |
| 7 | 冒烟 | 只读核对：批次列表/看板可打开、详情页区块正常、卡点话术可触发（用测试批次，**不碰真实业务工单**） |

**进度（2026-12-31）**：步 1（只读预检）→ 段 1（只上代码，开关默认 off）→ 段 2（开总开关 11:13
→ admin 勾 5 个业务权限码并授予 DBA(3)/DBA组长(14) → prod 空批次页面冒烟 **20/20 PASS**
→ 列表页两列/筛选下拉改为「有批次权限才显示」 **9/9 PASS**）**全部执行完毕**。
发布采用**两段式**：段 1 只上代码（总开关保持默认 off ⇒ 现网行为与发布前完全一致），
段 2 才开功能开关并冒烟。逐项授权点 A~G 与 10 项 prod 冒烟清单见
`docs/changelogs/2026-12-31_workflow-exec-order-phase4-precheck.md`；
上线记录见 `docs/changelogs/2026-12-31_workflow-exec-order-phase4-deploy-110prod.md`；
半部署修正见 `...-upstream-gap.md`；两列权限化见 `...-columns-permission.md`。

发布中被两件事拦下并已修完：`sql/notify.py` 的既有通道行为改变（发布前改）、
MySQL 5.7 的外键类型不兼容（发布中改）。

**发布后追查（2026-12-31 晚）**：那次 1215 的根因不是 Django 的 `AutoField` 行为，而是
`sql/migrations/0001_initial.py` 这份**残缺迁移基线**把主键写成了 `BigAutoField`，
与 prod 实表 `int(11)` 不一致 ⇒ 迁移状态下新建的 FK 列是 bigint ⇒ 5.7 拒绝
（dev 跑的是另一份完整基线 ⇒ 全绿、prod 炸）；同一份基线还让 prod 的 `makemigrations`
想生成 132 个操作（打已存在的表和列）。该基线已换成**完整 state**
（`database_operations` 仍为空 ⇒ 不碰库），仓库 / dev / prod 三方 md5 一致：
**1215 硬风险 14 条 → 0 条**，**待生成迁移 132 个操作 → 6 个**；
随后又把 dev 领先的 3 处迁移文件（`sql/0003`、`sql/0005`、`ddl_gh_ost/0007`）回灌仓库并同步 prod
⇒ **两边迁移文件彻底一致，`makemigrations` 漂移清单完全相同**。
详见 `docs/changelogs/2026-12-31_mysql57-fk-scan.md` 与 `...-mysql57-fk-baseline-fix.md`。

**发布时必须确认的两件事**：

1. `CUSTOM_RELEASE_BATCH_GATE_ENABLED` 的取值写进发布记录（默认 **on**）；
2. **救火路径写进 runbook**：「生产上卡点误拦 → 改 `.env` 置 `off` → 重启 gunicorn 与 qcluster → 卡点整体旁路」。
   旁路期间批次数据仍保留，恢复后把值改回 `on` 再重启即可。

**红线**：真实业务库不碰；不删任何库表；状态变更逐项授权。

## 6.5 Phase 5 / Phase 6 · 上线后追加（都在 134 dev 验完）

### 6.5.1 Phase 5 —— 工单列表页勾选批量加入（2026-12-28 已完成）

| # | 任务 | 落位 | 说明 |
|---|------|------|------|
| 1 | 服务层 `add_members_batch` | `services/reorder.py` | 一个事务 + 部分成功 + 逐条原因 + 顺序 = 工单号升序 |
| 2 | 视图层 `add_members` / `create_with_items` | `views.py` | 权限；无权查看的工单跳过并记原因 |
| 3 | 列表页勾选列 + 面板 + 模态框 | `sql/templates/sqlworkflow.html` | bootstrap-table 1.22.4 没有 `checkField` ⇒ 勾选状态自己维护 |
| 4 | 端到端 | 134 dev | 真实 HTTP 打 gunicorn:9003，38/38 PASS |

→ 详见 `docs/changelogs/2026-12-28_workflow-exec-order-phase5.md`。

### 6.5.2 Phase 6 —— 成员资格放宽到「审批中」（2026-12-29 已完成）

| # | 任务 | 落位 | 说明 |
|---|------|------|------|
| 1 | `ADDABLE_STATUSES` 放宽 | `services/reorder.py` | 加 `workflow_manreviewing`；排队/执行/完成/异常/终止仍拒 |
| 2 | 卡点话术 | `services/gate.py` | **语义不变**（strict 照样挡）；补"还在审批中"提示 |
| 3 | 看板 / 列表页提示 | `services/board.py` + `views.py` + 2 个模板 | 审批中的成员不给「去执行」；「当前应执行」写明还在审批中 |
| 4 | 端到端 | 134 dev | 真实 HTTP + A/B 对照 + 落库核对 + 残留清零 |

→ 详见 `docs/changelogs/2026-12-29_workflow-exec-order-phase6.md`。

**Phase 6 不改变的东西**（踩坑点，容易顺手改坏）：

- 卡点**语义**不变 —— strict 下审批中的前置成员照样挡住后面的工单；
- 已有批次的成员**零影响**（不追溯改任何已有成员）；
- **无 migration**（只改判定逻辑，不改数据模型）。

### 6.5.3 Phase 7 —— 删除批次（2026-12-29 已完成）

| # | 任务 | 落位 | 说明 |
|---|------|------|------|
| 1 | 服务层 `delete_batch` | `services/reorder.py` | 单事务 + 锁批次行；**在跑的成员一律拒绝删**；原因必填；先留痕后删批次 |
| 2 | 留痕存活 | `models.py` + `migrations/0003` | `ReleaseBatchLog.batch` 改 `SET_NULL` + 新增 `batch_name` 快照 ⇒ 批次删了留痕还在 |
| 3 | 视图 / 路由 / admin | `views.py` + `urls.py` + `admin.py` | 写端点 `POST /release_batch/<id>/delete/`；留痕 admin 加批次名 |
| 4 | 权限码 | `sql/models.py` + `migrations/0004` | 新增 `delete_releasebatch`（**独立**于 `change_releasebatch`） |
| 5 | 前端 | `templates/release_batch/{list,detail}.html` | 列表页行内 + 看板工具栏；`window.prompt` 收原因 |
| 6 | 通知 | `services/notify.py::notify_deleted` | 复用既有批次事件通道；组装在删除之前做 |
| 7 | 端到端 | 134 dev | 真实 HTTP + A/B 对照 + 落库核对 + 残留清零 |

→ 详见 `docs/changelogs/2026-12-29_release-batch-delete.md`。

**Phase 7 的两个坑点**：

- **工单本身不能删** —— `ReleaseBatchItem.workflow` 是 `OneToOneField(on_delete=CASCADE)`，
  删**批次**级联删的是**成员行**，`SqlWorkflow` 不受影响（反过来删工单才会带走成员行）；
- **留痕要活下来** —— `ReleaseBatchLog.batch` 若还是 `CASCADE`，批次一删留痕全没了 ⇒
  必须改 `SET_NULL`（这会出 migration，落在 `release_batch` app，不碰 `sql` app 的迁移序列）。

## 7. 验证手段矩阵

| 手段 | 覆盖 | 何时用 |
|------|------|--------|
| pytest | 模型、不变式、gate 判定、重排原子性 | 每个 Phase 的代码提交前 |
| 134 dev 端到端（真跑） | 错序被拦 → 调序 → 放行；定时到点被卡；列表页两列与批次筛选；勾选批量加入；审批中的工单进批次；删除批次 | Phase 1 / Phase 2 / Phase 3 / Phase 5 / Phase 6 / Phase 7 |
| 浏览器 E2E | 页面渲染、交互、角色可见范围 | Phase 3（本次以 **HTTP 级**端到端覆盖两列与筛选，浏览器点击级验证留作可选补充） |
| 110 prod 只读预检 | 环境适配点核对 | Phase 4 前 |
| 110 prod 冒烟 | 部署后功能可用性 | Phase 4 后 |

**dev 是唯一真跑场地**；prod 只做只读预检与冒烟，不在真实业务库上做演练。

## 8. 实施层风险（设计稿 §10 之外的补充）

| 风险 | 缓解 |
|------|------|
| 上游文件（`sql_workflow.py` / `execute_sql.py` / 两个模板）被改动 → 升级上游冲突 | 每处加 `## CUSTOM-MODIFIED` 注释头；改动集中在函数入口，冲突面最小 |
| 卡点放在 `execute()` 里影响**所有**工单（含非批次） | 第一步判定"是否在批次内"，不在批次直接 PASS，行为与现在一致；用零侵入用例守住 |
| django-q 任务里抛错导致状态卡住 | 被卡路径**不 raise**，在 `execute` 内自行收尾落库 |
| 定时任务被卡的工单没人看见 | 标异常 + 写错误说明 + 通知 + Audit；详情页可见 |
| `seq` 整段重排在大批次下变慢 | 批次成员数小（一次上线几十条），单事务足够 |
| 批次跨组引入越权查看 | 可见范围按主组，成员按自身权限打码；Phase 3 专门验 |
| 通知通道被滥用 | 复用既有通道 + 独立开关 + 收件人限定（提交人 + 创建人） |

**评审补齐（2026-12-25）新增的 4 条**（详细背景见设计稿 §13）：

| 风险 | 缓解 |
|------|------|
| `mode=manual` 绕过卡点、直接置 `workflow_finish` 解锁后续 | 卡点插在 `mode` 分支之前，`auto`/`manual` 同拦（用例 D 守住） |
| 卡点误拦 ⇒ 生产放不开 | 全局开关 `CUSTOM_RELEASE_BATCH_GATE_ENABLED=false` 一键旁路，救火路径写进 runbook（用例 E 守住） |
| 顺序被调成环 ⇒ 互相卡死 | 环检测提示 + 看板标环 + 插队豁免可解开 |
| 多人同时调顺序 ⇒ 整段重排互相覆盖 | 重排事务内 `select_for_update()` 锁批次行 |

## 9. 本期明确不做

- 批次级可执行时间窗（Q6，已拍板不做）；
- 工单提交页选批次（改为批准后在看板里加入）；
- 批次内顺序的"一键串行执行"（已选**纯人工推进**）；
- 自动跨批次顺序、自动生成上线批次；
- 自动执行任何工单。

## 10. 每次开工前的自检清单

1. 本阶段的交付物、落位文件、上游文件影响是否已确认？
2. 上游文件是否都加了 `## CUSTOM-MODIFIED` 注释头？
3. 数据模型/流程/路由是否变动了？—— 是的话，**架构图要同 commit 更新**（AGENTS.md 硬规则 8）；
4. changelog 是否先于/同于代码写好（硬规则 7）？
5. 验证方式是否明确（pytest / dev 真跑 / 浏览器 E2E / prod 只读）？
6. 是否触及生产？—— 是的话，**先问过再动**。
