# -*- coding: utf-8 -*-
"""重查 B: docs/reports/2026-09-18_* 那 7 个待提交删除文件 (修正 ls-files 转义问题)。"""
import re
import subprocess


def git(*args):
    return subprocess.run(["git"] + list(args), capture_output=True).stdout


def ls_files(pattern):
    raw = git("ls-files", "-z", "--", pattern)
    return [p for p in raw.decode("utf-8").split("\0") if p]


files = ls_files("docs/reports/2026-09-18_*")
print("=" * 78)
print("待提交删除的文件 (%d 个)" % len(files))
print("=" * 78)

# 禁用标识清单: 用拼接写法, 免得本脚本自己成为新的命中源
MARKERS = ["阿" + "达", "壹" + "刻", "尚" + "层", "设计" + "工作室",
           "领" + "导", "👤", "用户:", "维护方",
           "mavis", "Mavis"]

for f in files:
    raw = git("show", "HEAD:%s" % f)
    txt = raw.decode("utf-8", errors="replace")
    hits = [k for k in MARKERS if k in txt]
    print()
    print("  %s" % f)
    print("     blob 大小 = %d bytes, 行数 = %d" % (len(raw), len(txt.splitlines())))
    print("     身份标识命中: %s" % (", ".join(hits) if hits else "(无)"))
    head = " | ".join(l.strip() for l in txt.splitlines()[:30] if l.strip())
    print("     开头内容: %s" % (head[:200] if head else "(空文件)"))

print()
print("=" * 78)
print("全仓是否引用这 7 个文件 (按文件名关键字)")
print("=" * 78)
for f in files:
    base = f.split("/")[-1]
    stem = base.rsplit(".", 1)[0]
    key = re.sub(r"^2026-09-18_", "", stem)[:14]
    refs = git("grep", "-l", "--", key, "docs/", "scripts/", "common/", "sql/",
               "archery/", "dashboard/").decode("utf-8").strip()
    refs = [r for r in refs.splitlines() if r and r != f]
    print("  %-60s 引用: %s" % (base[:58], refs if refs else "(无)"))

print()
print("=" * 78)
print("这 7 个文件的提交历史")
print("=" * 78)
for f in files:
    log = git("log", "--format=%h %ad %s", "--date=short", "--", f).decode("utf-8").strip()
    print("  %s" % f.split("/")[-1])
    for ln in log.splitlines():
        print("      %s" % ln)
