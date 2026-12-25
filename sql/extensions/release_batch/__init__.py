"""上线批次（ReleaseBatch）—— Django app（内部定制）。

## CUSTOM-MODIFIED: 2026-12-25 新增 @ mavis
## 关联设计: docs/designs/2026-12-18_workflow-exec-order-design.md
## 关联规划: docs/designs/2026-12-18_workflow-exec-order-dev-plan.md
## 关联变更: docs/changelogs/2026-12-25_workflow-exec-order-phase0.md

Phase 0 交付：
    1. ReleaseBatch / ReleaseBatchItem / ReleaseBatchLog 三张表
    2. 批次状态**实时派生**（不落库）+ 进度 + "下一个该执行"
    3. 不变式落进模型（唯一约束 / 锁定判定 / 前置成员 / 插队必填原因）

Phase 1 起交付：卡点判定（services/gate.py）、只读看板、详情页区块。
"""

default_app_config = "sql.extensions.release_batch.apps.ReleaseBatchConfig"
