"""RaccoonX 数据库巡检 —— 接入 Archery (Phase 1 · 路 2)

## CUSTOM-MODIFIED: RaccoonX 接入 Archery Phase 1 (路 2) @ 2026-10-29 @ mavis
## 关联设计: docs/designs/2026-10-28_raccoonx-integration-design-v2.md
##           §「Phase 1 路线修订（路 2）」
## 关联 changelog: docs/changelogs/2026-10-29_raccoonx-phase1-implementation.md

RaccoonX 退居「巡检事实来源」, 「缺索引 → CREATE INDEX DDL」由 Archery 侧自算。

核心模块: services/index_advisor.py
唯一数据通道: GET /api/reports (按 inspector token 精确匹配报告名)
"""

default_app_config = "sql.extensions.sql_inspect.apps.SqlInspectConfig"
