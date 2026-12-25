# 上线工单顺序（上线批次）—— 开发规划（置顶）

- 日期：2026-12-25
- 类型：文档（**无产品代码改动**）
- 影响面：`docs/designs/`（4 个文件：新增 1、修改 3）
- 触发场景：用户要求「置顶详细设计的开发规划」
- 关联：`docs/designs/2026-12-18_workflow-exec-order-dev-plan.md`（新增，权威规划）
- 关联：`docs/designs/2026-12-18_workflow-exec-order-design.md`（新增 §0 置顶；§9 改为指针）
- 关联：`docs/changelogs/2026-12-25_workflow-exec-order-arch-diagram.md`（架构图落盘）

---

## 1. 做了什么

| # | 动作 | 文件 |
|---|------|------|
| 1 | 新增**开发规划**（权威文件）：阶段拆分、依赖关系、每阶段任务清单、文件落位、上游文件影响、验收步骤、验证手段矩阵、实施层风险、开工自检清单 | `docs/designs/2026-12-18_workflow-exec-order-dev-plan.md` |
| 2 | 设计稿**置顶** §0「开发规划（置顶）」：阶段速览表 + 指向权威文件 | `2026-12-18_workflow-exec-order-design.md` |
| 3 | 设计稿 §9「落地路径」改为**指针**（阶段表保留，详细清单不再两处维护） | 同上 |
| 4 | 设计速览页**置顶**卡片：阶段速览表 + 规划文件链接 | `2026-12-18_workflow-exec-order-design.html` |
| 5 | 架构图页头加「开发规划（置顶）」链接 | `2026-12-18_workflow-exec-order-diagram.html` |

## 2. 为什么这么组织（单点权威）

```
开发规划 dev-plan.md   ← 开发规划的**唯一权威来源**（任务清单 / 落位 / 验收 / 风险 / 自检）
详细设计 design.md     ← 完整规格（问题 / 模型 / 算法 / 拦截点 / 权限 / 风险 / 决策）
架构图   diagram.html  ← 结构与流向的唯一权威来源
速览页   design.html   ← 只做速览，链接上面三份，不重复维护
```

- **详细规格**留在设计稿，**怎么干**留在规划文件 —— 两者职责不重叠；
- 速览页与架构图页都把规划**置顶**在最前面，读者打开任何一份都能立刻看到"下一步做什么"。

## 3. 规划要点（摘要，详见规划文件）

| 阶段 | 交付 | 验证 | 前置 |
|---|---|---|---|
| Phase 0 | 数据模型 + migration + admin + app 骨架 | pytest + dev migrate | — |
| Phase 1 | strict 卡点 + 只读看板 + 详情页区块 + **定时到点被卡路径** | 134 dev 端到端 | Phase 0 |
| Phase 2 | 顺序调整 + 插队豁免 + 留痕 + 通知 | dev 端到端 + pytest | Phase 1 |
| Phase 3 | 工单列表页两列 + 批次筛选 + 菜单 + 权限 | dev UI 验证 | Phase 1 |
| Phase 4 | 110 prod 发布 | 只读预检 → 授权 → 发布 → 冒烟 | Phase 2 + 3 |

依赖：`Phase 0 → Phase 1 →（Phase 2 / Phase 3 可并行）→ Phase 4`。

规划里写明的实施层约束：

- **上游文件影响**已逐个列出（`sql/sql_workflow.py`、`sql/utils/execute_sql.py`、
  `sql/templates/detail.html`、`sql/templates/sqlworkflow.html`），
  每处都要加 `## CUSTOM-MODIFIED` 注释头；
- **零侵入**用例必须守住：不在批次里的工单，执行路径与改动前完全一致；
- **定时被卡不 raise**（否则 django-q 任务失败后不回写，状态永远停在 `workflow_timingtask`）；
- 验证矩阵明确分工：134 dev 真跑 / 浏览器 E2E / prod 只读预检 + 冒烟。

## 4. 边界

- 本次**只落文档**，没有任何产品代码改动；
- 功能仍处于「**设计稿待评审、尚未开工**」状态；
- 按分阶段闸口约定，**Phase 0 开工前需先确认**。
