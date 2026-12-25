# 工单执行顺序（上线批次）设计

> 日期：2026-12-18
> 状态：设计稿（待评审）—— **本文只出设计，不含实现**
> 关联：Archery v1.14.0 二次开发项目；gh-ost 碎片回收（`sql/extensions/ddl_gh_ost/`）作为"多步骤操作编排"的既有参照
> 架构图：`docs/designs/2026-12-18_workflow-exec-order-diagram.html` —— **架构与流程的权威图**，随本稿与代码同 commit 更新（见 §12）

---

## 0. 开发规划（置顶）

> **权威文件**：`docs/designs/2026-12-18_workflow-exec-order-dev-plan.md`
> 状态：规划已就位，**尚未开工**；**每阶段开工前先确认**（项目既有分阶段闸口约定）。

| 阶段 | 交付 | 验证 | 前置 |
|---|---|---|---|
| Phase 0 | 数据模型 + migration + admin + app 骨架 | pytest + dev migrate | — |
| Phase 1 | strict 卡点 + 只读看板 + 详情页区块 + **定时到点被卡路径** | 134 dev 端到端 | Phase 0 |
| Phase 2 | 顺序调整 + 插队豁免 + 留痕 + 通知 | dev 端到端 + pytest | Phase 1 |
| Phase 3 | 工单列表页两列 + 批次筛选 + 菜单 + 权限 | dev UI 验证 | Phase 1 |
| Phase 4 | 110 prod 发布 | prod 只读预检 → 授权 → 发布 → 冒烟 | Phase 2 + Phase 3 |

每阶段的**任务清单、文件落位（含上游文件影响）、验收步骤、风险缓解、开工自检清单**
在上面的规划文件里，本文不重复维护。

---

## 1. 问题与目标

### 1.1 现状

Archery 的 SQL 工单是**单工单粒度**执行的：

```
提交 → 审批 → 「立即执行」/定时执行 → workflow_queuing → django-q2 队列
     → sql/utils/execute_sql.py::execute() → engine.execute_workflow()
     → execute_callback() 回写 workflow_finish / workflow_exception
```

每个工单独立排队、独立执行，**工单之间没有任何顺序约束**。

### 1.2 痛点

一次大功能上线往往涉及多条 SQL 工单（可能跨库、跨实例），存在严格先后依赖：

```
A 建表 → B 加字段 → C 回填数据 → D 发版开关
```

DBA 靠人脑或 Excel 记顺序。顺序错了有两种后果：显式报错（尚可），或者**静默执行了不该先执行的那条**（更糟）。

### 1.3 目标

1. 一次上线 = 一个**上线批次**，批次内工单有明确执行顺序；
2. 顺序**不是固化的**：上线过程中允许**临时调整**先后；
3. **纯人工推进**：系统不自动执行工单。系统职责是「维护顺序 + 守住顺序 + 提示下一个该执行谁」，DBA 逐个点「立即执行」；
4. **顺序不对就执行不了**（卡点默认强度 `strict`，见 §4.3）：拦截时必须明确告诉 DBA「该先执行哪个工单」。

### 1.4 非目标（本期明确不做）

- 不自动执行任何工单；
- 不改现有工单状态机、审批流、gh-ost 启用逻辑、执行引擎、通知链路；
- 不做跨批次的顺序（批次 = 一次上线的边界）；
- 不做批次级的"一键上线"编排。

## 2. 关键概念

| 概念 | 含义 |
|---|---|
| **上线批次** `ReleaseBatch` | 一次上线的容器：名称、需求链接、所属资源组、成员工单、状态 |
| **批次成员** `ReleaseBatchItem` | 批次内的一个工单 + 它的顺序号 + 是否插队豁免 |
| **顺序号 `seq`** | 批次内执行次序，1..N 连续 |
| **卡点 gate** | 执行前的顺序校验：前置工单未完成 → 按批次策略拦截或提示 |
| **插队豁免 `bypass`** | 某工单声明"我要插队先跑"，跳过卡点，但必须填原因并留痕 |
| **下一个 next** | 批次内第一个「未完成且未插队豁免」的工单 = 系统提示的"下一个该执行谁" |

## 3. 数据模型

### 3.1 放哪

