# -*- coding: utf-8 -*-
"""修 Doris 翻译层: kept 片段自带的 "ADD [COLUMN]" 关键字被拼两遍。

⚠ sync_trigger.py 是 CRLF —— 必须二进制读写。

根因 (生产镜像工单 #5275):
    两条入口对 "ADD COLUMN" 关键字的处理不一致 ——
      分支 1   (纯 ADD COLUMN): 正则 colkw 组把关键字剥掉了
      分支 1b (MODIFY + ADD COLUMN 混合): 片段是原样文本, 自带关键字
    而拼装 clause = "ADD COLUMN " + kept 是**无条件**加前缀
    -> 分支 1b 拼成 "ADD COLUMN ADD COLUMN ..." -> Doris 报语法错。

修法: 在片段收口处归一化, 剥掉片段自带的 "ADD [COLUMN]"。
    ⚠ 必须排在 varchar 放大之前 —— _DORIS_WIDEN_VARCHAR_RE 要求片段以列名开头,
      带 "ADD COLUMN" 前缀时匹配不上 -> varchar(n) 不会被放大到 65533。
"""
import io
import sys

PATH = "sql/extensions/ddl_sync/services/sync_trigger.py"

with io.open(PATH, "rb") as f:
    TEXT = f.read().decode("utf-8")

OLD = """        if _is_mysql_only_part(part):
            dropped.append(part)
            continue
        # FIRST 是**列位置** (Doris 不支持把值列加到第一列:
"""

NEW = """        if _is_mysql_only_part(part):
            dropped.append(part)
            continue
        # ★ 归一化: 剥掉片段自带的 "ADD [COLUMN]" 关键字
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
        part = re.sub(r"^ADD\\b\\s+(?:COLUMN\\b\\s+)?", "", part, flags=re.IGNORECASE).strip()
        # FIRST 是**列位置** (Doris 不支持把值列加到第一列:
"""

old_c = OLD.replace("\n", "\r\n")
new_c = NEW.replace("\n", "\r\n")
n = TEXT.count(old_c)
if n != 1:
    print("!!! 匹配数不对 (%d)" % n)
    sys.exit(1)
TEXT = TEXT.replace(old_c, new_c)

with io.open(PATH, "wb") as f:
    f.write(TEXT.encode("utf-8"))

raw = TEXT.encode("utf-8")
print("OK CRLF=%d, 裸LF=%d, 替换符=%d" % (
    raw.count(b"\r\n"), raw.count(b"\n") - raw.count(b"\r\n"), raw.count(b"\xef\xbf\xbd")))
