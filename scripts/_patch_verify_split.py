# -*- coding: utf-8 -*-
"""补回被吃掉的空行 + 全量 diff 体检 (确认只改了该改的地方)。"""
import difflib
import io

TARGET = "sql/extensions/ddl_sync/services/sync_trigger.py"
BAK = "scripts/_archive/_sync_trigger_pre_comment_first.bak"

data = io.open(TARGET, "rb").read()
old = io.open(BAK, "rb").read()

# ---- 1. 补空行: _split_statements 结尾 -> _extract_all_alters 之间要两空行 ----
NEEDLE = b"    return result\r\n\r\ndef _extract_all_alters(sql_content: str) -> list:"
FIXED = b"    return result\r\n\r\n\r\ndef _extract_all_alters(sql_content: str) -> list:"
assert data.count(NEEDLE) == 1, "needle count=%d" % data.count(NEEDLE)
data = data.replace(NEEDLE, FIXED)
io.open(TARGET, "wb").write(data)
print("BLANK LINE FIXED")

compile(data.decode("utf-8"), TARGET, "exec")
print("COMPILE OK")

# ---- 2. diff 体检 ----
old_lines = old.decode("utf-8").splitlines()
new_lines = data.decode("utf-8").splitlines()
diff = list(difflib.unified_diff(old_lines, new_lines, "old", "new", lineterm="", n=2))
print("=" * 70)
print("DIFF (old %d lines -> new %d lines)" % (len(old_lines), len(new_lines)))
print("=" * 70)
for line in diff:
    print(line)

# ---- 3. 行尾 + 关键不变量 ----
crlf = data.count(b"\r\n")
bare_lf = data.count(b"\n") - crlf
print("")
print("line endings: CRLF=%d bare_LF=%d" % (crlf, bare_lf))
assert bare_lf == 0, "bare LF leaked"
assert data.count(b"comment_first=True") == 1
assert data.count(b"    for cleaned in _split_statements(sql_content):\r\n") == 1
assert data.count(b"def _strip_sql_comment_lines") == 1
assert data.count(b"def _split_statements(sql_content: str, comment_first: bool = False) -> list:") == 1
print("INVARIANTS OK")