新建**常驻** Django app `sql/extensions/release_batch/`（无条件进 `INSTALLED_APPS`），
参照 `sql/extensions/ddl_gh_ost/` 的目录约定：

```
sql/extensions/release_batch/
├── __init__.py
├── apps.py
├── models.py            # ReleaseBatch / ReleaseBatchItem / ReleaseBatchLog
├── views.py             # 批次列表 / 看板 / 调整顺序 / 插队
├── services/
│   ├── gate.py          # 卡点判定（核心）
│   └── reorder.py       # 顺序重排 + 留痕
├── templates/release_batch/
│   ├── list.html
│   └── detail.html      # 批次看板
├── migrations/
└── urls.py
```

### 3.2 三张表

**ReleaseBatch（上线批次）**

| 字段 | 类型 | 说明 |
|---|---|---|
| id | BigAutoField | |
| name | CharField(100) | 批次名，建议"日期 + 功能名" |
| demand_url | CharField(500, blank) | 需求 / 上线单链接 |
| group_id | IntegerField | **主组**（批次负责组），决定批次默认可见范围；批次可跨组收工单 |
| policy | CharField(20) | 卡点强度：`strict`（默认）/ `permissive` / `warn` |
| remark | TextField(blank) | 备注 |
| created_by / created_by_display | CharField(30/50) | |
| create_time / finish_time | DateTime | |

> **不设 status 字段**：批次状态由成员工单状态**实时派生**（见 §3.4）。
> 理由：状态存两处必然打架——gh-ost 那边已经踩过"progress 快照与终态不一致"的坑。

**ReleaseBatchItem（批次成员）**

| 字段 | 类型 | 说明 |
|---|---|---|
| id | BigAutoField | |
| batch | FK(ReleaseBatch, CASCADE) | |
| workflow | FK('sql.SqlWorkflow', CASCADE) | 一个工单最多属于一个批次 |
| seq | IntegerField | 顺序号 1..N（**非唯一**，调整时整段重排） |
| bypass | BooleanField(default=False) | 插队豁免 |
| bypass_reason | CharField(255, blank) | `bypass=True` 时必填 |
| note | CharField(255, blank) | 该工单在批次里的说明（如"第 2 步：建表"） |
| create_time / update_time | DateTime | |

**ReleaseBatchLog（操作留痕）**

| 字段 | 说明 |
|---|---|
| batch | FK(ReleaseBatch, CASCADE) |
| operation_type | create / add_item / remove_item / reorder / bypass / unbatch / abort / policy_change |
| operation_info | 文字描述（如"把 wf#153 从第 4 位移到第 3 位"） |
| before_seq / after_seq | 调整前后顺序号 |
| operator / operator_display | 操作人 |
| create_time | |

### 3.3 为什么用中间表，而不是给 `SqlWorkflow` 加字段

- `sql/models.py` **一行不动** ⇒ 升级上游时冲突面最小（遵循 AGENTS.md「不改上游文件」）；
- 中间表顺带承载"顺序调整留痕"，不必再加第三张表；
- 代价：工单列表页显示批次/顺序要多一次 join（可接受，批次成员数很小）。

### 3.4 批次状态（派生）

| 状态 | 判定 |
|---|---|
| `pending` | 成员里没有任何工单进入 executing / queuing |
| `executing` | 存在 `workflow_executing` 或 `workflow_queuing` 的成员 |
| `finished` | 所有成员都是 `workflow_finish` |
| `exception` | 存在 `workflow_exception` / `workflow_abort` 的成员 |
| `aborted` | 批次被人为中止 |

批次列表页按可见范围取批次后逐个算（N 小），需要筛选"进行中的批次"时回写一个冗余列供筛选用。

### 3.5 不变式

1. 一个工单最多属于一个批次（`unique(workflow)`）；
2. 同批次内 `seq` 连续 1..N、无重复（整段重排保证）；
3. 已进入 `workflow_executing` / `workflow_finish` / `workflow_exception` 的成员**顺序锁定**，不可再改；
4. `bypass=True` 的工单跳过卡点，但必须填原因；
5. 卡点判定只看**同批次内 seq 更小**的成员。

## 4. 卡点规则（核心）

### 4.1 判定算法

