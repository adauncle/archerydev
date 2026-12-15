# -*- coding: utf-8 -*-
"""给 sync_trigger.py 打 AFTER 引用检测的补丁 (CRLF 文件 -> 二进制读写)。"""
import io
import sys

PATH = r"G:\MiniMax工作空间\archery_dev\sql\extensions\ddl_sync\services\sync_trigger.py"


def crlf(s: str) -> str:
    return s.replace("\n", "\r\n")


with io.open(PATH, "rb") as f:
    raw = f.read()
text = raw.decode("utf-8")
print("原始: bytes=%d CRLF=%d bareLF=%d" % (
    len(raw), raw.count(b"\r\n"), raw.count(b"\n") - raw.count(b"\r\n")))

patches = []


def patch(old, new, tag):
    patches.append((old, new, tag))


# ---------------------------------------------------------------- 1. 新增辅助函数
HELPERS = '''
# ===== Doris ADD COLUMN 的 AFTER 引用检测 =====
## CUSTOM-MODIFIED: 2026-12-15 @ mavis
## 关联: docs/changelogs/2026-12-15_ddl-sync-doris-after-ref-check.md
## 业务: 产品负责人指出 —— 一条 ALTER 里 "ADD COLUMN `equity_servicefee_id` ..." 后面
##       "modify COLUMN `service_fee_discount` ... AFTER `equity_servicefee_id`",
##       被引用的列在**该子句执行时**还不存在 (本语句后面才新增, 或目标表压根没有)。
##       MySQL 允许这种写法, Doris 不允许 (134 dev 真 Doris 4.0.8 实测):
##         AFTER 指向后面子句才 ADD 的列 -> "Column[c2] does not found"
##         AFTER 指向目标表没有的列     -> "Column[no_such_col] does not found"
##       而 Doris 的 ALTER 是**原子**的 -> 整条回滚, 一个列都加不上。
## 判据: AFTER 引用的列必须在**该子句执行时**已存在
##       = 目标表已有 ∪ 本语句**前面**子句已 ADD ∪ 本镜像工单**前面语句**已 ADD。
## 违规时的动作: 剥掉 AFTER (列追加到末尾, Doris 实测接受), 原因写进转换说明。
##               **不整条跳过** —— 列必须加上, 否则下游缺列;
##               ODS 镜像表的**列顺序**不影响数据正确性。

_DORIS_AFTER_ORDER_REASON = (
    "AFTER 引用的列 `%s` 是本语句**后面**的子句才新增的 —— "
    "Doris 按顺序应用子句, 执行到本子句时该列还不存在"
)

_DORIS_AFTER_MISSING_REASON = (
    "AFTER 引用的列 `%s` 在 Doris 目标表 `%s` 里不存在"
)


def _doris_clause_column(part: str):
    """裸列定义 -> 列名 (取不到返回 None)。

    ## CUSTOM-MODIFIED: 2026-12-15 @ mavis
    ## 关联: docs/changelogs/2026-12-15_ddl-sync-doris-after-ref-check.md
    """
    m = re.match(r"^\\s*`?(?P<name>[A-Za-z_][\\w$]*)`?(?![A-Za-z0-9_$])", part or "")
    return m.group("name") if m else None


def _doris_after_clause(part: str):
    """列定义**末尾**的 AFTER <列名> -> (列名, 起始下标); 没有则 None。

    ## CUSTOM-MODIFIED: 2026-12-15 @ mavis
    ## 关联: docs/changelogs/2026-12-15_ddl-sync-doris-after-ref-check.md
    ##
    ## 只认**顶层** (不在引号里、不在括号里) 且在**末尾**的 AFTER:
    ##   - COMMENT 'xxx AFTER yyy' / DEFAULT 'AFTER' 是字样, 不是列位置引用;
    ##   - MySQL 语法里 AFTER 就在列定义末尾, 后面还跟东西的一律不认。
    """
    text = part or ""
    quote = None
    depth = 0
    positions = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if quote:
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"', "`"):
            quote = ch
            i += 1
            continue
        if ch == "(":
            depth += 1
            i += 1
            continue
        if ch == ")":
            depth -= 1
            i += 1
            continue
        if depth == 0 and (ch.isalpha() or ch == "_"):
            word = re.match(r"[A-Za-z_][\\w$]*", text[i:]).group(0)
            if word.upper() == "AFTER":
                positions.append(i)
            i += len(word)
            continue
        i += 1
    if not positions:
        return None
    pos = positions[-1]
    m = re.match(
        r"AFTER\\s+(?P<col>`[^`]+`|[A-Za-z_][\\w$]*)\\s*$", text[pos:], re.IGNORECASE
    )
    if not m:
        return None
    return m.group("col").strip("`"), pos


def _strip_doris_after(part: str) -> str:
    """剥掉列定义末尾的 AFTER <列名> -> 新片段 (没有 AFTER 原样返回)。"""
    info = _doris_after_clause(part)
    if not info:
        return part
    return part[: info[1]].rstrip()


def _doris_after_ref_plan(parts, target_table: str, meta_fetcher=None,
                          known_columns=None):
    """判定每个「新增列」子句的 AFTER 引用是否合法。

    ## CUSTOM-MODIFIED: 2026-12-15 @ mavis
    ## 关联: docs/changelogs/2026-12-15_ddl-sync-doris-after-ref-check.md
    ##
    ## 合法 = 引用列在该子句**执行时**已存在:
    ##   1. 本语句**前面**的子句已经 ADD (Doris 按顺序应用子句, 实测接受);
    ##   2. 目标 Doris 表已有;
    ##   3. 本镜像工单**前面语句**已经 ADD (同一工单多条 ALTER 顺序执行) ->
    ##      由 known_columns 传入 (Doris 目标表结构快照是转换时刻的,
    ##      查不到还没执行的语句刚加的列);
    ##   4. known_columns —— 调用方告知「本工单前面语句已 ADD 的列」。
    ##
    ## Returns:
    ##     {子句序号: (引用列, 原因)}  有值的 = 非法 (要剥掉 AFTER)
    """
    plan = {}
    adds = []          # [(子句序号, 新增列名, AFTER 引用)]
    for idx, part in enumerate(parts):
        if _doris_unsupported_part(part) or _is_mysql_only_part(part):
            continue
        norm = re.sub(r"^ADD\\b\\s+(?:COLUMN\\b\\s+)?", "", part,
                      flags=re.IGNORECASE).strip()
        if not norm:
            continue
        col = _doris_clause_column(norm)
        if not col:
            continue
        adds.append((idx, col, _doris_after_clause(norm)))
    known = set(known_columns or ())
    for pos, (idx, col, after) in enumerate(adds):
        if not after:
            continue
        ref = after[0]
        earlier = set(c for (_i, c, _a) in adds[:pos])
        later = set(c for (_i, c, _a) in adds[pos + 1:])
        if ref in earlier or ref in known:
            continue                       # 执行到本子句时该列已存在 -> 合法
        exists = None
        if meta_fetcher is not None:
            try:
                exists = meta_fetcher(target_table, ref)
            except Exception:  # noqa: BLE001
                exists = None
        if exists is None:
            # Doris 查不动目标表结构 -> 只按语句级顺序判;
            # 无法证实非法就**不动** (宁可让 Doris 报错, 也不做无法证实的改动)
            if ref in later:
                plan[idx] = (ref, _DORIS_AFTER_ORDER_REASON % ref)
            continue
        if exists is False:
            if ref in later:
                plan[idx] = (ref, _DORIS_AFTER_ORDER_REASON % ref)
            else:
                plan[idx] = (ref, _DORIS_AFTER_MISSING_REASON % (ref, target_table))
            continue
        # exists 是 dict -> 目标表已有该列 -> 合法
    return plan


'''

