# -*- coding: utf-8 -*-
"""给 sync_trigger.py 打「新增已存在列」幂等处理的补丁 (CRLF -> 二进制读写)。"""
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
# ===== Doris ADD COLUMN: 目标表「已有该列」的幂等处理 =====
## CUSTOM-MODIFIED: 2026-12-15 @ mavis
## 关联: docs/changelogs/2026-12-15_ddl-sync-doris-add-existing-column.md
## 业务: 镜像表不是源表结构的影子, 是**独立演进**的实体 ——
##       可以在源工单过审之后才被创建 / 同一源工单重新触发同步 / 同一镜像工单里
##       多条语句重复 ADD 同一列。翻译层对此**没有任何检查** -> 无条件发 ADD COLUMN
##       -> Doris 拒 "Can not add column which already exists in base table: xxx",
##       而 Doris 的 ALTER 是**原子**的 -> 同一条 ALTER 里的其它列也一起加不上。
## 动作: 目标表已有该列时
##       1. 类型一致 + 注释一致       -> 跳过该列 (幂等, 无需变更)
##       2. 类型一致 + 注释不一致     -> 只同步注释 (复用 2026-12-14 的 comment-only 路径)
##       3. 类型不一致               -> 跳过 + 留痕 (Doris 的类型变更受限, 不自动改)
##       4. Doris 查不动目标表结构   -> 正常 ADD (不做无法证实的改动)


def _doris_declared_type(part: str):
    """列定义里声明的类型 (取不到返回 "")。

    ## CUSTOM-MODIFIED: 2026-12-15 @ mavis
    ## 关联: docs/changelogs/2026-12-15_ddl-sync-doris-add-existing-column.md
    """
    m = re.match(
        r"^\\s*`?(?:[A-Za-z_][\\w$]*)`?\\s+(?P<type>[A-Za-z]+(?:\\s*\\(\\s*[^)]*\\))?)",
        part or "")
    return re.sub(r"\\s+", "", m.group("type")) if m else ""


def _doris_declared_comment(part: str):
    """列定义里声明的注释 (**没声明**返回 None —— 与「声明了空注释」要区分开)。

    ## CUSTOM-MODIFIED: 2026-12-15 @ mavis
    ## 关联: docs/changelogs/2026-12-15_ddl-sync-doris-add-existing-column.md
    """
    m = _DORIS_COL_COMMENT_RE.search(part or "")
    if not m:
        return None
    raw = m.group("s")
    if raw is None:
        raw = m.group("d") or ""
    return raw.replace("''", "'")


def _doris_type_equal(a: str, b: str) -> bool:
    """两个类型是否一致 —— 只比小写 + 去空白, **保留**括号里的长度/精度。

    ## CUSTOM-MODIFIED: 2026-12-15 @ mavis
    ## 关联: docs/changelogs/2026-12-15_ddl-sync-doris-add-existing-column.md
    ## ⚠ 不能用现成的 _normalize_type —— 它把括号里的内容整个剥掉,
    ##   会把 varchar(20) 和 varchar(65533) 判成同一个 -> 掩盖截断风险。
    """
    return (re.sub(r"\\s+", "", (a or "").lower())
            == re.sub(r"\\s+", "", (b or "").lower()))


