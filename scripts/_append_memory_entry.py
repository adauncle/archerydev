# -*- coding: utf-8 -*-
"""把一条 memory entry 追加到 MEMORY.md 末尾 (CRLF, UTF-8 无 BOM)。

沿用 MEMORY.md 现有格式: 条目之间用 3 个换行分隔。
"""
import io
import sys

MEM = r"C:\Users\hly\.minimax\agents\mavis\memory\MEMORY.md"
SRC = sys.argv[1]

entry = io.open(SRC, encoding="utf-8").read().replace("\r\n", "\n").strip("\n")
entry = entry.replace("\n", "\r\n")

raw = io.open(MEM, "rb").read()
assert raw[:3] != b"\xef\xbb\xbf", "MEMORY.md 有 BOM, 停下来人工确认"
assert b"\r\n" in raw, "MEMORY.md 不是 CRLF, 停下来人工确认"

if entry.encode("utf-8") in raw:
    print("同一条 entry 已存在, 未重复追加")
    sys.exit(0)

body = raw.decode("utf-8")
tail = body[-6:].replace("\r\n", "|")
if not body.endswith("\r\n"):
    body += "\r\n"
body += "\r\n\r\n" + entry + "\r\n"

io.open(MEM, "wb").write(body.encode("utf-8"))

after = io.open(MEM, "rb").read()
print("追加前 %d bytes -> 追加后 %d bytes (增量 %d)" % (len(raw), len(after), len(after) - len(raw)))
print("换行检查: crlf=%d lf=%d (应相等) bom=%s"
      % (after.count(b"\r\n"), after.count(b"\n"), after[:3] == b"\xef\xbb\xbf"))
print("尾部: %r" % after[-90:])
