# 上线工单顺序（上线批次）· 开发规划

> **状态**：设计稿（待评审）—— 规划已就位，**尚未开工**
> **置顶位置**：本文是「开发规划」的**唯一权威来源**；设计稿（§0）、速览页、架构图页都只链接它
> 关联设计：`docs/designs/2026-12-18_workflow-exec-order-design.md`
> 架构图：`docs/designs/2026-12-18_workflow-exec-order-diagram.html`
> 闸口：**每阶段开工前先确认**（项目既有约定）；Phase 4 涉及 110 prod，另需逐项授权
> 变更记录：`docs/changelogs/2026-12-25_workflow-exec-order-dev-plan.md`

---

## 0. 一页速览

**做什么**：在工单执行链前面加一道顺序卡点。一次上线 = 一个批次，批次内工单有 `seq` 顺序；
顺序不对就执行不了，拦截时明确告诉 DBA「该先执行 wf#xxx」。

**不做什么**：不自动执行工单；不改工单状态机、审批流、gh-ost 启用逻辑、执行引擎、通知链路；
不做跨批次顺序；不做批次级时间窗；不做「一键上线」编排。

**批次是可选的** —— 不建批次 = 行为与现在完全一致（零侵入），这是降低落地阻力的关键。

| 阶段 | 交付 | 主要落位 | 验证 | 前置 |
|------|------|----------|------|------|
| Phase 0 | 数据模型 + migration + admin + app 骨架 | `sql/extensions/release_batch/` | pytest + dev migrate | — |
| Phase 1 | strict 卡点 + 只读看板 + 详情页区块 + **定时到点被卡路径** | `services/gate.py` + 2 个上游拦截点 | **134 dev 端到端** | Phase 0 |
| Phase 2 | 顺序调整 + 插队豁免 + 留痕 + 顺序调整通知 | `services/reorder.py` + `sql/notify.py` | dev 端到端 + pytest | Phase 1 |
| Phase 3 | 工单列表页两列 + 批次筛选 + 菜单 + 权限 | `sql/templates/sqlworkflow.html` | dev UI 验证 | Phase 1 |
| Phase 4 | 110 prod 发布 | 生产目录 | prod 只读预检 → 授权 → 发布 → 冒烟 | Phase 2 + Phase 3 |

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
| 0.7 | 单测 | `tests/test_release_batch_models.py` | 模型 + 不变式 |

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

## 3. Phase 1 · strict 卡点 + 只读看板 + 定时到点被卡路径

### 3.1 交付物

| # | 任务 | 落位 | 说明 |
|---|------|------|------|
| 1.1 | 卡点判定 | `sql/extensions/release_batch/services/gate.py` | `check_gate(workflow)` → `PASS` / `PASS_NOTE` / `BLOCK` |
| 1.2 | 强度三档 | 同上 | `strict`（默认）/ `permissive` / `warn` |
| 1.3 | 拦截点 ①（人工） | `sql/sql_workflow.py::execute` | **主卡点**：返回错误页（原因 + 该先执行谁 + 看板链接），**工单状态不变** |
| 1.4 | 拦截点 ②（定时/队列） | `sql/utils/execute_sql.py::execute` | **二次防线**：兜住绕过 HTTP 直调 |
| 1.5 | 定时到点被卡路径 | 同 1.4 | 不执行 + 标异常 + 通知，**不 raise**（见 §3.4） |
| 1.6 | 只读看板 | `views.py` + `templates/release_batch/{list,detail}.html` | Element UI，不直接执行工单 |
| 1.7 | 工单详情页区块 | `sql/templates/detail.html` | 上一个 / 下一个 / 我的顺序 / 看板链接 |
| 1.8 | 菜单与只读权限 | `archery/urls.py` + 权限迁移 | 至少 `view_releasebatch` 可用 |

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

## 4. Phase 2 · 顺序调整 + 插队豁免 + 留痕 + 通知

| # | 任务 | 落位 | 说明 |
|---|------|------|------|
| 2.1 | 整段重排 | `services/reorder.py` | `reorder(batch, item, target_seq)`：取出全部成员 → 摘出目标 → 插入目标位 → **整段重写 seq = 1..N**（单事务，避免唯一约束冲突） |
| 2.2 | 交互 | `templates/release_batch/detail.html` | 每行给 `上移 / 下移 / 置顶 / 置底 / 移到第 N 位` |
| 2.3 | 可调范围 | `services/reorder.py` | 未开始 → 全部可重排；进行中 → 仅未开始成员可重排；已执行 → 锁定只读 |
| 2.4 | 插队豁免 | 同上 | `bypass=True` + **原因必填**；豁免只对该工单生效；看板顶部显示插队计数；可撤销 |
| 2.5 | 留痕 | `models.py`（`ReleaseBatchLog`）+ 看板「操作记录」页签 | 谁、何时、从第几位到第几位、为什么 |
| 2.6 | 通知 | `sql/notify.py` | 新增 `notify_for_release_batch(event)`，**复用**既有通道（钉钉/飞书/企微/邮件/webhook），不新建通道 |
| 2.7 | 通知开关 | 系统配置 | 独立阶段位，默认开 |

**通知事件与收件人**

| 事件 | 内容 | 收件人 |
|------|------|--------|
| 顺序被调整 | 「批次 X 的执行顺序已调整：wf#153 从第 4 位移到第 3 位（原因）」 | 成员工单的提交人 + 批次创建人 |
| 工单被卡 | 「批次 X 的 wf#152 未执行：顺序未满足，应先执行 wf#150」 | 该工单提交人 + 批次创建人 |
| 定时到点被卡 | 「批次 X 的 wf#152 定时执行未执行：顺序未满足…」 | 同上 |

**验收**：dev 端到端（重排后 seq 连续、已执行成员不可改、bypass 必填原因、通知到达）
+ pytest（重排的事务原子性、锁定校验）。

## 5. Phase 3 · 列表页两列 + 筛选 + 菜单 + 权限

| # | 任务 | 落位 | 说明 |
|---|------|------|------|
| 3.1 | 工单列表页两列 | `sql/templates/sqlworkflow.html` | 新增「上线批次」「顺序」两列（Element UI `el-table`，与现有列一致）+ 批次筛选下拉 |
| 3.2 | 菜单 | `archery/urls.py` + 菜单配置 | 批次列表 / 批次看板入口 |
| 3.3 | 权限 | 权限迁移 | `view_releasebatch`（看板菜单）、`change_releasebatch`（顺序调整）；建批次可用 `add_releasebatch` 或复用 `sql.sql_submit` |
| 3.4 | 可见范围 | `views.py` | 按**批次主组**判定：超管/审计员全量；有 `sql_review` 或 `sql_execute_for_resource_group` 的看本组；其他人只看自己提交的 |
| 3.5 | 跨组打码 | `views.py` | 批次**允许**跨组收工单，但别的组的成员工单仍按其自身权限判定：无权查看的成员只看得到工单号与状态，名称/实例/库名打码 |

**验收**：dev UI 验证（不同角色看同一批次，可见范围与打码符合预期）。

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

**红线**：真实业务库不碰；不删任何库表；状态变更逐项授权。

## 7. 验证手段矩阵

| 手段 | 覆盖 | 何时用 |
|------|------|--------|
| pytest | 模型、不变式、gate 判定、重排原子性 | 每个 Phase 的代码提交前 |
| 134 dev 端到端（真跑） | 错序被拦 → 调序 → 放行；定时到点被卡 | Phase 1 / Phase 2 |
| 浏览器 E2E | 页面渲染、交互、角色可见范围 | Phase 3 |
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
