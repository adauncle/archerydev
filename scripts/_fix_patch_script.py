# -*- coding: utf-8 -*-
"""一次性修正 _patch_e8_detail.py 的类型混用 (str 段末尾多留了 .encode)。"""
import io

P = "scripts/_patch_e8_detail.py"
s = io.open(P, encoding="utf-8").read()

PAIRS = [
    # NEW2A 末尾
    ('    "    try:" + lf\n).encode("utf-8")\nvw = sub(vw, OLD2A',
     '    "    try:" + lf\n)\nvw = sub(vw, OLD2A'),
    # OLD2B 末尾
    ('    "        )" + lf\n).encode("utf-8")\nNEW2B = OLD2B + (',
     '    "        )" + lf\n)\nNEW2B = OLD2B + ('),
    # NEW2B 末尾
    ('    "            )" + lf\n).encode("utf-8")\nvw = sub(vw, OLD2B',
     '    "            )" + lf\n)\nvw = sub(vw, OLD2B'),
    # OLD2C 末尾
    ('    \'        "ddl_sync_as_source": ddl_sync_as_source,\' + lf\n).encode("utf-8")',
     '    \'        "ddl_sync_as_source": ddl_sync_as_source,\' + lf\n)'),
    # NEW2C 末尾
    ('    \'        "ddl_sync_mirror_count": ddl_sync_mirror_count,\' + lf\n).encode("utf-8")',
     '    \'        "ddl_sync_mirror_count": ddl_sync_mirror_count,\' + lf\n)'),
    # detail.html 段的 c
    ('ht = io.open(HT, "rb").read()\nc = b"\\r\\n"',
     'ht = io.open(HT, "rb").read()\nc = "\\r\\n"'),
    # OLD3 末尾
    ('    "</div>" + c\n).encode("utf-8")\n\nNEW3 = (',
     '    "</div>" + c\n)\n\nNEW3 = ('),
    # NEW3 末尾
    ('    "</div>" + c\n).encode("utf-8")\n\nht = sub(ht, OLD3',
     '    "</div>" + c\n)\n\nht = sub(ht, OLD3'),
]

for old, new in PAIRS:
    n = s.count(old)
    assert n == 1, "命中数=%d for %r" % (n, old[:70])
    s = s.replace(old, new)

# 兜底: 检查还剩哪些 .encode("utf-8")
left = [(i, l) for i, l in enumerate(s.splitlines(), 1) if '.encode("utf-8")' in l]
io.open(P, "w", encoding="utf-8", newline="").write(s)
print("剩余 .encode 行:")
for i, l in left:
    print("  %d: %s" % (i, l.strip()[:90]))
if not left:
    print("  (无)")
