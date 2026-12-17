# -*- coding: utf-8 -*-
"""核对:
  1. troubleshooting 索引表里 "已发 110 prod（hash）" 的 hash 是不是该 changelog 的引入 commit
  2. 12 个 12 月 changelog 的 prod 上线记录原文 (提取状态文案)
  3. docs/ 下还剩多少文件命中禁用标识 (个人昵称 / 工作室名 / 指代具体人的称谓) —— 评估删除范围
"""
import re
import subprocess


def git(*args):
    raw = subprocess.run(["git"] + list(args), capture_output=True).stdout
    return raw.decode("utf-8", errors="replace")


def intro_commit(path):
    out = git("log", "--diff-filter=A", "--format=%h", "--", path).strip()
    return out.splitlines()[0] if out else "?"


print("=" * 78)
print("[1] 索引表惯例核对: 表里写的 hash vs 该 changelog 的引入 commit")
print("=" * 78)
for f in [
    "docs/changelogs/2026-11-10_dba-bug-54-ghost-proxy-port-to-replica.md",
    "docs/changelogs/2026-11-10_dba-bug-57-writable-node-misjudged-as-replica.md",
    "docs/changelogs/2026-11-02_sql-export-audit-group-pick-fix.md",
    "docs/changelogs/2026-10-28_raccoonx-phase0-results.md",
]:
    print("  %-72s 引入 commit = %s" % (f.split("/")[-1], intro_commit(f)))
print("  索引表里对应写的: 436ff55 / 72161f9 / 43ec0fe+fba18cb")
print("  (43ec0fe+fba18cb 是两个 commit, 说明表里写的是**该 changelog 相关的 commit**,")
print("   单个时通常就是引入 commit)")

print()
print("=" * 78)
print("[2] 12 个 12 月 changelog 的 prod 上线记录原文")
print("=" * 78)
dec = sorted(
    p for p in git("ls-files", "-z", "--", "docs/changelogs/").split("\0")
    if p and re.match(r"docs/changelogs/2026-12-", p)
)
for f in dec:
    txt = open(f, encoding="utf-8").read()
    ic = intro_commit(f)
    # 找 prod 章节标题 (上线记录 / 发布记录 / 110 prod)
    titles = re.findall(r"^#{2,4}[^\n]*(上线记录|发布记录|110 prod)[^\n]*$", txt, re.M)
    print()
    print("  %s" % f.split("/")[-1])
    print("     引入 commit = %s" % ic)
    print("     prod 章节标题 = %s" % (titles[:3] if titles else "(无)"))

print()
print("=" * 78)
print("[3] docs/ 下命中禁用标识的文件 (个人昵称 / 工作室名 / 指代具体人的称谓)")
print("=" * 78)
MARKERS = ["阿" + "达", "壹" + "刻", "尚" + "层", "设计" + "工作室", "领" + "导"]
all_docs = [p for p in git("ls-files", "-z", "--", "docs/").split("\0") if p]
hit = {}
for f in all_docs:
    raw = git("show", "HEAD:%s" % f)
    txt = raw
    ks = [k for k in MARKERS if k in txt]
    if ks:
        hit[f] = ks
print("  docs/ 下已跟踪文件总数 = %d" % len(all_docs))
print("  命中禁用标识的文件数 = %d" % len(hit))
print()
buckets = {}
for f, ks in hit.items():
    ext = f.rsplit(".", 1)[-1]
    d = f.split("/")[1] if "/" in f else "-"
    buckets.setdefault((d, ext), []).append((f, ks))
for (d, ext), items in sorted(buckets.items()):
    print("  %-12s %-6s %d 个" % (d, ext, len(items)))
print()
print("  === 逐个明细 ===")
for f in sorted(hit):
    print("    %-80s %s" % (f.replace("docs/", ""), ",".join(hit[f])))
