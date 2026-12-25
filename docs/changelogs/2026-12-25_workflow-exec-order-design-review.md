# 上线工单顺序（上线批次）—— 设计评审与补齐

- 日期：2026-12-25
- 类型：**设计评审**（文档修订，**无产品代码改动**）
- 触发场景：用户要求「检查设计有无明显问题，如无问题可以纳入实际开发工作」
- 评审方式：**逐条对着真实代码核对**（`sql/sql_workflow.py::execute` / `timing_task`、
  `sql/utils/execute_sql.py::execute` / `execute_callback`），而不是只看设计稿自洽
- 关联：`docs/designs/2026-12-18_workflow-exec-order-design.md`（§3.4 / §4.1 / §4.4 / §5.2 / §5.5 / §10 / §11.2 / §13）
- 关联：`docs/designs/2026-12-18_workflow-exec-order-dev-plan.md`（阶段交付与验收同步修订）
- 关联：`docs/designs/2026-12-18_workflow-exec-order-diagram.html`（架构图与流程图同步更新）

---

## 1. 评审发现（6 处缺口 + 1 处自相矛盾）

| # | 发现 | 性质 | 证据 | 已补到哪 |
|---|------|------|------|----------|
| 1 | **`mode=manual`（线下手工执行）直接置 `workflow_finish`** —— 不拦它，点一下就能解锁后续全部工单，卡点等于留了后门 | **代码级确认的绕过路径** | `sql/sql_workflow.py::execute` 的 `elif mode == "manual"` 分支直接 `status="workflow_finish"` | 设计稿 §4.4（卡点插在 `mode` 分支之前，`auto`/`manual` 同拦）+ Q7 |
| 2 | **没有全局开关** —— 卡点上线后误拦，生产上只能改代码才能放开 | 运维缺口 | 设计稿全文无任何开关 | 设计稿 §4.4（`CUSTOM_RELEASE_BATCH_GATE_ENABLED`，默认 on，置 off 整体旁路）+ Q8 |
| 3 | **「加成员 / 移除成员」在阶段交付里缺项** —— 批次没人能建起来；"新建批次"若也压到后面，Phase 1 连验证都无从谈起 | 交付缺口 | 原 Phase 1~3 交付清单里没有这一项 | 设计稿 §5.5（补齐规则）+ Q9 + 开发规划 Phase 1 加「新建批次」、Phase 2 加「加成员/移除成员」 |
| 4 | **整段重排无并发控制** —— 批次可跨组 ⇒ 多人同时调顺序会互相覆盖，甚至写出重复 `seq` | 并发缺口 | 设计稿只说"单事务"，没说并发下的隔离 | 设计稿 §5.2（重排事务内 `select_for_update()` 锁批次行） |
| 5 | **成员被删后 `seq` 出现空洞** —— CASCADE 只删不重排，与不变式 #2（seq 连续 1..N）冲突 | 一致性缺口 | 设计稿 §3.5 + §10 的 CASCADE 描述 | 设计稿 §5.2（删除后整段重排）+ 风险表 |
| 6 | **顺序被调成环 ⇒ 互相卡死** —— 话术只说"该先执行谁"，解不开 | 规则缺口 | 设计稿 §4.1 只判 `seq` 更小的成员 | 设计稿 §4.1（环检测提示）+ §5.3（用插队豁免解开）+ 风险表 |
| — | **批次状态"冗余列"与"状态存两处必然打架"的既有结论自相矛盾** | 一致性缺口 | 设计稿 §3.4 末句 vs 设计稿自己引用的 gh-ost 教训 | 设计稿 §3.4（改为实时派生，不设冗余列）+ Q10 |

## 2. 核对后确认"本来就对"的几处（不需要改）

- **卡点插入点**：设计稿说 `execute_sql.execute` 里"状态校验之后、置 `workflow_executing` 之前" —— 与真实代码一致
  （`select_for_update()` + 状态必须是 `workflow_queuing` / `workflow_timingtask`，随后才置 executing）；
- **校验顺序**"先 `can_execute` / `on_correct_time_period` 再顺序卡点" —— 与 `sql_workflow.execute` 真实顺序一致；
- **定时被卡"不 raise"** —— 与 `execute_callback` 里"状态不是 executing 就抛错"的实现自洽，副作用描述准确；
- **恢复路径"重新设定一次定时执行"** —— `timing_task` 视图确实会把状态改回 `workflow_timingtask` ✓；
- **gh-ost 工单"切表完成即 finish"** —— 由 `poller._finalize_task()` → `_sync_workflow_status()` 落地，判定天然成立 ✓。

## 3. 顺带补强的实施细节（写进开发规划）

- Phase 0：全局开关走 `django-environ` 落地；
- Phase 1：菜单入口**提前**（看板是 Phase 1 唯一对外入口，不能等到 Phase 3）；新增「新建批次」；
- Phase 1 验收新增两个用例：**D · manual 同样被拦**、**E · 开关旁路**；
- Phase 2：加成员/移除成员、`select_for_update()` 并发控制、删除后重排、环提示；
- Phase 4：发布记录里写明开关取值，**救火路径进 runbook**（改 `.env` → 重启 gunicorn 与 qcluster → 卡点旁路）。

## 4. 架构图同步（AGENTS.md 硬规则 8：架构图与代码同 commit）

架构图与流程图随本次评审同步更新：页面层补「新建 · 加成员」、批次服务层标题标注「卡点受全局开关控制」、
`reorder` 标注加锁、`views` 补加成员、流程图执行入口改为「人工 auto / manual / 定时到点」、
人工路径补「manual 同样被拦 · 不置 finish」、图↔代码对应表补「全局开关」「加成员/移除成员」两行。
改后用浏览器实拍核对，无压线、无裁切。

## 5. 结论

- 设计**原本有 6 处缺口**（其中 1 条是代码级确认的绕过路径），已全部补进设计稿与开发规划；
- 补齐后设计可进入开发；
- 按项目分阶段闸口约定，**Phase 0 开工前需先确认**；本次评审**未动任何产品代码**。