```
check_gate(workflow):
    item = 该工单在批次中的成员记录
    if not item:                       return PASS          # 不在批次 → 行为与现在完全一致
    if item.bypass:                    return PASS_NOTE     # 插队豁免 → 放行，但标注"已插队"

    predecessors = 同批次内 seq < item.seq 的成员
    blocking = predecessors 中状态 != workflow_finish 的
    if not blocking:                   return PASS
    return BLOCK(reason = blocking 清单)
```

### 4.2 拦截话术

> 该工单属于上线批次「会员中心 v2 上线」，当前顺序 **3/8**。
> 前面还有 2 个工单未完成：**wf#150（顺序 1）**、**wf#151（顺序 2）**。
> 请先完成它们，或到批次看板调整顺序。

话术要给出**该先执行谁**，而不是只说"顺序不对"。

### 4.3 卡点强度（批次级可配）

| 策略 | 规则 | 适用 |
|---|---|---|
| **`strict`（默认，已拍板）** | 前置工单必须全部 `workflow_finish` 才放行 | 生产上线：宁可停住等人 |
| `permissive` | 前置工单只要**不在执行中**就放行；已失败/已取消的允许跳过 | 某条前置工单已确认作废，后面要继续跑 |
| `warn` | 只提示不拦截（横幅 + 留痕 + 通知），允许强行执行 | 批次内顺序只是建议、或应急插队 |

**默认 `strict`**：顺序不对就执行不了，拦截时给出"该先执行 wf#xxx"。

> `strict` 天然包含"前置工单必须已审批通过"——审批通过是执行的前提，
> 而 `workflow_finish` 蕴含审批通过（已拍板：卡，且必须 finish）。
> 批次创建时可选强度；任何切换都写 `ReleaseBatchLog`。

### 4.4 拦截点（在哪校验）

| 入口 | 位置 | 被卡时的行为 |
|---|---|---|
| 「立即执行」 | `sql/sql_workflow.py::execute` | **主卡点**：返回错误页（原因 + 该先执行谁 + 批次看板链接）。**工单状态不变**，DBA 调完顺序直接再点即可 |
| 定时执行（到点） | `sql/utils/execute_sql.py::execute`（定时与异步共用同一入口） | **不执行 + 标异常 + 通知**（见 §4.5） |
| 队列执行兜底 | `sql/utils/execute_sql.py::execute` 同一处 | 二次防线：人工路径已拦过，这里兜住"绕过 HTTP 直调" |

校验顺序：**先 `can_execute` / `on_correct_time_period`（权限、时间窗），再顺序卡点**——
权限不通过时不该泄露批次信息。

### 4.5 定时执行到点但顺序不对（已拍板：不执行 + 标异常 + 通知）

定时任务是**无人值守**的，到点时顺序不对没人能处理，因此不能静默跳过、也不能硬跑。

处理路径（在 `execute_sql.execute` 内，状态校验之后、置 `workflow_executing` 之前）：

1. 卡点不通过 ⇒ **不进入执行**，自行收尾：
   - 工单状态 → `workflow_exception`；
   - `error_message` 写明：「顺序未满足：批次「会员中心 v2 上线」，当前应先执行 **wf#152（顺序 3/8）**」；
   - `SqlWorkflowContent.execute_result` 写入同样的错误说明（详情页能直接看到）；
   - 写一条 Audit 日志（操作类型：执行结束 / 异常）；
   - **发通知**（见 §5.5）；
2. **不 raise**：否则 django-q 任务失败后 `execute_callback` 不会回写，状态会永远停在
   `workflow_timingtask`，DBA 看不到任何提示。
3. 恢复路径（两条）：
   - **定时工单**：DBA 调整好顺序后，在工单详情页**重新设定一次定时执行**
     （`timing_task` 视图会把状态改回 `workflow_timingtask`）→ 到点再跑；
   - **人工工单**：走 §4.4 第一行，卡点只在 HTTP 层拦截，**状态压根不变**，
     调完顺序直接点「立即执行」即可。

> 注意：卡点不通过时 `execute_callback`（django-q hook）会因为状态不是 `workflow_executing`
> 而抛一次无害的错——**状态与结果已在 execute 里落库**，不影响正确性，
> 只是 django-q 任务列表里会看到一条 failed 记录（可接受，或后续单独处理）。

### 4.5 gh-ost 工单

