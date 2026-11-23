# -*- coding: utf-8 -*-
"""生成 scripts/_phase3_manifest.py —— Phase 3 的静态清单数据。

输入: scripts/_phase3_prefix_map.json (由 _phase3_probe_prefix_map.py 在 110 prod 只读扫描产出)
输出: scripts/_phase3_manifest.py (纯数据, 无逻辑, 可人工评审 / git diff)

清单内容:
    1. PREFIX_TO_LIB  —— Doris 库简称 -> 源业务库 (投票法反推, 带票数)
    2. NEW_PREFIXES   —— 本轮新增的 11 个简称 (accard/bill 已配, 不动)
    3. WHITELIST      —— 简称 -> {源表名: 目标 Doris 表名} (161 行)

为什么清单要落成静态文件而不是每次现场反解:
    - 库简称**不可机械推导** (agcy -> hly_etc_agency), 必须显式配;
    - 静态文件可评审、可 diff、可回溯 —— 谁在什么时候把哪张表加进白名单, 一眼可查;
    - 现场反解的结果仍然会在 apply 前跟静态清单**逐行对账**, 一旦漂移立刻报错。
"""
import io
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "_phase3_prefix_map.json")
DST = os.path.join(HERE, "_phase3_manifest.py")

# 已配的两个 Doris 库对, 本轮不动
ALREADY_CONFIGURED = ("accard", "bill")

with io.open(SRC, encoding="utf-8") as f:
    data = json.load(f)

prefixes = data["prefixes"]
libs = data["libs"]

# ---------- 1. 简称 -> 源库 (取票数最高的那个, 必须全票) ----------
prefix_to_lib = {}
votes = {}
for pref, d in prefixes.items():
    ranked = sorted(d["libs"].items(), key=lambda x: (-x[1], x[0]))
    if not ranked:
        raise SystemExit("前缀 %s 反查不到源库, 拒绝生成清单" % pref)
    top_lib, top_votes = ranked[0]
    total = d["count"]
    if top_votes != total:
        raise SystemExit(
            "前缀 %s 票数不统一: %s (最高 %s=%d / 共 %d)"
            % (pref, ranked, top_lib, top_votes, total)
        )
    prefix_to_lib[pref] = top_lib
    votes[pref] = {"winner": top_lib, "votes": top_votes, "total": total,
                   "others": {k: v for k, v in ranked[1:] if v}}

# ---------- 2. 白名单 ----------
whitelist = {}
for pref, d in prefixes.items():
    whitelist[pref] = dict(sorted(d["tables"].items()))

new_prefixes = [p for p in sorted(prefixes) if p not in ALREADY_CONFIGURED]

# ---------- 3. 渲染 ----------
out = io.StringIO()
out.write("# -*- coding: utf-8 -*-\n")
out.write('"""Phase 3 静态清单 —— 11 个新 Doris 库对 + 161 行白名单。\n\n')
out.write("本文件是**纯数据**, 由 scripts/_phase3_gen_manifest.py 从\n")
out.write("scripts/_phase3_prefix_map.json (110 prod 只读扫描) 生成。\n\n")
out.write("生成时间: 2026-11-23\n")
out.write("源数据: Doris ods 库 334 张表 + 19 个 MySQL 业务库全量表名\n")
out.write("反解规则: ods_<库简称>_<源表名>_<后缀>  ->  <源表名>\n")
out.write("库简称归属: 投票法 (该简称的源表名在哪个业务库里真实存在)\n")
out.write("            —— 13 个简称全部全票命中, 与人工口径一致\n\n")
out.write("⚠ 不要手改本文件: 改了下次重新生成会被覆盖。\n")
out.write("   要增删表, 走 scripts/_phase3_doris_pairs.py --apply 写数据库, 或先改生成源。\n")
out.write('"""\n\n')
out.write("# Doris 目标库名 (Doris 实例的 ods 库)\n")
out.write("DORIS_TARGET_DB = %r\n\n" % data["target_db"])

out.write("# 库简称 -> 源业务库\n")
out.write("# (投票法反推: 简称的每张源表都真实存在于该业务库; 13/13 全票)\n")
out.write("PREFIX_TO_LIB = {\n")
for pref in sorted(prefix_to_lib):
    v = votes[pref]
    extra = ""
    if v["others"]:
        extra = "   # 同名表也存在于: %s (票数 %s)" % (
            ", ".join("%s=%d" % (k, n) for k, n in sorted(v["others"].items())),
            "/".join(str(n) for _, n in sorted(v["others"].items(), key=lambda x: -x[1])),
        )
    out.write("    %-8r: %r,%s\n" % (pref, prefix_to_lib[pref], extra))
out.write("}\n\n")

out.write("# 本轮新增的简称 (accard / bill 已配好, 本轮不动)\n")
out.write("NEW_PREFIXES = [\n")
for pref in new_prefixes:
    out.write("    %r,   # -> %s (%d 张)\n" % (pref, prefix_to_lib[pref], prefixes[pref]["count"]))
out.write("]\n\n")

out.write("# 简称 -> {源表名: 目标 Doris 表名}\n")
out.write("# 白名单 = 同步范围 (DBA-bug-49: 不在白名单 -> 不同步)\n")
out.write("WHITELIST = {\n")
total = 0
for pref in new_prefixes:
    d = whitelist[pref]
    total += len(d)
    out.write("    %r: {   # %s, %d 张\n" % (pref, prefix_to_lib[pref], len(d)))
    for src, tgt in sorted(d.items()):
        out.write("        %r: %r,\n" % (src, tgt))
    out.write("    },\n")
out.write("}\n\n")

out.write("# 新增白名单总行数\n")
out.write("NEW_WHITELIST_ROWS = %d\n" % total)

with io.open(DST, "w", encoding="utf-8", newline="\n") as f:
    f.write(out.getvalue())

print("已生成: %s" % DST)
print("  PREFIX_TO_LIB  %d 条" % len(prefix_to_lib))
print("  NEW_PREFIXES   %d 条 -> %s" % (len(new_prefixes), new_prefixes))
print("  WHITELIST      %d 行" % total)
print("")
print("简称 -> 源库 (全票):")
for pref in sorted(prefix_to_lib, key=lambda k: -prefixes[k]["count"]):
    mark = "已配" if pref in ALREADY_CONFIGURED else "待配"
    print("  %-8s %-22s %3d 张  %s" % (pref, prefix_to_lib[pref], prefixes[pref]["count"], mark))
