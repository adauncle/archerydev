# -*- coding: utf-8 -*-
"""看 changelog 指定行的原始字节（排查 Edit 匹配失败）"""
import sys

f = "docs/changelogs/2026-11-23_ddl-sync-detail-reason-and-table.md"
d = open(f, "rb").read()
lines = d.split(b"\n")
for i in range(240, 258):
    if i < len(lines):
        print("%3d  %r" % (i + 1, lines[i]))
print("---- BOM?", d[:3] == b"\xef\xbb\xbf")
print("---- total lines", len(lines))
