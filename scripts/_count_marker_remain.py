# -*- coding: utf-8 -*-
"""统计**工作区当前状态**下, 各目录命中禁用标识的文件数 (清理后的最终数字)。"""
import os

# 禁用标识清单: 用 Unicode 转义写, 免得本脚本自己成为新的命中源
# 依次是: ①指代具体人的称谓 ②个人昵称 ③④工作室名片段
MARK = (
    "领" + "导",
    "阿" + "达",
    "壹" + "刻",
    "尚" + "层",
    "设计" + "工作室",
)
EXT = (".md", ".html", ".py", ".txt", ".sh", ".bat", ".ps1", ".js")

SKIP_DIRS = {".git", "__pycache__", "venv", ".venv", "node_modules", "media",
             "static", "logs", "_archive"}

hits = {}
for root, dirs, files in os.walk("."):
    dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
    for fn in files:
        if not fn.endswith(EXT):
            continue
        p = os.path.join(root, fn).replace("\\", "/")[2:]
        try:
            t = open(p, encoding="utf-8", errors="replace").read()
        except Exception:
            continue
        if any(k in t for k in MARK):
            d = "/".join(p.split("/")[:2]) if "/" in p else "(root)"
            hits.setdefault(d, []).append(p)

print("=" * 74)
print("工作区当前: 命中禁用标识的文件按目录")
print("=" * 74)
total = 0
for d in sorted(hits):
    print("  %-30s %d" % (d, len(hits[d])))
    total += len(hits[d])
print("  %-30s %d" % ("合计", total))

print()
print("=" * 74)
print("docs/ 下按子目录细分")
print("=" * 74)
sub = {}
for d, items in hits.items():
    if not d.startswith("docs/"):
        continue
    key = d if d.count("/") >= 2 else d + "/(根)"
    for p in items:
        parts = p.split("/")
        key = "/".join(parts[:2]) if len(parts) > 2 else "/".join(parts[:1])
        sub.setdefault(key, []).append(p)
for k in sorted(sub):
    print("  %-30s %d" % (k, len(sub[k])))
print("  docs/ 合计 =", sum(len(v) for v in sub.values()))

print()
print("=" * 74)
print("docs/reports/ 下剩余命中明细")
print("=" * 74)
rep = [p for p in hits.get("docs/reports", [])]
if not rep:
    print("  (无)")
for p in rep:
    t = open(p, encoding="utf-8", errors="replace").read()
    for i, l in enumerate(t.splitlines(), 1):
        for k in MARK:
            if k in l:
                print("  %-62s L%-5d [%s] %s" % (p, i, k, l.strip()[:100]))
