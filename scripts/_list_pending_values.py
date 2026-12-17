# -*- coding: utf-8 -*-
"""列出全仓**待脱敏**的真实生产数据值 (已剔除人工确认的误报/构造值)。

输出: 每个唯一值 -> 出现文件与次数, 供写映射表。
"""
import io
import re
import subprocess
from collections import OrderedDict

MOBILE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
PLATE = re.compile(
    r"[鲁苏沪京浙粤川冀豫津渝闽赣皖湘鄂晋陕辽吉黑琼宁新青藏蒙][A-Z][A-Z0-9]{4,5}"
)
LONG = re.compile(r"(?<!\d)\d{16,}(?!\d)")

# 人工确认的**误报 / 构造值 / 库常量 / 测量值** —— 不脱敏
ALLOW = {
    "18888888888", "18888888889",          # 8888 明显构造
    "9007199254740991", "9007199254740992", "9007199254740993",
    "999999999999999", "1000000000000000", "30000000000000004",
    "7976931348623157", "562949953421311", "8639968443048000",
    "72057594037927940",
    "140936970243000", "113539379455000",  # performance_schema TIMER_WAIT 测量值
    "14840007772", "14387601422",          # sha256 哈希里的巧合子串
    "440936970243000",                     # 已脱敏后的新值
}
# 第三方库里的大常量 (common/static/**)
SKIP_PREFIX = ("common/static/",)

tracked = subprocess.run(["git", "ls-files", "-z"], capture_output=True).stdout
tracked = [p for p in tracked.decode("utf-8", errors="replace").split("\0") if p]

hits = OrderedDict()
for f in sorted(tracked):
    if f.startswith(SKIP_PREFIX) or not f.endswith(
            (".py", ".md", ".html", ".txt", ".sh", ".bat", ".ps1")):
        continue
    try:
        text = io.open(f, encoding="utf-8", errors="replace").read()
    except Exception:
        continue
    for kind, pat in (("手机号", MOBILE), ("车牌", PLATE), ("长数字", LONG)):
        for m in pat.finditer(text):
            v = m.group(0)
            if v in ALLOW:
                continue
            hits.setdefault(v, {"kind": kind, "files": OrderedDict()})
            hits[v]["files"][f] = hits[v]["files"].get(f, 0) + 1

print("=" * 78)
print("待脱敏的唯一值: %d 个" % len(hits))
print("=" * 78)
for v, info in hits.items():
    print()
    print("%-24s [%s]" % (v, info["kind"]))
    for f, n in info["files"].items():
        print("      x%-3d %s" % (n, f))