批次里可以有启用了 gh-ost 的工单。它的"完成"= **切表完成**，最终由
`poller._finalize_task()` → `_sync_workflow_status()` 把 workflow 状态置 `workflow_finish`
⇒ **卡点判定天然成立，无需特殊处理**。

需要注意：gh-ost 工单在切表前长时间处于 executing，后续工单会一直等——这正是顺序依赖的期望行为。

## 5. 临时调整顺序

### 5.1 何时可调

| 批次阶段 | 可调范围 |
|---|---|
| 未开始（无成员进入 executing） | 全部成员可任意重排 |
| 进行中 | 仅**尚未开始**的成员可重排 |
| 已执行成员 | 顺序锁定，只读 |

### 5.2 交互

批次看板每行给：`上移` / `下移` / `置顶` / `置底` / `移到第 N 位`（输入目标序号）。

后端统一走 `reorder(batch, item, target_seq)`：

1. 取出该批次全部成员，按 `(seq, id)` 排序；
2. 把目标成员摘出，插入到目标位置；
3. **整段重写 `seq` = 1..N**（单事务完成，避免唯一约束冲突）；
4. 写 `ReleaseBatchLog`（谁、何时、从第几位移到第几位）。

> 不做"单点改 seq"（会撞唯一约束），一律整段重排。批次成员数小，一次事务足够。

### 5.3 插队（bypass）

- 工单行上点「插队执行」→ 必须填原因 → `bypass=True`；
- 该工单**从卡点豁免**，可随时执行；
- 豁免是**单个工单**的，不是整批次的；看板顶部显示"有 N 个插队工单"；
- 可撤销（再点一次 → 回到正常顺序约束）。

### 5.4 留痕与通知

每次调整写 `ReleaseBatchLog`；看板有「操作记录」页签。
顺序调整属于生产变更动作，**必须**留痕（谁、何时、从哪到哪、为什么）。

**通知（已拍板：要发）**——新增 `notify_for_release_batch(event)`，复用 `sql/notify.py`
现有的通道（钉钉 / 飞书 / 企业微信 / 邮件 / webhook），不新建通道：

| 事件 | 通知内容 | 收件人 |
|---|---|---|
| 顺序被调整 | 「批次 X 的执行顺序已调整：wf#153 从第 4 位移到第 3 位（原因）」 | 批次成员工单的提交人 + 批次创建人 |
| 工单被卡 | 「批次 X 的 wf#152 未执行：顺序未满足，应先执行 wf#150」 | 该工单提交人 + 批次创建人 |
| 定时执行到点被卡 | 「批次 X 的 wf#152 定时执行未执行：顺序未满足…」 | 同上 |

> 通知开关复用现有 `notify_phase_control` 思路：批次相关通知独立成一个阶段位，
> 可在系统配置里单独开关；默认开。

## 6. 页面设计

### 6.1 上线批次列表 `/release_batch/list/`

| 列 | 说明 |
|---|---|
| 批次名 | 超链接到看板 |
| 需求链接 | 外链 |
| 进度 | "3/8 已完成" |
| 状态 | pending / executing / finished / exception / aborted（派生） |
| **下一个该执行** | wf#152（顺序 3/8）← 最有用的一列 |
| 所属组 / 创建人 / 创建时间 | |

筛选：状态、组、时间范围、名称搜索。

### 6.2 批次看板 `/release_batch/detail/<id>/`

```
┌──────────────────────────────────────────────────────────────────┐
│ 会员中心 v2 上线            状态: 进行中     进度 ▓▓▓░░░░ 3/8    │
│ 需求链接: <链接>            创建: <创建人> <时间>                 │
│                                                                  │
│  ▶ 当前应执行: wf#152 risk_hit_vehicle (顺序 3/8)   [去执行]     │
│  [调整顺序] [插队执行] [中止批次]                                  │
├──────────────────────────────────────────────────────────────────┤
│ 序 │ 工单 │ 名称         │ 实例/库    │ 类型 │ 状态    │ 操作     │
│  1 │ 150  │ bankwithhold │ hly_acc/.. │ DDL  │ ✅ 完成 │ (锁定)   │
│  2 │ 151  │ cancelapply  │ hly_acc/.. │ DDL  │ ✅ 完成 │ (锁定)   │
│  3 │ 152  │ risk_hit_veh │ hly_acc/.. │ DDL  │ ⏳ 待执行│[立即执行] │
│     │      │              │            │      │          │[上移][下移]│
│  4 │ 153  │ vehicle_typ  │ hly_acc/.. │ DDL  │ ⏸ 待执行│[插队执行] │
│ … │      │              │            │      │          │          │
├──────────────────────────────────────────────────────────────────┤
│ 页签: [工单顺序] [操作记录]                                       │
│ 操作记录: 12-18 11:02 <操作人> 把 wf#153 从第 4 位移到第 3 位       │
└──────────────────────────────────────────────────────────────────┘
```

