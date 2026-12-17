# -*- coding: utf-8 -*-
"""核对 troubleshooting.md 的按时间索引表覆盖率:
所有 docs/changelogs/*.md 是否都在表里 (不只是 12 月)。
"""
import re
import subprocess


def git(*args):
    raw = subprocess.run(["git"] + list(args), capture_output=True).stdout
    return raw.decode("utf-8", errors="replace")


txt = open("docs/troubleshooting.md", encoding="utf-8").read()

# 表里列出的 changelog 文件名
listed = set(re.findall(r"`(2026-\d\d-\d\d_[^`]+\.md)`", txt))

allfiles = [
    p.split("/")[-1]
    for p in git("ls-files", "-z", "--", "docs/changelogs/").split("\0")
    if p and p.endswith(".md")
]

missing = sorted(set(allfiles) - listed)
extra = sorted(listed - set(allfiles))

print("=" * 74)
print("docs/changelogs 下已跟踪 md 共 %d 个" % len(allfiles))
print("索引表里列出的共 %d 个" % len(listed))
print("=" * 74)
print()
print("缺 %d 个:" % len(missing))
for m in missing:
    print("   ", m)
print()
print("表里有、但目录里没有的 %d 个:" % len(extra))
for e in extra:
    print("   ", e)
