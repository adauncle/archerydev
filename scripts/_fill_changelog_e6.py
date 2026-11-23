# -*- coding: utf-8 -*-
"""回填 changelog §5.4 全仓回归数字 (二进制读写, 断言命中数)。"""
import io

P = "docs/changelogs/2026-11-23_ddl-sync-doris-comment-semicolon.md"

OLD = "### 5.4 \u5168\u4ed3\u56de\u5f52\n\n\u89c1\u672c\u6587\u4ef6\u63d0\u4ea4\u8bb0\u5f55\u3002".encode("utf-8")

NEW = (
    "### 5.4 \u5168\u4ed3\u56de\u5f52\uff08134 dev\uff09\n"
    "\n"
    "- **594 passed / 7 failed / 11 deselected**"
    "\uff08`--deselect tests/test_sql_inspect_tasks.py`\uff09\n"
    "- 7 \u4e2a failed \u5168\u5728 `tests/test_dingtalk_oa_integration.py` \u4e0e "
    "`tests/test_dingtalk_person_notifier.py`\uff0c\n"
    "  \u62a5\u9519\u662f `ext_group_dingtalk_auditor` \u5916\u952e 1452 \u2014\u2014 "
    "**\u9489\u9489 OA \u7ebf\u65e2\u6709\u6d4b\u8bd5\u5939\u5177 bug**\uff0c\n"
    "  \u4e0e\u672c\u6b21\u6539\u52a8\u65e0\u5173\uff0c\u4e0e E3 \u57fa\u7ebf\u8bb0\u5f55\u7684\u5b8c\u5168\u540c\u6b3e 7 \u6761\n"
    "- \u6570\u5b57\u5bf9\u8d26\uff1aE3 \u57fa\u7ebf 556 + E5 \u65b0\u589e 22 + \u672c\u6b21\u65b0\u589e 16 = **594**\uff0c"
    "\u5b8c\u5168\u543b\u5408\n"
).encode("utf-8")

d = io.open(P, "rb").read()
assert d.count(OLD) == 1, "OLD count=%d" % d.count(OLD)
d = d.replace(OLD, NEW)
io.open(P, "wb").write(d)

d2 = io.open(P, "rb").read()
assert d2.count(NEW) == 1, "NEW count=%d" % d2.count(NEW)
assert b"\xe5\x85\xa8\xe4\xbb\x93\xe5\x9b\x9e\xe5\xbd\x92" in d2
print("OK: changelog 5.4 backfilled, bytes=%d, bare_LF=%d"
      % (len(d2), d2.count(b"\n") - d2.count(b"\r\n")))