- 用 Element UI（项目现有栈），不引新框架；
- 看板**不直接执行**工单：「立即执行」跳工单详情页，复用现有执行入口（详情页会显示卡点提示）；
- 「去执行」按钮同样跳详情页当前执行按钮位置。

### 6.3 工单详情页（`sql/templates/detail.html` 加区块）

```
┌─ 上线批次 ─────────────────────────────────────┐
│ 所属批次: 会员中心 v2 上线        我的顺序: 3/8 │
│ 上一个: wf#151 ✅      下一个: wf#153            │
│ [回到批次看板]                                   │
└──────────────────────────────────────────────────┘
```

- 卡点不通过时：在「立即执行」按钮上方显示红色提示条（原因 + 该先执行谁）；
- 该工单已插队：显示橙色提示"已插队，可直接执行"。

### 6.4 工单列表页（`sql/templates/sqlworkflow.html`）

- 新增「上线批次」「顺序」两列 + 批次筛选下拉；
- 该页是 Element UI `el-table`（列定义在 line 188 起），加列方式与现有列一致。

### 6.5 工单提交页

本期**不改提交页**：工单批准后由 DBA 在批次看板里「加入工单」。
（提交时选批次是更顺手的做法，但会牵动提交表单与审批流，留作二期。）

## 7. 权限

| 动作 | 权限 |
|---|---|
| 看批次 / 看板 | 按**批次主组**判定：超管 / 审计员全量；有 `sql_review` 或 `sql_execute_for_resource_group` 的看本组；其他人只看自己提交的。**批次允许跨组**（已拍板），但跨组只放宽"能不能把别的组的工单放进批次"，不改变批次本身的可见范围 |
| 看批次里**别的组**的成员工单 | 仍按**该工单自己的权限**判定：无权查看的成员在看板上只显示工单号与状态，名称 / 实例 / 库名打码 |
| 建批次 | `add_releasebatch`（新 perm）或复用 `sql.sql_submit` |
| 调整顺序 / 插队 / 加成员 / 移除成员 / 中止批次 | `change_releasebatch`（Django model 默认 perm） |
| 执行工单 | **不变**：`sql.sql_execute` / `sql.sql_execute_for_resource_group` + `can_execute` |

> 建议新增两个权限：`view_releasebatch`（批次看板菜单）、`change_releasebatch`（顺序调整）。

## 8. 与现有功能的关系

**全部不动**：工单状态机、审批流、gh-ost 启用逻辑、执行引擎（`execute_workflow`）、通知链路。

只做两件事：

1. 在**执行入口前面**加一道顺序卡点；
2. 在工单旁边挂一个批次上下文（顺序 / 上一个 / 下一个 / 批次看板链接）。

## 9. 落地路径

> **详细规划见置顶的开发规划文件**（任务清单、文件落位、验收步骤、风险缓解、开工自检清单）：
> `docs/designs/2026-12-18_workflow-exec-order-dev-plan.md`
>
> 本节只保留阶段划分与依赖关系，避免两处维护同一份规划。

| 阶段 | 交付 | 验证方式 |
|---|---|---|
| Phase 0 | 数据模型 + migration + admin 注册 | `makemigrations` / `migrate` + pytest |
| Phase 1 | 卡点（`strict`）+ 批次看板只读 + 详情页区块 + **定时到点被卡路径**（标异常 + 通知） | **134 dev 端到端**：造 3 个工单进批次 → 按错顺序执行被拦 → 调顺序 → 放行；另造一个定时工单验到点被卡后状态/结果/通知 |
| Phase 2 | 顺序调整 + 插队豁免 + 留痕 + **顺序调整通知** | dev 端到端 + pytest |
| Phase 3 | 列表页两列 + 筛选 + 菜单 + 权限 | dev UI 验证 |
| Phase 4 | 110 prod 发布 | prod 只读预检 + 授权后发布 |