patch(
    "def _widen_varchar_to_doris_max(part: str) -> tuple:",
    crlf(HELPERS.lstrip("\n")) + "\r\ndef _widen_varchar_to_doris_max(part: str) -> tuple:",
    "1. 新增 AFTER 检测辅助函数",
)

# ---------------------------------------------------------------- 2. 签名
patch(
    '''def _convert_doris_add_column(coldef: str, target_table: str, meta_fetcher=None,
                              source_comment_fetcher=None, source_table: str = "") -> dict:''',
    '''def _convert_doris_add_column(coldef: str, target_table: str, meta_fetcher=None,
                              source_comment_fetcher=None, source_table: str = "",
                              known_columns=None) -> dict:''',
    "2. _convert_doris_add_column 签名加 known_columns",
)

# ---------------------------------------------------------------- 3. docstring
patch(
    '''    ##   统一落成 varchar(65533) (Doris 的 VARCHAR 上限)。详见 _widen_varchar_to_doris_max。

    Returns:''',
    '''    ##   统一落成 varchar(65533) (Doris 的 VARCHAR 上限)。详见 _widen_varchar_to_doris_max。

    ## CUSTOM-MODIFIED: 2026-12-15 AFTER 引用检测 @ mavis
    ## 关联: docs/changelogs/2026-12-15_ddl-sync-doris-after-ref-check.md
    ## known_columns: 本镜像工单**前面语句**已经 ADD 的列 (同一工单多条 ALTER 顺序执行,
    ##   而 Doris 目标表结构快照是转换时刻的 -> 查不到还没执行的语句刚加的列)。
    ## AFTER 引用的列若在**该子句执行时**还不存在 -> Doris 拒 "Column[x] does not found",
    ##   而 Doris 的 ALTER 是原子的 -> 整条回滚, 一个列都加不上。
    ##   这种情况**剥掉 AFTER** (列照加, 追加到末尾), 原因写进 note + after_fixed。

    Returns:''',
    "3. docstring 补 AFTER 检测说明",
)

