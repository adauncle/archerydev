# -*- coding: utf-8 -*-
"""修 Doris 翻译层第二步: 拼装处改为**逐个**补 ADD COLUMN 前缀。

⚠ sync_trigger.py 是 CRLF —— 必须二进制读写。

为什么必须和「片段归一化」同时做:
    kept 片段归一化成**裸列定义**之后, 拼装处不能再用 ", ".join(kept) ——
    那样只有第一列带 ADD COLUMN, 第 2、3 列会漏掉 (Doris 语法错)。
    改成 "ADD COLUMN " + ", ADD COLUMN ".join(kept):
      - 纯 ADD COLUMN 多列: 输出与修复前**逐字节相同** (第 2、3 列的前缀
        从「片段自带」变成「拼装时补」, 位置一致)
      - MODIFY 混合 ALTER: 不再拼出 "ADD COLUMN ADD COLUMN"
      - 裸 coldef 风格的多列 (单测直接传 coldef): 从「只有第一列带前缀」
        修成「每列都带前缀」
"""
import io
import sys

PATH = "sql/extensions/ddl_sync/services/sync_trigger.py"

with io.open(PATH, "rb") as f:
    TEXT = f.read().decode("utf-8")

# ---------- 1. 改归一化处的注释 (说清三个症状同一个根因) ----------
OLD1 = """        # ★ 归一化: 剥掉片段自带的 "ADD [COLUMN]" 关键字
        #   CUSTOM-MODIFIED: 2026-12-15 @ mavis
        #   关联: docs/changelogs/2026-12-15_ddl-sync-doris-add-column-duplicated.md
        #   业务: 生产镜像工单 #5275 (源 wf#5218) —— 源语句是
        #     "MODIFY + ADD COLUMN + ADD KEY" 混合 ALTER, 第一个子句是 modify
        #     -> 走分支 1b (_DORIS_MODIFY_COLUMN_STMT_RE), 片段是**原样文本**, 自带关键字;
        #   而分支 1 (纯 ADD COLUMN) 的关键字已被正则 colkw 组剥掉。
        #   拼装处 clause = "ADD COLUMN " + kept 是**无条件**加前缀
        #   -> 分支 1b 被拼成 "ADD COLUMN ADD COLUMN ..." -> Doris 报
        #      no viable alternative at input 'ADD COLUMN ADD' (pos 70)。
        #   在**片段收口处**归一化: 所有入口都受益; 分支 1 是空操作 (零回归)。
        #   ⚠ 必须排在 varchar 放大**之前** —— _DORIS_WIDEN_VARCHAR_RE 要求片段
        #     以列名开头, 带着 "ADD COLUMN" 前缀时正则匹配不上,
        #     varchar(10) 就不会被放大到 Doris 上限 65533 (同一条路径上的第二个坑)。
        #   用 ADD\\b 而不是 ADD: 列名恰好叫 address / added_at 时不会被误剥。
"""

NEW1 = """        # ★ 归一化: 剥掉片段自带的 "ADD [COLUMN]" 关键字, 让每个 kept 片段
        #   都是**裸列定义** (拼装处逐个补前缀, 见下方 clause 拼接)。
        #   CUSTOM-MODIFIED: 2026-12-15 @ mavis
        #   关联: docs/changelogs/2026-12-15_ddl-sync-doris-add-column-duplicated.md
        #   根因: kept 片段里「有没有 ADD COLUMN 前缀」取决于**入口 + 位置**, 不可靠 ——
        #     - 分支 1 (纯 ADD COLUMN): 正则的 colkw 组只剥掉**第一个** ADD COLUMN,
        #       第 2、3 个子句仍自带关键字;
        #     - 分支 1b (MODIFY + ADD COLUMN 混合, 2026-12-14 新增): 片段是**原样文本**,
        #       自带关键字, 而它前面的 MODIFY 子句又被丢弃 -> kept 里第一个片段自带前缀;
        #     - 裸 coldef 风格 (单测直接传 coldef): 片段都不带前缀。
        #   拼装处无条件再加一次前缀 -> 有的入口就拼成 "ADD COLUMN ADD COLUMN"
        #   (生产镜像工单 #5275, Doris 报 no viable alternative at input 'ADD COLUMN ADD')。
        #   在**片段收口处**统一归一化, 三个症状一起消失:
        #     1) MODIFY 混合 ALTER 不再拼出两遍 ADD COLUMN;
        #     2) 裸 coldef 风格的多列不再是「只有第一列带 ADD COLUMN」;
        #     3) 片段以列名开头 -> _DORIS_WIDEN_VARCHAR_RE 匹配得上,
        #        原先带前缀的第 2、3 个 varchar 列也能放大到 65533
        #        (Doris 的 VARCHAR 长度是**字节数**, MySQL 是字符数 -> 不放大有截断风险)。
        #   ⚠ 必须排在 varchar 放大**之前** (顺序反了放大就匹配不上)。
        #   用 ADD\\b 而不是 ADD: 列名恰好叫 address / added_at 时不会被误剥。
"""

# ---------- 2. 拼装处逐个补前缀 ----------
OLD2 = """    if kept:
        clause = "ADD COLUMN " + ", ".join(kept)
        if modify_parts:
            clause += ", " + ", ".join(modify_parts)
    else:
        clause = ", ".join(modify_parts)
"""

NEW2 = """    #   每个 kept 片段都是**裸列定义** (入口处已归一化, 见上方注释),
    #   所以这里**逐个**补前缀: "ADD COLUMN " + ", ADD COLUMN ".join(kept)
    #   —— 不能用 ", ".join(kept), 否则只有第一列带 ADD COLUMN。
    if kept:
        clause = "ADD COLUMN " + ", ADD COLUMN ".join(kept)
        if modify_parts:
            clause += ", " + ", ".join(modify_parts)
    else:
        clause = ", ".join(modify_parts)
"""

for old, new, tag in ((OLD1, NEW1, "归一化注释"), (OLD2, NEW2, "拼装处")):
    old_c = old.replace("\n", "\r\n")
    new_c = new.replace("\n", "\r\n")
    n = TEXT.count(old_c)
    if n != 1:
        print("!!! %s 匹配数不对 (%d)" % (tag, n))
        sys.exit(1)
    TEXT = TEXT.replace(old_c, new_c)
    print("OK %s 已改" % tag)

with io.open(PATH, "wb") as f:
    f.write(TEXT.encode("utf-8"))

raw = TEXT.encode("utf-8")
print("OK CRLF=%d, 裸LF=%d, 替换符=%d" % (
    raw.count(b"\r\n"), raw.count(b"\n") - raw.count(b"\r\n"), raw.count(b"\xef\xbf\xbd")))
