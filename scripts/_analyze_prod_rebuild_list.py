# -*- coding: utf-8 -*-
"""分析 prod 上 /gh_ost/rebuild/list/ 的历史返回码 (回答"prod 到底坏没坏")。

用法: python scripts/_analyze_prod_rebuild_list.py <logfile>
"""
import collections
import re
import sys

path = sys.argv[1]
raw = open(path, "rb").read()
# PowerShell 5.1 的 `>` 重定向写的是 UTF-16LE, 这里自动识别
for enc in ("utf-8-sig", "utf-16", "utf-16-le"):
    try:
        text = raw.decode(enc)
        if "rebuild/list" in text:
            break
    except Exception:  # noqa: BLE001
        continue
else:
    print("❌ 没能解出文本 (前 40 bytes: %r)" % raw[:40])
    raise SystemExit(1)

rows = []
for line in text.splitlines():
    m = re.search(r'GET /gh_ost/rebuild/list/[^ ]* HTTP/1\.1" (\d+) (\d+)', line)
    inst = re.search(r"instance_id=(\d+)", line)
    if m:
        rows.append((line[:15], inst.group(1) if inst else "?", m.group(1), m.group(2)))

print("总请求数: %d" % len(rows))
c = collections.Counter((r[1], r[2]) for r in rows)
print()
print("按 (instance, status) 汇总:")
for (inst, st), n in sorted(c.items(), key=lambda x: (x[0][1], -x[1])):
    print("  instance=%-4s status=%-4s x%d" % (inst, st, n))
print()
print("时间线:")
for r in rows:
    print("  %s instance=%-4s status=%-4s bytes=%s" % r)