# ---------------------------------------------------------------- 4. 循环头
patch(
    '''    parts = _split_top_level(coldef)
    kept, dropped, widened = [], [], []
    dropped_parts = []
    modify_parts = []
    modify_notes = []
    for part in parts:''',
    '''    parts = _split_top_level(coldef)
    kept, dropped, widened = [], [], []
    dropped_parts = []
    modify_parts = []
    modify_notes = []
    after_fixed = []
    added_columns = []
    ## ★ AFTER 引用检测 (2026-12-15): 要判断「引用的列是不是本语句**后面**才 ADD 的」,
    ##   必须先知道后面有哪些子句 -> 先预扫一遍, 再进主循环。
    ##   CUSTOM-MODIFIED: 2026-12-15 @ mavis
    ##   关联: docs/changelogs/2026-12-15_ddl-sync-doris-after-ref-check.md
    after_plan = _doris_after_ref_plan(
        parts, target_table, meta_fetcher=meta_fetcher, known_columns=known_columns)
    for part_idx, part in enumerate(parts):''',
    "4. 循环头: 预扫 AFTER 引用 + enumerate",
)

# ---------------------------------------------------------------- 5. 剥 AFTER
patch(
    '''        if new_part != part:
            dropped.append("FIRST")
            part = new_part
        # ★ varchar(n)/char(n) -> varchar(65533)''',
    '''        if new_part != part:
            dropped.append("FIRST")
            part = new_part
        # ★ AFTER 引用无效 -> 剥掉 AFTER (列照加, 追加到末尾)
        #   CUSTOM-MODIFIED: 2026-12-15 @ mavis
        #   关联: docs/changelogs/2026-12-15_ddl-sync-doris-after-ref-check.md
        #   134 dev 真 Doris 实测: 引用执行时还不存在的列 -> Doris 拒
        #   "Column[x] does not found", 而 Doris 的 ALTER 是原子的 -> 整条回滚。
        #   **不整条跳过**: 列必须加上, 否则下游缺列;
        #   ODS 镜像表的**列顺序**不影响数据正确性。
        if part_idx in after_plan:
            ref_col, why = after_plan[part_idx]
            after_fixed.append((_doris_clause_column(part) or "", ref_col, why))
            part = _strip_doris_after(part)
        # ★ varchar(n)/char(n) -> varchar(65533)''',
    "5. 循环内剥掉无效 AFTER",
)

