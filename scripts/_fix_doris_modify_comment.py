# -*- coding: utf-8 -*-
"""改 sql/extensions/ddl_sync/services/sync_trigger.py —— Doris MODIFY COLUMN 只同步 comment

该文件是 **CRLF** 行尾, 必须二进制读写 (文本模式会把 CRLF 变 LF)。

用法: python scripts/_fix_doris_modify_comment.py
"""
import io
import sys

PATH = r"G:\MiniMax工作空间\archery_dev\sql\extensions\ddl_sync\services\sync_trigger.py"

with io.open(PATH, "rb") as f:
    raw = f.read()
text = raw.decode("utf-8")
assert "\r\n" in text, "预期 CRLF 文件"
text = text.replace("\r\n", "\n")


def replace_once(old, new, tag):
    global text
    if old not in text:
        print("!! 锚点未命中: %s" % tag)
        sys.exit(1)
    if text.count(old) != 1:
        print("!! 锚点不唯一 (%d 次): %s" % (text.count(old), tag))
        sys.exit(1)
    text = text.replace(old, new)
    print("OK  %s" % tag)


# ---------------------------------------------------------------- 1. 新增函数块
ANCHOR1 = '''    return "%s 子句未同步到 Doris" % kind


# ===== 非 ADD COLUMN / DELETE 语句的表名提取 (只给审计展示用) =====
'''

