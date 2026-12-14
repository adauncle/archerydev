# -*- coding: utf-8 -*-
"""修正 _DORIS_MODIFY_COLUMN_STMT_RE —— schema 片段的量词位置抄错了 (分组不平衡)"""
import io
import sys

PATH = r"G:\MiniMax工作空间\archery_dev\sql\extensions\ddl_sync\services\sync_trigger.py"

with io.open(PATH, "rb") as f:
    text = f.read().decode("utf-8").replace("\r\n", "\n")

OLD = (
    '    r"^\\s*ALTER\\s+TABLE\\s+`?(?P<schema>[^`\\s.()]+(?:\\.`?[^`\\s.()]+`?\\.)?`?"\n'
    '    r"`?(?P<table>[^`\\s(]+)`?\\s+(?P<coldef>MODIFY\\s+(?:COLUMN\\s+)?.+)$",\n'
)
NEW = (
    '    r"^\\s*ALTER\\s+TABLE\\s+`?(?P<schema>[^`\\s.()]+(?:\\.`?[^`\\s.()]+`?)?`?\\.)?`?"\n'
    '    r"`?(?P<table>[^`\\s(]+)`?\\s+(?P<coldef>MODIFY\\s+(?:COLUMN\\s+)?.+)$",\n'
)

if text.count(OLD) != 1:
    print("!! 锚点命中 %d 次" % text.count(OLD))
    sys.exit(1)
text = text.replace(OLD, NEW)
print("OK 修正 schema 片段")

out = text.replace("\n", "\r\n").encode("utf-8")
with io.open(PATH, "wb") as f:
    f.write(out)
print("写入完成 %d bytes / CRLF=%d" % (len(out), out.count(b"\r\n")))