# ---------------------------------------------------------------- 6. kept + added_columns
patch(
    '''        if part:
            kept.append(part)
    if not kept and not modify_parts:''',
    '''        if part:
            kept.append(part)
            _added = _doris_clause_column(part)
            if _added:
                added_columns.append(_added)
    if not kept and not modify_parts:''',
    "6. kept 同时收集 added_columns",
)

# ---------------------------------------------------------------- 7. 早退 return
patch(
    '''        return {
            "sql": "",
            "note": note,
            "dropped_parts": dropped_parts,
        }''',
    '''        return {
            "sql": "",
            "note": note,
            "dropped_parts": dropped_parts,
            "after_fixed": after_fixed,
            "added_columns": added_columns,
        }''',
    "7. 早退 return 补 after_fixed / added_columns",
)

# ---------------------------------------------------------------- 8. 末尾 note + return
patch(
    '''    if widened:
        note = (note + "; " if note else "") + "字符列长度统一放大到 Doris 上限: %s" % "; ".join(widened)
    return {"sql": sql, "note": note, "dropped_parts": dropped_parts}''',
    '''    if widened:
        note = (note + "; " if note else "") + "字符列长度统一放大到 Doris 上限: %s" % "; ".join(widened)
    if after_fixed:
        note = (note + "; " if note else "") + (
            "已忽略无效的 AFTER 列位置引用 (列已同步, 但列顺序与源库不同): %s"
            % "; ".join("列 `%s` AFTER `%s` —— %s" % (c, r, w) for c, r, w in after_fixed)
        )
    return {
        "sql": sql,
        "note": note,
        "dropped_parts": dropped_parts,
        "after_fixed": after_fixed,
        "added_columns": added_columns,
    }''',
    "8. note 写明 AFTER 处置 + return 补字段",
)

# ---------------------------------------------------------------- 9. 兼容入口
patch(
    '''def _to_doris_add_column(coldef: str, target_table: str, meta_fetcher=None,
                         source_comment_fetcher=None, source_table: str = "") -> tuple:''',
    '''def _to_doris_add_column(coldef: str, target_table: str, meta_fetcher=None,
                         source_comment_fetcher=None, source_table: str = "",
                         known_columns=None) -> tuple:''',
    "9. _to_doris_add_column 签名加 known_columns",
)
patch(
    '''    result = _convert_doris_add_column(
        coldef, target_table,
        meta_fetcher=meta_fetcher,
        source_comment_fetcher=source_comment_fetcher,
        source_table=source_table,
    )''',
    '''    result = _convert_doris_add_column(
        coldef, target_table,
        meta_fetcher=meta_fetcher,
        source_comment_fetcher=source_comment_fetcher,
        source_table=source_table,
        known_columns=known_columns,
    )''',
    "10. _to_doris_add_column 透传 known_columns",
)