NEW1 = '''    return "%s 子句未同步到 Doris" % kind


# ===== Doris MODIFY COLUMN: 只同步 comment =====
## CUSTOM-MODIFIED: 2026-12-14 @ mavis
## 关联: docs/changelogs/2026-12-14_ddl-sync-doris-modify-comment-only.md
##
## 业务: 源工单常把「字段由 NULL 改 NOT NULL」和「改字段注释」写在同一条
##       MODIFY COLUMN 里 (生产 wf#5226 -> 镜像 wf#5233 就是这个形态):
##           MODIFY COLUMN `settle_status` tinyint NOT NULL DEFAULT 0 COMMENT '结算状态:...'
##       Doris 的 value column 不支持 NOT NULL (134 dev Doris 4.0.8 实测
##       "Can not change from nullable to non-nullable"), 但**支持只改 comment**。
##       2026-12-10 的方案 A 把整段 MODIFY 剥掉 -> 注释的变更也一起丢了。
##
## 修法: 拆开看 comment 变没变
##       1. comment 与 Doris 目标列当前值不同 -> 只同步 comment
##          (语句里带 Doris 目标列**当前类型与当前默认值**;
##           省略 DEFAULT 等于「改默认值」, Doris 会拒 "Can not change default value";
##           绝不输出 NOT NULL)
##       2. comment 相同 -> 该子句不产生任何 Doris 变更, 整段丢弃
##          (整条 ALTER 剥完没东西 -> kept 为空 -> 既有的 "不建镜像工单" 生效)
##
## 判定基准用 **Doris 目标列当前 comment**, 不用源库当前 comment:
##   同步的目标就是把 Doris 的注释改成源工单声明的注释, Doris 侧才是待同步基线;
##   源工单若先于镜像工单执行, 源库已经是新注释, 拿源库比对会误判成「没变」,
##   导致注释永远同步不过去。
##
## Doris 侧实测 (134 dev, ods 库):
##   MODIFY COLUMN c TINYINT DEFAULT "0" COMMENT '新'                  -> OK
##   MODIFY COLUMN c DECIMAL(20,4) COMMENT '新'  (列无默认值)          -> OK
##   MODIFY COLUMN c TINYINT NOT NULL DEFAULT "0" COMMENT '新'         -> 拒 (nullable)
##   MODIFY COLUMN c TINYINT DEFAULT "0" COMMENT '原注释' (注释没变)    -> 拒 (Nothing is changed)
##   ALTER TABLE t ADD COLUMN x INT, MODIFY COLUMN c ...              -> OK (合成一条, 只一次 schema change)

_DORIS_MODIFY_COLUMN_RE = re.compile(
    r"^MODIFY\\s+(?:COLUMN\\s+)?(?P<col>`[^`]+`|[A-Za-z_][\\w$]*)\\s+(?P<rest>.+)$",
    re.IGNORECASE | re.DOTALL,
)

_DORIS_COL_TYPE_RE = re.compile(
    r"^(?P<type>[A-Za-z]+(?:\\s*\\(\\s*[^)]*\\))?)",
    re.IGNORECASE,
)

_DORIS_COL_COMMENT_RE = re.compile(
    r"\\bCOMMENT\\s+(?:'(?P<s>(?:[^']|'')*)'|\\"(?P<d>[^\\"]*)\\")",
    re.IGNORECASE | re.DOTALL,
)

_DORIS_COL_DEFAULT_RE = re.compile(
    r"\\bDEFAULT\\s+(?P<d>'[^']*'|\\"[^\\"]*\\"|[^\\s,]+)",
    re.IGNORECASE,
)


def _parse_modify_column(part: str):
    """解析 MODIFY [COLUMN] 子句 -> {column,type,nullable,has_default,default,comment} 或 None。

    ## CUSTOM-MODIFIED: 2026-12-14 @ mavis
    ## 关联: docs/changelogs/2026-12-14_ddl-sync-doris-modify-comment-only.md
    """
    m = _DORIS_MODIFY_COLUMN_RE.match((part or "").strip())
    if not m:
        return None
    info = {
        "column": (m.group("col") or "").strip("`"),
        "type": "",
        "nullable": None,
        "has_default": False,
        "default": None,
        "comment": None,
    }
    rest = (m.group("rest") or "").strip()
    tm = _DORIS_COL_TYPE_RE.match(rest)
    if tm:
        info["type"] = re.sub(r"\\s+", "", tm.group("type"))
    if re.search(r"\\bNOT\\s+NULL\\b", rest, re.IGNORECASE):
        info["nullable"] = False
    elif re.search(r"\\bNULL\\b", rest, re.IGNORECASE):
        info["nullable"] = True
    dm = _DORIS_COL_DEFAULT_RE.search(rest)
    if dm:
        raw = dm.group("d")
        info["has_default"] = True
        if raw.upper() == "NULL":
            info["default"] = None
        elif len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ("'", '"'):
            info["default"] = raw[1:-1]
        else:
            info["default"] = raw
    cm = _DORIS_COL_COMMENT_RE.search(rest)
    if cm:
        raw = cm.group("s")
        if raw is None:
            raw = cm.group("d") or ""
        info["comment"] = raw.replace("''", "'")
    return info


def _doris_quote(value: str) -> str:
    """Doris 字符串字面量: 单引号包裹, 内部单引号双写。

    ## CUSTOM-MODIFIED: 2026-12-14 @ mavis
    """
    return "'%s'" % (value or "").replace("'", "''")


def _doris_table_columns(pair, target_table: str):
    """查 Doris 目标表的列定义 -> {col: {type, has_default, default, comment}} 或 None。

    ## CUSTOM-MODIFIED: 2026-12-14 @ mavis
    ## 关联: docs/changelogs/2026-12-14_ddl-sync-doris-modify-comment-only.md
    ##
    ## 类型必须走 SHOW COLUMNS (给 decimal(16,2) / varchar(100) 这样的完整类型);
    ## information_schema.DATA_TYPE 只有 'decimal', COLUMN_TYPE 是 Doris 内部写法
    ## 'decimalv3(16, 2)' —— 都不能直接拿去拼语句。
    ## 注释走 information_schema.COLUMNS.COLUMN_COMMENT (SHOW COLUMNS 不返回 Comment)。
    ##
    ## Returns:
        None = 查不动 (连不上 / 表不存在 / 权限不足) -> 调用方保守跳过, 不做假设。
    """
    try:
        import pymysql
        ti = pair.target_instance
        user, password = ti.get_username_password()
        conn = pymysql.connect(
            host=ti.host, port=ti.port, user=user, password=password,
            database=pair.target_db, connect_timeout=5, autocommit=True,
            charset="utf8mb4",
        )
        try:
            with conn.cursor() as cur:
                safe_table = (target_table or "").replace("`", "")
                cur.execute("SHOW COLUMNS FROM `%s`" % safe_table)
                names = [d[0] for d in (cur.description or [])]
                def _idx(key, fallback):
                    return names.index(key) if key in names else fallback
                i_type = _idx("Type", 1)
                i_default = _idx("Default", 4)
                cols = {}
                for row in cur.fetchall():
                    default = row[i_default] if len(row) > i_default else None
                    cols[row[0]] = {
                        "type": row[i_type] if len(row) > i_type else "",
                        "has_default": default is not None,
                        "default": default,
                        "comment": None,
                    }
                cur.execute(
                    "SELECT COLUMN_NAME, COLUMN_COMMENT FROM information_schema.COLUMNS "
                    "WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s",
                    (pair.target_db, safe_table),
                )
                for name, comment in cur.fetchall():
                    if name in cols:
                        cols[name]["comment"] = comment or ""
                return cols
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "ddl_sync: 查 Doris 目标列定义失败 pair=%s db=%s table=%s: %s",
            getattr(pair, "id", "?"), getattr(pair, "target_db", "?"),
            target_table, exc,
        )
        return None


def _make_doris_column_meta_fetcher(pair):
    """返回 callable(target_table, column) -> 列定义 dict | None (按目标表缓存)。

    ## CUSTOM-MODIFIED: 2026-12-14 @ mavis
    ## 一条 ALTER 里可能有多列要查, 按表缓存 -> 只查一次 Doris。
    """
    cache = {}

    def fetch(target_table, column):
        if target_table not in cache:
            cache[target_table] = _doris_table_columns(pair, target_table)
        table_cols = cache[target_table]
        if not table_cols:
            return None
        return table_cols.get(column)

    return fetch


def _doris_comment_only_modify(info: dict, meta: dict) -> str:
    """生成「只改 comment」的 Doris MODIFY 片段 (空串 = 生成不了)。

    ## CUSTOM-MODIFIED: 2026-12-14 @ mavis
    ## 类型/默认值都取 **Doris 目标列的当前值** -> 不触发类型变更, 也不触发默认值变更
    ## (省略 DEFAULT 等于「把默认值改成空」, Doris 会拒: Can not change default value)。
    ## 绝不输出 NOT NULL。
    """
    dtype = (meta.get("type") or "").strip()
    if not dtype:
        return ""
    frag = "MODIFY COLUMN `%s` %s" % (info["column"], dtype)
    if meta.get("has_default") and meta.get("default") is not None:
        frag += ' DEFAULT "%s"' % str(meta["default"]).replace('"', '\\\\"')
    frag += " COMMENT %s" % _doris_quote(info.get("comment") or "")
    return frag


def _handle_doris_modify_column(part: str, target_table: str, meta_fetcher):
    """处理 Doris 目标侧的 MODIFY COLUMN 子句。

    ## CUSTOM-MODIFIED: 2026-12-14 @ mavis
    ## 关联: docs/changelogs/2026-12-14_ddl-sync-doris-modify-comment-only.md
    ##
    Returns:
        (action, fragment, reason)
          action="comment_sync" -> 只同步 comment, fragment 非空
          action="drop"         -> 丢弃, reason 说明为什么
          action="unknown"      -> 判不了, 调用方按原逻辑整段剥离 (零回归保证)
    """
    info = _parse_modify_column(part)
    if not info or not info["column"]:
        return "unknown", "", ""
    column = info["column"]
    meta = meta_fetcher(target_table, column)
    if meta is None:
        # 查不到目标列 (Doris 连不上 / 表不存在) -> 保守, 走原逻辑
        return "unknown", "", ""
    if info["comment"] is None:
        return "drop", "", (
            "MODIFY COLUMN `%s` 未同步到 Doris: Doris 的 value column 不支持 NOT NULL, "
            "且该子句未带 COMMENT (无可同步的注释变更)" % column
        )
    if (meta.get("comment") or "") == info["comment"]:
        # 注释没变 -> 实质只改了 NOT NULL -> 不产生任何 Doris 变更
        return "drop", "", (
            "MODIFY COLUMN `%s` 未同步到 Doris: Doris 的 value column 不支持 NOT NULL, "
            "且本次 COMMENT 未变更 -> 该子句不产生 Doris 变更" % column
        )
    frag = _doris_comment_only_modify(info, meta)
    if not frag:
        return "unknown", "", ""
    reason = (
        "MODIFY COLUMN `%s` 只同步 COMMENT (Doris 的 value column 不支持 NOT NULL, "
        "类型/默认值保持 Doris 侧现值不变)" % column
    )
    src_type = (info.get("type") or "").lower()
    dst_type = (meta.get("type") or "").lower()
    if src_type and dst_type and _normalize_type(src_type) != _normalize_type(dst_type):
        reason += "; 源工单的类型变更 (%s -> %s) 未同步" % (info["type"], meta["type"])
    return "comment_sync", frag, reason


def _normalize_type(type_text: str) -> str:
    """类型归一化 (去括号/空白/大小写), 用来比对「类型有没有变」。

    ## CUSTOM-MODIFIED: 2026-12-14 @ mavis
    ## decimal(16,2) -> decimal; int(11) -> int; tinyint(4) -> tinyint
    """
    t = (type_text or "").strip().lower()
    t = re.sub(r"\\s*\\(.*\\)\\s*$", "", t)
    return t.replace(" ", "")


# ===== 非 ADD COLUMN / DELETE 语句的表名提取 (只给审计展示用) =====
'''