依赖：`Phase 0 → Phase 1 →（Phase 2 / Phase 3 可并行）→ Phase 4`。

每阶段开工前需先确认（见项目既有分阶段闸口约定）。

## 10. 边界与风险

| 风险 | 缓解 |
|---|---|
| DBA 嫌麻烦不建批次 | 批次**可选**：不建批次 = 行为与现在完全一致（零侵入） |
| 顺序卡点挡住紧急工单 | 插队豁免（填原因、留痕、看板高亮计数） |
| 前置工单失败 → 后面全卡死 | `permissive` 策略可切；默认 `strict`，宁可停住等人 |
| 有人绕过 UI 直调执行接口 | `execute_sql.execute` 加二次防线 |
| 批次成员多时重排慢 | 成员数小（一次上线几十条），整段重排单事务完成 |
| 已执行成员顺序被改 | 不变式 #3：锁定 |
| 工单被撤回 / 删除 | `on_delete=CASCADE` 级联移除成员 + 写 log |
| 定时工单到点但顺序不对 | **不执行 + 标异常 + 通知**，不硬跑（见 §4.5）；恢复路径见同节 |

## 11. 已拍板的决策（2026-12-18）

| # | 议题 | 结论 | 落在哪 |
|---|---|---|---|
| Q1 | 卡点强度默认取什么 | **`strict`** —— 顺序不对就执行不了，提示"该先执行 wf#xxx"；批次级仍可切 `permissive` / `warn` | §4.3 |
| Q2 | 批次能否跨资源组 | **允许**。批次按**主组**判定可见范围；跨组只放宽"能不能把别的组的工单放进批次"，别的组成员工单仍按其自身权限打码 | §7 |
| Q3 | 卡点是否也卡"审批" | **卡**。strict 下前置工单必须 `workflow_finish`（finish 蕴含审批通过） | §4.2 / §4.3 |
| Q4 | 定时执行到点但顺序不对 | **不执行 + 标异常 + 通知**，不硬跑。状态 → `workflow_exception`，写清"应先执行谁"，恢复路径见 §4.5 | §4.5 |
| Q5 | 顺序调整 / 被卡要不要通知 | **要**。新增 `notify_for_release_batch(event)`，复用现有钉钉 / 飞书 / 企微 / 邮件 / webhook 通道 | §5.4 |
| Q6 | 批次级"上线时间窗" | **本期不做**（明确排除项，不是遗漏） | §1.4 |

### 11.1 本期明确不做（已确认）

- 批次级可执行时间窗（Q6）；
- 工单提交页选批次（改为批准后在看板里加入，见 §6.5）；
- 批次内顺序的"一键串行执行"（用户已选**纯人工推进**）；
- 自动跨批次顺序、自动生成上线批次。

## 12. 架构图与同步约定

### 12.1 图在哪

| 文件 | 角色 |
|------|------|
| `docs/designs/2026-12-18_workflow-exec-order-diagram.html` | **架构与流程的权威图**（分层架构图 + `check_gate` 卡点判定流程图 + 图↔代码对应表） |
| `docs/designs/2026-12-18_workflow-exec-order-design.md` | 本稿：完整规格（字段表 / 算法 / 拦截点 / 权限矩阵 / 风险 / 决策） |
| `docs/designs/2026-12-18_workflow-exec-order-design.html` | 设计速览页，**只链接上面的图**，不重复维护一份图 |

### 12.2 同步规则（与代码同 commit）

1. **架构图是结构与流向的唯一权威来源** —— 其它文档只链接它，不另存一份图（避免两份口径打架）。
2. 改了**模块结构 / 执行流程 / 页面路由 / 拦截点 / 数据模型**，必须**同步更新架构图文件**，与代码在**同一次提交**里
   （延续 AGENTS.md 硬规则 7「文档必须跟代码同 commit（或更早）」，这里再加一条：图也要跟）。
3. 同步更新架构图时，同时更新页头的「本图最后更新」日期，并在 `docs/changelogs/` 写一条变更记录。
4. 设计口径以本设计稿为准；架构图只表达结构与流向，**细节冲突以本稿为准**，并回头修图。
