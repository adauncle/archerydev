# -*- coding: utf-8 -*-
"""A/B 对比: 2026-12-14 改动前后, 翻译层对「MODIFY + ADD COLUMN 混合 ALTER」的处理。

用法: python scripts/_ab_doris_add_column_dup.py
"""
import io
import subprocess
import sys

OLD_REV = "809e565^"

NEW = "sql/extensions/ddl_sync/services/sync_trigger.py"

MARKERS = [
    ("有 _DORIS_MODIFY_COLUMN_STMT_RE 定义", "_DORIS_MODIFY_COLUMN_STMT_RE = re.compile"),
    ("有 1b. MODIFY COLUMN 分支", "--- 1b. MODIFY COLUMN"),
    ("有 clause = ADD COLUMN + kept", 'clause = "ADD COLUMN " + ", ".join(kept)'),
    ("有 _handle_doris_modify_column", "def _handle_doris_modify_column"),
]


def git_show(rev, path):
    p = subprocess.run(["git", "show", "%s:%s" % (rev, path)], capture_output=True)
    if p.returncode != 0:
        return None
    return p.stdout.decode("utf-8")


def report(tag, txt):
    print("=== %s ===" % tag)
    if txt is None:
        print("  (取不到)")
        return
    for label, marker in MARKERS:
        print("  [%s] %s" % ("有" if marker in txt else "无", label))


if __name__ == "__main__":
    old = git_show(OLD_REV, NEW)
    with io.open(NEW, encoding="utf-8") as f:
        new = f.read()
    report("OLD (%s = 2026-12-14 改动前)" % OLD_REV, old)
    report("NEW (HEAD = 2026-12-14 改动后)", new)
    print("=== 结论 ===")
    if old is not None and "_DORIS_MODIFY_COLUMN_STMT_RE = re.compile" not in old \
            and "_DORIS_MODIFY_COLUMN_STMT_RE = re.compile" in new:
        print("  → MODIFY 分支是 2026-12-14 新加的: 改动前这类 ALTER 整条被跳过,")
        print("    改动后进入 add_column 转换路径 -> kept 片段带字面量 ADD COLUMN")
        print("    -> 外层再拼一次 -> ADD COLUMN ADD COLUMN")
    sys.exit(0)