replace_once(ANCHOR1, NEW1, "1. 新增解析/查询/生成函数块")


# ---------------------------------------------------------------- 2. 改写 _convert_doris_add_column
ANCHOR2 = '''def _convert_doris_add_column(coldef: str, target_table: str) -> dict:
    """MySQL ADD COLUMN -> Doris ADD COLUMN (结构化结果)。
'''

NEW2 = '''def _convert_doris_add_column(coldef: str, target_table: str, meta_fetcher=None) -> dict:
    """MySQL ADD COLUMN -> Doris ADD COLUMN (结构化结果)。

    ## CUSTOM-MODIFIED: 2026-12-14 MODIFY COLUMN 只同步 comment @ mavis
    ## 关联: docs/changelogs/2026-12-14_ddl-sync-doris-modify-comment-only.md
    ## meta_fetcher: callable(target_table, column) -> 列定义 dict | None
    ##   传了就启用 MODIFY COLUMN 分流 (注释变了 -> 只同步注释; 没变 -> 丢弃);
    ##   不传 (None) -> 行为与 2026-12-10 方案 A **完全一致** (整段剥离)。
'''

replace_once(ANCHOR2, NEW2, "2a. _convert_doris_add_column 签名+docstring")

ANCHOR3 = '''    parts = _split_top_level(coldef)
    kept, dropped, widened = [], [], []
    dropped_parts = []
    for part in parts:
        # ★ 列级子句 (MODIFY/CHANGE/DROP/ALTER COLUMN, ADD INDEX/KEY/...) 整段剥掉
        unsupported = _doris_unsupported_part(part)
        if unsupported:
            dropped_parts.append((part, _doris_unsupported_part_reason(unsupported)))
            continue
        if _is_mysql_only_part(part):
            dropped.append(part)
            continue
        # FIRST 是**列位置** (Doris 不支持把值列加到第一列:
        #   "Can't add value column as First column"), 它跟在列定义里,
        #   不是逗号分隔的独立一段 -> 要在段内剥掉
        new_part = re.sub(r"\\s+FIRST\\b", "", part, flags=re.IGNORECASE).strip()
        if new_part != part:
            dropped.append("FIRST")
            part = new_part
        # ★ varchar(n)/char(n) -> varchar(65533)
        part, widen_note = _widen_varchar_to_doris_max(part)
        if widen_note:
            widened.append(widen_note)
        if part:
            kept.append(part)
    if not kept:
        return {
            "sql": "",
            "note": "列定义全是 MySQL 专有/不支持的子句 (%s), 无法转换" % ", ".join(dropped),
            "dropped_parts": dropped_parts,
        }
    sql = "ALTER TABLE `%s` ADD COLUMN %s;" % (target_table, ", ".join(kept))
    note = ""
    if dropped:
        note = "已剥离 MySQL 专有子句: %s" % ", ".join(dropped)
    if dropped_parts:
        note = (note + "; " if note else "") + "已跳过 Doris 侧不支持的列级子句: %s" % (
            "; ".join(p for p, _r in dropped_parts))
    if widened:
        note = (note + "; " if note else "") + "字符列长度统一放大到 Doris 上限: %s" % "; ".join(widened)
    return {"sql": sql, "note": note, "dropped_parts": dropped_parts}
'''

