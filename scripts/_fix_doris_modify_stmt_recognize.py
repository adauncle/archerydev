# -*- coding: utf-8 -*-
"""改 sync_trigger.py (第二处): 让「单独一条 MODIFY COLUMN 的 ALTER」能进到分流逻辑

背景: 之前 `ALTER TABLE t MODIFY COLUMN c ...` (整条只有 MODIFY) 在**语句级**就被判成
      「Doris 侧只同步 ADD COLUMN 与 DELETE」-> 直接跳过, 根本进不到列级分流,
      「注释变了就只同步注释」这条需求就落不了地。

改法: 语句识别多认一种形态 —— ALTER TABLE ... MODIFY [COLUMN] ...,
      复用 add_column 的转换路径 (kind="add_column"), 由列级分流决定
      「同步注释」还是「丢弃」。

CRLF 文件, 二进制读写。
"""
import io
import sys

PATH = r"G:\MiniMax工作空间\archery_dev\sql\extensions\ddl_sync\services\sync_trigger.py"

with io.open(PATH, "rb") as f:
    raw = f.read()
text = raw.decode("utf-8").replace("\r\n", "\n")


def replace_once(old, new, tag):
    global text
    if text.count(old) != 1:
        print("!! 锚点命中 %d 次: %s" % (text.count(old), tag))
        sys.exit(1)
    text = text.replace(old, new)
    print("OK  %s" % tag)


# ---------------------------------------------------------------- 1. 新增语句级正则
ANCHOR1 = '''_DORIS_MULTI_DELETE_RE = re.compile(r"^\\s*DELETE\\s+(?!FROM\\b)", re.IGNORECASE)
'''

NEW1 = '''_DORIS_MULTI_DELETE_RE = re.compile(r"^\\s*DELETE\\s+(?!FROM\\b)", re.IGNORECASE)

# ALTER TABLE [db.]tbl MODIFY [COLUMN] col_def
## CUSTOM-MODIFIED: 2026-12-14 @ mavis
## 关联: docs/changelogs/2026-12-14_ddl-sync-doris-modify-comment-only.md
## 整条只有 MODIFY COLUMN 的 ALTER 之前在**语句级**就被判成「只同步 ADD COLUMN 与 DELETE」
## 直接跳过 -> 进不到列级分流, 「注释变了就只同步注释」落不了地。
## 这里多认一种形态, 复用 add_column 的转换路径 (kind="add_column"),
## 由列级分流决定「同步注释」还是「丢弃」。
## coldef 保留完整的 "MODIFY ..." 文本 —— 列级识别靠的就是这个前缀。
_DORIS_MODIFY_COLUMN_STMT_RE = re.compile(
    r"^\\s*ALTER\\s+TABLE\\s+`?(?P<schema>[^`\\s.()]+(?:\\.`?[^`\\s.()]+`?\\.)?`?"
    r"`?(?P<table>[^`\\s(]+)`?\\s+(?P<coldef>MODIFY\\s+(?:COLUMN\\s+)?.+)$",
    re.IGNORECASE | re.DOTALL,
)
'''

replace_once(ANCHOR1, NEW1, "1. 新增语句级 MODIFY 正则")


# ---------------------------------------------------------------- 2. 语句识别加分支
ANCHOR2 = '''        # --- 2. DELETE ---
        if _DORIS_MULTI_DELETE_RE.match(cleaned):
'''

NEW2 = '''        # --- 1b. MODIFY COLUMN (整条只有 MODIFY 的 ALTER) ---
        ## CUSTOM-MODIFIED: 2026-12-14 @ mavis
        ## 关联: docs/changelogs/2026-12-14_ddl-sync-doris-modify-comment-only.md
        ## 走同一条转换路径 (kind="add_column"), 列级分流再决定
        ## 「只同步注释」还是「丢弃」(注释没变 -> 不产生任何 Doris 变更)。
        mm = _DORIS_MODIFY_COLUMN_STMT_RE.match(cleaned)
        if mm:
            item["kind"] = "add_column"
            item["supported"] = True
            item["table"] = (mm.group("table") or "").strip("`")
            item["coldef"] = (mm.group("coldef") or "").strip()
            result.append(item)
            continue

        # --- 2. DELETE ---
        if _DORIS_MULTI_DELETE_RE.match(cleaned):
'''

replace_once(ANCHOR2, NEW2, "2. 语句识别加 MODIFY 分支")


# ---------------------------------------------------------------- 写回 (保持 CRLF)
out = text.replace("\n", "\r\n").encode("utf-8")
with io.open(PATH, "wb") as f:
    f.write(out)
print("写入完成: %s (%d bytes)" % (PATH, len(out)))
print("CRLF 数 =", out.count(b"\r\n"), " 裸 LF =", out.count(b"\n") - out.count(b"\r\n"))
