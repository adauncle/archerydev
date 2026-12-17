# -*- coding: utf-8 -*-
"""一次查清两件事:
  A. 12 个 12 月 changelog 的引入 commit + 是否已发 110 prod (+ 上线记录里的 commit)
  B. docs/reports/2026-09-18_* 那 7 个待提交删除文件的性质 (是否含身份标识 / 是否被别的文档取代)
"""
import re
import subprocess

print("=" * 78)
print("A. 12 个 12 月 changelog")
print("=" * 78)

files = subprocess.run(
    ["git", "ls-files", "docs/changelogs/"], capture_output=True
).stdout.decode("utf-8").splitlines()
dec = sorted(f for f in files if re.match(r"docs/changelogs/2026-12-", f))
print("12 月 changelog 共 %d 个\n" % len(dec))

for f in dec:
    # 引入 commit
    log = subprocess.run(
        ["git", "log", "--diff-filter=A", "--format=%h %ad", "--date=short", "--", f],
        capture_output=True,
    ).stdout.decode("utf-8").strip()
    body = open(f, encoding="utf-8").read()
    # 上线记录章节
    m = re.search(r"#{2,3}[^\n]*上线记录[^\n]*\n(.{0,1200})", body, re.S)
    sec = m.group(1) if m else ""
    # 上线记录里出现的 commit hash
    hashes = re.findall(r"\b([0-9a-f]{7})\b", sec)
    hashes = [h for h in hashes if h not in ("0000000",)]
    print("%-72s" % f.replace("docs/changelogs/", ""))
    print("   引入 commit : %s" % (log or "(未找到)"))
    print("   有上线记录  : %s" % ("是" if m else "否"))
    if hashes:
        print("   上线记录里的 hash: %s" % ", ".join(dict.fromkeys(hashes[:6])))

print()
print("=" * 78)
print("B. docs/reports/2026-09-18_* —— 7 个待提交删除文件")
print("=" * 78)
rep = subprocess.run(
    ["git", "ls-files", "docs/reports/"], capture_output=True
).stdout.decode("utf-8").splitlines()
old = [f for f in rep if "2026-09-18" in f]

MARKERS = ["阿" + "达", "壹" + "刻", "尚" + "层", "设计" + "工作室",
           "领" + "导", "👤", "用户:", "维护方"]
for f in old:
    raw = subprocess.run(["git", "show", "HEAD:%s" % f], capture_output=True).stdout
    try:
        txt = raw.decode("utf-8")
    except UnicodeDecodeError:
        txt = raw.decode("utf-8", errors="replace")
    hits = [k for k in MARKERS if k in txt]
    head = " | ".join(
        ln.strip() for ln in txt.splitlines()[:40] if ln.strip()
    )[:150]
    print()
    print("  %s" % f)
    print("     size=%d bytes  行数=%d" % (len(raw), len(txt.splitlines())))
    print("     身份标识命中: %s" % (", ".join(hits) if hits else "(无)"))
    print("     开头: %s" % head)

print()
print("=" * 78)
print("B2. 这 7 个文件是否被同目录其它文档取代 / 是否被引用")
print("=" * 78)
for f in old:
    base = f.split("/")[-1]
    stem = base.rsplit(".", 1)[0]
    # 去掉版本号后缀再找近似名
    key = re.sub(r"^2026-09-18_", "", stem)
    near = [
        g for g in rep
        if g != f and key[:12] in g.replace("2026-09-18_", "")
    ]
    print("  %s" % base)
    print("     同目录近似文件: %s" % (near if near else "(无)"))
    refs = subprocess.run(
        ["git", "grep", "-l", key, "--", "docs/", "scripts/", "common/", "sql/"],
        capture_output=True,
    ).stdout.decode("utf-8").strip().splitlines()
    print("     全仓引用该关键词的文件: %s" % (refs if refs else "(无)"))