'''

patch(
    "def _widen_varchar_to_doris_max(part: str) -> tuple:",
    crlf(HELPERS.lstrip("\n")) + "\r\ndef _widen_varchar_to_doris_max(part: str) -> tuple:",
    "1. 新增幂等处理辅助函数",
)

# ---------------------------------------------------------------- 2. 局部变量
patch(
    '''    after_fixed = []
    added_columns = []''',
    '''    after_fixed = []
    added_columns = []
    already_existing = []
    ## 本语句前面子句已经 ADD 过的列 (同一语句里重复 ADD 也要拦)
    added_in_stmt = set()''',
    "2. 局部变量: already_existing / added_in_stmt",
)

# ---------------------------------------------------------------- 3. 幂等判定
patch(
    '''        # ★ varchar(n)/char(n) -> varchar(65533)
        part, widen_note = _widen_varchar_to_doris_max(part)
        if widen_note:
            widened.append(widen_note)
        if part:
            kept.append(part)
            _added = _doris_clause_column(part)
            if _added:
                added_columns.append(_added)''',
    '''        # ★ varchar(n)/char(n) -> varchar(65533)
        #   ⚠ 幂等判定必须排在放大**之后** —— 放大的结果才是「最终要发给 Doris 的类型」
        part, widen_note = _widen_varchar_to_doris_max(part)
        if widen_note:
            widened.append(widen_note)
        if not part:
            continue
        # ★ 幂等: 这一列**已经有了** -> 不重复 ADD
        #   CUSTOM-MODIFIED: 2026-12-15 @ mavis
        #   关联: docs/changelogs/2026-12-15_ddl-sync-doris-add-existing-column.md
        _col = _doris_clause_column(part)
        if _col:
            if _col in (known_columns or ()):
                already_existing.append((
                    _col,
                    "本镜像工单前面语句已新增该列, 重复 ADD 会被 Doris 拒 "
                    "(Can not add column which already exists), 已跳过"))
                continue
            if _col in added_in_stmt:
                already_existing.append((
                    _col, "本语句前面的子句已新增该列, 重复 ADD 会被 Doris 拒, 已跳过"))
                continue
            _existing = None
            if meta_fetcher is not None:
                try:
                    _existing = meta_fetcher(target_table, _col)
                except Exception:  # noqa: BLE001
                    _existing = None
            if isinstance(_existing, dict):
                # 目标表**已有**这一列
                _src_type = _doris_declared_type(part)
                _dst_type = _existing.get("type") or ""
                if not _doris_type_equal(_src_type, _dst_type):
                    already_existing.append((
                        _col,
                        "目标表已有该列但**类型不一致** (目标表 %s vs 本次 %s), "
                        "Doris 的类型变更受限, 已跳过" % (_dst_type or "(未知)",
                                                   _src_type or "(未知)")))
                    continue
                _src_comment = _doris_declared_comment(part)
                _dst_comment = _existing.get("comment") or ""
                if _src_comment is None or _src_comment == _dst_comment:
                    already_existing.append((
                        _col, "目标表已有该列且结构一致, 无需变更, 已跳过"))
                    continue
                # 只同步注释 (Doris 支持只改 comment; 2026-12-14 已验证)
                _frag = _doris_comment_only_modify(
                    {"column": _col, "comment": _src_comment}, _existing)
                if _frag:
                    modify_parts.append(_frag)
                    modify_notes.append(
                        "目标表已有该列 `%s`, 仅同步 COMMENT "
                        "(Doris 支持只改 comment)" % _col)
                    continue
                already_existing.append((_col, "目标表已有该列, 已跳过"))
                continue
        kept.append(part)
        if _col:
            added_columns.append(_col)
            added_in_stmt.add(_col)''',
    "3. 片段循环里加幂等判定",
)

# ---------------------------------------------------------------- 4. note + return
patch(
    '''    if after_fixed:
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
    '''    if after_fixed:
        note = (note + "; " if note else "") + (
            "已忽略无效的 AFTER 列位置引用 (列已同步, 但列顺序与源库不同): %s"
            % "; ".join("列 `%s` AFTER `%s` —— %s" % (c, r, w) for c, r, w in after_fixed)
        )
    if already_existing:
        note = (note + "; " if note else "") + (
            "目标表已有所列的列, 未重复 ADD: %s"
            % "; ".join("列 `%s` —— %s" % (c, r) for c, r in already_existing)
        )
    return {
        "sql": sql,
        "note": note,
        "dropped_parts": dropped_parts,
        "after_fixed": after_fixed,
        "added_columns": added_columns,
        "already_existing": already_existing,
    }''',
    "4. note 写明幂等处置 + return 补字段",
)