# ---------------------------------------------------------------- 11. _sync_doris_pair
patch(
    '''    source_comment_fetcher = _make_source_column_comment_fetcher(pair)

    for stmt in statements:''',
    '''    source_comment_fetcher = _make_source_column_comment_fetcher(pair)
    ## ★ 同一镜像工单里多条 ALTER 顺序执行 -> 前面语句已 ADD 的列, 对后面的语句来说「已存在」
    ##   (Doris 目标表结构快照是**转换时刻**的, 查不到还没执行的语句刚加的列)
    ##   CUSTOM-MODIFIED: 2026-12-15 @ mavis
    ##   关联: docs/changelogs/2026-12-15_ddl-sync-doris-after-ref-check.md
    known_added = {}

    for stmt in statements:''',
    "11. _sync_doris_pair: known_added 累加器",
)
patch(
    '''        for target_table in existing:
            dropped_parts = []
            if stmt["kind"] == "add_column":''',
    '''        for target_table in existing:
            dropped_parts = []
            after_fixed = []
            added_columns = []
            if stmt["kind"] == "add_column":''',
    "12. _sync_doris_pair: 局部变量",
)
patch(
    '''                _conv = _convert_doris_add_column(
                    stmt["coldef"], target_table,
                    meta_fetcher=meta_fetcher,
                    source_comment_fetcher=source_comment_fetcher,
                    source_table=table)
                sql, note = _conv["sql"], _conv["note"]
                dropped_parts = _conv["dropped_parts"]''',
    '''                _conv = _convert_doris_add_column(
                    stmt["coldef"], target_table,
                    meta_fetcher=meta_fetcher,
                    source_comment_fetcher=source_comment_fetcher,
                    source_table=table,
                    known_columns=known_added.get(target_table))
                sql, note = _conv["sql"], _conv["note"]
                dropped_parts = _conv["dropped_parts"]
                after_fixed = _conv["after_fixed"]
                added_columns = _conv["added_columns"]''',
    "13. _sync_doris_pair: 传 known_columns + 取 after_fixed",
)
patch(
    '''            if not sql:
                skipped.append((table, stmt.get("full", ""), note or "语句转换失败"))
                continue
            kept.append((table, target_table, sql, stmt.get("full", ""), note))''',
    '''            if not sql:
                skipped.append((table, stmt.get("full", ""), note or "语句转换失败"))
                continue
            ## 本条语句新增的列 -> 记进累加器 (同一工单后面的语句可以引用)
            known_added.setdefault(target_table, set()).update(added_columns)
            kept.append((table, target_table, sql, stmt.get("full", ""), note))
            ## ★ AFTER 列位置引用无效 -> 单独留一条审计 (DBA 要能看到
            ##   「这一列的列顺序与源库不同」, 而不是只看到 synced 就以为两边完全一致)
            ##   CUSTOM-MODIFIED: 2026-12-15 @ mavis
            ##   关联: docs/changelogs/2026-12-15_ddl-sync-doris-after-ref-check.md
            if after_fixed:
                skipped.append((
                    table, stmt.get("full", ""),
                    "以下 AFTER 列位置引用无效, 已忽略 (列已同步到 Doris, 列顺序与源库不同): %s" % "; ".join(
                        "列 `%s` AFTER `%s` —— %s" % (c, r, w) for c, r, w in after_fixed),
                ))''',
    "14. _sync_doris_pair: 累加 added_columns + AFTER 审计行",
)

# ---------------------------------------------------------------- 执行
failed = False
for old, new, tag in patches:
    old_c = crlf(old)
    new_c = new if "\r\n" in new else crlf(new)
    cnt = text.count(old_c)
    if cnt != 1:
        print("!! [%s] 命中 %d 次 (应为 1) -> 中止" % (tag, cnt))
        failed = True
        break
    text = text.replace(old_c, new_c, 1)
    print("ok [%s]" % tag)

if failed:
    sys.exit(1)

with io.open(PATH, "wb") as f:
    f.write(text.encode("utf-8"))

with io.open(PATH, "rb") as f:
    raw2 = f.read()
print("结果: bytes=%d CRLF=%d bareLF=%d 替换字符=%d" % (
    len(raw2), raw2.count(b"\r\n"), raw2.count(b"\n") - raw2.count(b"\r\n"),
    raw2.count(b"\xef\xbf\xbd")))
