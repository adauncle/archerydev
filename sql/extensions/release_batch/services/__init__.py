# -*- coding: utf-8 -*-
"""上线批次 services 包。

## CUSTOM-MODIFIED: 2026-12-25 新增 @ mavis
## CUSTOM-MODIFIED: 2026-12-28 补 Phase 2 的 reorder / notify @ mavis
## CUSTOM-MODIFIED: 2026-12-28 补 Phase 3 的 listview @ mavis
## 关联变更: docs/changelogs/2026-12-25_workflow-exec-order-phase1.md
## 关联变更: docs/changelogs/2026-12-28_workflow-exec-order-phase2.md
## 关联变更: docs/changelogs/2026-12-28_workflow-exec-order-phase3.md

- ``gate``    —— 顺序卡点判定（本功能的核心）
- ``board``   —— 看板 / 工单详情页区块的取数（可见范围、跨组打码、批次上下文）
- ``reorder`` —— Phase 2 写操作（加成员 / 移除成员 / 整段重排 / 插队豁免 / 中止 / 策略）
- ``notify``  —— Phase 2 通知（收件人解析 + 文案构造；通道在 ``sql/notify.py``）
- ``listview`` —— Phase 3 工单列表页的两列与批次筛选取数
"""

from . import board, gate, listview, notify, reorder  # noqa: F401

__all__ = ["board", "gate", "listview", "notify", "reorder"]