NEW3 = '''    parts = _split_top_level(coldef)
    kept, dropped, widened = [], [], []
    dropped_parts = []
    modify_parts = []
    modify_notes = []
    for part in parts:
        # ★ 列级子句 (MODIFY/CHANGE/DROP/ALTER COLUMN, ADD INDEX/KEY/...) 整段剥掉
        unsupported = _doris_unsupported_part(part)
        if unsupported:
            # ★ MODIFY COLUMN: 拆开看注释变没变 (2026-12-14)
            if unsupported == "MODIFY" and meta_fetcher is not None:
                action, frag, reason = _handle_doris_modify_column(
                    part, target_table, meta_fetcher)
                if action == "comment_sync":
                    modify_parts.append(frag)
                    modify_notes.append(reason)
                    continue
                if action == "drop":
                    dropped_parts.append((part, reason))
                    continue
                # action == "unknown" -> 落到下面按原逻辑整段剥离
            dropped_parts.append((part, _doris_unsupported_part_reason(unsupported)))
            continue
        if _is_mysql_only_part(part):
            dropped.append(part)
            continue
        # FIRST 是**列位置** (Doris 不支持把值列加到第一列:
        #   "Can't add value column as First column"), 它跟在列定义里,
        #   不是逗号分隔的独立一段 -> 要在段内剥掉
        new_part = re.sub(r"\\s+FIRST\\b", "", part, flags=re.IGNORECASE).strip()
        if new_part != part:
            dropped.append("FIRST")
            part = new_part
        # ★ varchar(n)/char(n) -> varchar(65533)
        part, widen_note = _widen_varchar_to_doris_max(part)
        if widen_note:
            widened.append(widen_note)
        if part:
            kept.append(part)
    if not kept and not modify_parts:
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
        }
    # ★ ADD COLUMN 与只改注释的 MODIFY COLUMN 合成**同一条** ALTER:
    #   Doris 的 schema change 是异步的, 变更期间表状态是 SCHEMA_CHANGE,
    #   期间再发任何 ALTER 都会被拒 -> 能合成一条就只触发一次 schema change。
    if kept:
        clause = "ADD COLUMN " + ", ".join(kept)
        if modify_parts:
            clause += ", " + ", ".join(modify_parts)
    else:
        clause = ", ".join(modify_parts)
    sql = "ALTER TABLE `%s` %s;" % (target_table, clause)
    note = ""
    if dropped:
        note = "已剥离 MySQL 专有子句: %s" % ", ".join(dropped)
    if dropped_parts:
        note = (note + "; " if note else "") + "已跳过 Doris 侧不支持的列级子句: %s" % (
            "; ".join(p for p, _r in dropped_parts))
    if modify_notes:
        note = (note + "; " if note else "") + "; ".join(modify_notes)
    if widened:
        note = (note + "; " if note else "") + "字符列长度统一放大到 Doris 上限: %s" % "; ".join(widened)
    return {"sql": sql, "note": note, "dropped_parts": dropped_parts}
'''

