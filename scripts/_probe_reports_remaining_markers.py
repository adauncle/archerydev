# -*- coding: utf-8 -*-
"""列出 docs/reports 下**仍存在**的命中禁用标识的文件, 精确到行号, 供后续处理。"""
import re
import subprocess

MARKERS = ["阿" + "达", "壹" + "刻", "尚" + "层", "设计" + "工作室", "领" + "导"]


def git(*args):
    raw = subprocess.run(["git"] + list(args), capture_output=True).stdout
    return raw.decode("utf-8", errors="replace")


tracked = [p for p in git("ls-files", "-z", "--", "docs/reports/").split("\0") if p]
deleted = set(
    p for p in git("diff", "--name-only", "-z", "--diff-filter=D").split("\0") if p
)

print("=" * 78)
print("docs/reports 下仍存在、且命中禁用标识的文件")
print("=" * 78)
for f in tracked:
    if f in deleted:
        continue  # 已在工作区删除, 本次会提交删除
    txt = git("show", "HEAD:%s" % f)
    hits = [(i + 1, ln.strip()) for i, ln in enumerate(txt.splitlines())
            if any(k in ln for k in MARKERS)]
    if hits:
        print()
        print("  %s   (命中 %d 行)" % (f, len(hits)))
        for ln, s in hits[:8]:
            print("      L%-4d %s" % (ln, s[:140]))
        if len(hits) > 8:
            print("      ... 还有 %d 行" % (len(hits) - 8))

print()
print("=" * 78)
print("本次要提交删除的 7 个文件 —— 命中行统计")
print("=" * 78)
for f in sorted(deleted):
    if not f.startswith("docs/reports/"):
        continue
    txt = git("show", "HEAD:%s" % f)
    hits = [(i + 1, ln) for i, ln in enumerate(txt.splitlines())
            if any(k in ln for k in MARKERS)]
    marks = sorted({k for k in MARKERS if k in txt})
    print()
    print("  %s" % f)
    print("     命中标识 = %s, 命中行数 = %d" % (", ".join(marks), len(hits)))
    for ln, s in hits[:4]:
        print("      L%-4d %s" % (ln, s.strip()[:130]))
    if len(hits) > 4:
        print("      ... 还有 %d 行" % (len(hits) - 4))
