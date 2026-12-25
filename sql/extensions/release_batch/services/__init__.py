# -*- coding: utf-8 -*-
"""上线批次 services 包。

## CUSTOM-MODIFIED: 2026-12-25 新增 @ mavis
## 关联变更: docs/changelogs/2026-12-25_workflow-exec-order-phase1.md

- ``gate``  —— 顺序卡点判定（本功能的核心）
- ``board`` —— 看板 / 工单详情页区块的取数（可见范围、跨组打码、批次上下文）
"""

from . import board, gate  # noqa: F401

__all__ = ["board", "gate"]