# ---------------------------------------------------------------- 5. 早退 return
patch(
    '''    if not kept and not modify_parts:
        note = "列定义全是 MySQL 专有/不支持的子句"
        if dropped:
            note += " (%s)" % ", ".join(dropped)
        note += ", 无法转换"
        if dropped_parts:
            note += "; " + "; ".join(
                "%s —— %s" % (p, r) for p, r in dropped_parts)
        return {
            "sql": "",
            "note": note,
            "dropped_parts": dropped_parts,
            "after_fixed": after_fixed,
            "added_columns": added_columns,
        }''',
    '''    if not kept and not modify_parts:
        if already_existing and not dropped and not dropped_parts:
            # 整条语句的列**全部**已在目标表里 -> 幂等空跑, 不产生任何 Doris 变更
            note = "目标表已有所列的列, 无需变更: %s" % "; ".join(
                "列 `%s` —— %s" % (c, r) for c, r in already_existing)
        else:
            note = "列定义全是 MySQL 专有/不支持的子句"
            if dropped:
                note += " (%s)" % ", ".join(dropped)
            note += ", 无法转换"
            if dropped_parts:
                note += "; " + "; ".join(
                    "%s —— %s" % (p, r) for p, r in dropped_parts)
            if already_existing:
                note += "; 目标表已有所列的列: " + "; ".join(
                    "列 `%s` —— %s" % (c, r) for c, r in already_existing)
        return {
            "sql": "",
            "note": note,
            "dropped_parts": dropped_parts,
            "after_fixed": after_fixed,
            "added_columns": added_columns,
            "already_existing": already_existing,
        }''',
    "5. 早退路径: 全部列已存在时的说明",
)

# ---------------------------------------------------------------- 6. _sync_doris_pair
patch(
    '''            dropped_parts = []
            after_fixed = []
            added_columns = []''',
    '''            dropped_parts = []
            after_fixed = []
            added_columns = []
            already_existing = []''',
    "6. _sync_doris_pair: 局部变量",
)
patch(
    '''                after_fixed = _conv["after_fixed"]
                added_columns = _conv["added_columns"]''',
    '''                after_fixed = _conv["after_fixed"]
                added_columns = _conv["added_columns"]
                already_existing = _conv["already_existing"]''',
    "7. _sync_doris_pair: 取 already_existing",
)
patch(
    '''            if after_fixed:
                skipped.append((
                    table, stmt.get("full", ""),
                    "以下 AFTER 列位置引用无效, 已忽略 (列已同步到 Doris, 列顺序与源库不同): %s" % "; ".join(
                        "列 `%s` AFTER `%s` —— %s" % (c, r, w) for c, r, w in after_fixed),
                ))''',
    '''            if after_fixed:
                skipped.append((
                    table, stmt.get("full", ""),
                    "以下 AFTER 列位置引用无效, 已忽略 (列已同步到 Doris, 列顺序与源库不同): %s" % "; ".join(
                        "列 `%s` AFTER `%s` —— %s" % (c, r, w) for c, r, w in after_fixed),
                ))
            ## ★ 幂等处置单独留一条审计 (DBA 要能看到「这一列本来就在, 没重复加」)
            ##   CUSTOM-MODIFIED: 2026-12-15 @ mavis
            ##   关联: docs/changelogs/2026-12-15_ddl-sync-doris-add-existing-column.md
            if already_existing:
                skipped.append((
                    table, stmt.get("full", ""),
                    "以下列在 Doris 目标表已存在, 已跳过 (未重复 ADD): %s" % "; ".join(
                        "列 `%s` —— %s" % (c, r) for c, r in already_existing),
                ))''',
    "8. _sync_doris_pair: 幂等审计行",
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
