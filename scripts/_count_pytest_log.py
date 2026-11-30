"""从 pytest -qq 日志里统计用例总数 (进度字符计数法)"""
import re
import sys

path = sys.argv[1] if len(sys.argv) > 1 else "/tmp/pt_full.log"
text = open(path, encoding="utf-8", errors="replace").read()

# 进度行形如: "....F.... [ 48%]"
progress = re.findall(r"^([.FsxXEPu]+)\s*\[\s*\d+%\]\s*$", text, re.M)
total = sum(len(p) for p in progress)
counts = {}
for p in progress:
    for ch in p:
        counts[ch] = counts.get(ch, 0) + 1

failed = re.findall(r"^FAILED (.+)$", text, re.M)
print("进度行数 =", len(progress))
print("用例总数 =", total)
print("字符分布 =", counts)
print("FAILED 条数 =", len(failed))
for f in failed:
    print("  -", f)