replace_once(ANCHOR3, NEW3, "2b. _convert_doris_add_column 主体改写")


# ---------------------------------------------------------------- 3. 兼容入口
ANCHOR4 = '''def _to_doris_add_column(coldef: str, target_table: str) -> tuple:
    """MySQL ADD COLUMN -> Doris ADD COLUMN (兼容入口, 只返回 (sql, note))。
'''

NEW4 = '''def _to_doris_add_column(coldef: str, target_table: str, meta_fetcher=None) -> tuple:
    """MySQL ADD COLUMN -> Doris ADD COLUMN (兼容入口, 只返回 (sql, note))。
'''

replace_once(ANCHOR4, NEW4, "3a. _to_doris_add_column 签名")

ANCHOR5 = '''    result = _convert_doris_add_column(coldef, target_table)
    return result["sql"], result["note"]
'''

NEW5 = '''    result = _convert_doris_add_column(coldef, target_table, meta_fetcher=meta_fetcher)
    return result["sql"], result["note"]
'''

replace_once(ANCHOR5, NEW5, "3b. _to_doris_add_column 转发 meta_fetcher")


# ---------------------------------------------------------------- 4. _sync_doris_pair 接入
ANCHOR6 = '''    kept = []       # [(源表, 目标表, doris_sql, 源sql, note)]
    skipped = []    # [(源表, 源sql, 原因)]
'''

NEW6 = '''    kept = []       # [(源表, 目标表, doris_sql, 源sql, note)]
    skipped = []    # [(源表, 源sql, 原因)]
    ## CUSTOM-MODIFIED: 2026-12-14 MODIFY COLUMN 只同步 comment @ mavis
    ## 关联: docs/changelogs/2026-12-14_ddl-sync-doris-modify-comment-only.md
    ## 每个同步对建一次 fetcher (按目标表缓存列定义) -> MODIFY COLUMN 能判断
    ## 「注释变没变」, 而不是无脑整段剥掉。
    meta_fetcher = _make_doris_column_meta_fetcher(pair)
'''

replace_once(ANCHOR6, NEW6, "4a. _sync_doris_pair 建 meta_fetcher")

ANCHOR7 = '''                _conv = _convert_doris_add_column(stmt["coldef"], target_table)
'''

NEW7 = '''                _conv = _convert_doris_add_column(
                    stmt["coldef"], target_table, meta_fetcher=meta_fetcher)
'''

replace_once(ANCHOR7, NEW7, "4b. _sync_doris_pair 传 meta_fetcher")


# ---------------------------------------------------------------- 写回 (保持 CRLF)
out = text.replace("\n", "\r\n").encode("utf-8")
with io.open(PATH, "wb") as f:
    f.write(out)
print("写入完成: %s (%d bytes)" % (PATH, len(out)))
print("CRLF 数 =", out.count(b"\r\n"), " 裸 LF =", out.count(b"\n") - out.count(b"\r\n"))
