# -*- coding: utf-8 -*-
"""逐字符对比: 新增的 MODIFY 语句级正则 vs 既有的 ADD COLUMN 正则 (找出差异)"""
import io
import re

PATH = r"G:\MiniMax工作空间\archery_dev\sql\extensions\ddl_sync\services\sync_trigger.py"
with io.open(PATH, "rb") as f:
    text = f.read().decode("utf-8").replace("\r\n", "\n")


def grab(marker):
    start = text.index(marker)
    # 取到该 re.compile(...) 的结束
    end = text.index(")\n", start)
    block = text[start:end]
    pat = ""
    for ln in block.split("\n"):
        m = re.search(r'r"(.*)"', ln)
        if m:
            pat += m.group(1)
    return block, pat


add_block, add_pat = grab("_DORIS_ADD_COLUMN_RE = re.compile(")
mod_block, mod_pat = grab("_DORIS_MODIFY_COLUMN_STMT_RE = re.compile(")

for name, pat in (("ADD", add_pat), ("MODIFY", mod_pat)):
    try:
        re.compile(pat)
        print("%-7s 编译 OK  长度=%d" % (name, len(pat)))
    except Exception as e:
        print("%-7s 编译 ERR: %s" % (name, e))

print("\n---- ADD pattern repr ----")
print(repr(add_pat))
print("\n---- MODIFY pattern repr ----")
print(repr(mod_pat))

# 逐字符 diff
a, b = add_pat, mod_pat
i = 0
while i < min(len(a), len(b)) and a[i] == b[i]:
    i += 1
print("\n首个差异位置 =", i)
print("  ADD   ...%r" % a[max(0, i - 25):i + 25])
print("  MODIFY...%r" % b[max(0, i - 25):i + 25])
