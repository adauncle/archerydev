# -*- coding: utf-8 -*-
"""回填 E8 changelog §5.5 全仓回归数字。"""
import io

P = "docs/changelogs/2026-11-23_ddl-sync-detail-reason-and-table.md"

OLD = """### 5.5 全仓回归

见本文件提交记录。
""".encode("utf-8")

NEW = """### 5.5 全仓回归（134 dev）

- **611 passed / 7 failed / 11 deselected**（`--deselect tests/test_sql_inspect_tasks.py`）
- 7 个 failed 全在 `tests/test_dingtalk_oa_integration.py` 与 `tests/test_dingtalk_person_notifier.py`，
  报错是 `ext_group_dingtalk_auditor` 外键 1452 —— **钉钉 OA 线既有测试夹具 bug**，
  与本次改动无关，与 E6 基线记录的完全同款 7 条
- 数字对账：E6 基线 594 + 本次新增 17 = **611**，完全吻合
""".encode("utf-8")

d = io.open(P, "rb").read()
assert d.count(OLD) == 1, "命中数=%d" % d.count(OLD)
d = d.replace(OLD, NEW)
io.open(P, "wb").write(d)
print("OK: §5.5 回填完成, bytes=%d" % len(d))
