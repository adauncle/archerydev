# -*- coding: utf-8 -*-
"""把 Doris MODIFY COLUMN 的判定基准从「Doris 目标列当前 comment」改成
「源库当前 (改动前) comment」。

## CUSTOM-MODIFIED: 2026-12-14 @ mavis
## 关联: docs/changelogs/2026-12-14_ddl-sync-doris-modify-comment-only.md

⚠ sync_trigger.py 是 CRLF 文件 —— 必须**二进制读写**, 文本模式会把 CRLF 变成 LF。
"""
import io
import sys

PATH = "sql/extensions/ddl_sync/services/sync_trigger.py"

with io.open(PATH, "rb") as f:
    RAW = f.read()
TEXT = RAW.decode("utf-8")

def crlf(s):
    """把脚本里的 LF 片段转成文件里的 CRLF。"""
    return s.replace("\n", "\r\n")


PAIRS = []


def rep(old, new):
    PAIRS.append((crlf(old), crlf(new)))


# ---------------------------------------------------------------- 1. 注释块
rep(
    """## 修法: 拆开看 comment 变没变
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
""",
    """## 修法: 拆开看「这条 ALTER 改没改注释」
##       1. 源库当前 comment != 工单声明的 comment -> 注释确实要改 -> 只同步 comment
##          (语句里带 Doris 目标列**当前类型与当前默认值**;
##           省略 DEFAULT 等于「改默认值」, Doris 会拒 "Can not change default value";
##           绝不输出 NOT NULL)
##       2. 源库当前 comment == 工单声明的 comment -> 注释没变 (实质只改了 NOT NULL)
##          -> 该子句不产生任何 Doris 变更, 整段丢弃
##          (整条 ALTER 剥完没东西 -> kept 为空 -> 既有的 "不建镜像工单" 生效)
##       3. 注释要改, 但 Doris 侧已经是目标注释 -> 跳过
##          (发了 Doris 会拒 "Nothing is changed", 让镜像工单失败)
##
## 判定基准用 **源库当前 (改动前) comment**, 不用 Doris 目标列当前 comment:
##   判定的是「这条 ALTER 改没改注释」, 基准必须是**改动前**的注释 = 源库当前值
##   (镜像工单在源工单过审时生成, 源工单尚未执行, 源库还是旧注释)。
##   反过来用 Doris 侧当前值已被 134 dev E2E 证伪: 语义整体判反
##   (注释没变 -> 反而建了镜像工单; 注释变了 -> 反而没建) ——
##   Doris 侧是上一次同步留下的状态, 与本次 ALTER 没有因果关系。
""",
)

# ------------------------------------------------- 2. 新增源库取值函数
rep(
    """    return fetch


def _doris_comment_only_modify(info: dict, meta: dict) -> str:""",
    """    return fetch


def _source_table_columns(pair, table_name: str):
    \"\"\"查**源库**表的列定义 -> {col: {"comment": str, "type": str}} 或 None。

    ## CUSTOM-MODIFIED: 2026-12-14 @ mavis
    ## 关联: docs/changelogs/2026-12-14_ddl-sync-doris-modify-comment-only.md
    ##
    ## 判定「这条 ALTER 改没改注释」需要**改动前**的注释 = 源库当前注释
    ## (源工单在镜像工单生成时尚未执行, 源库还是旧值)。
    ##
    ## Returns:
    ##     None = 查不动 (连不上 / 权限不足); {} = 源表查不到; dict = 列定义
    \"\"\"
    try:
        import pymysql
        si = pair.source_instance
        user, password = (
            si.get_username_password()
            if hasattr(si, "get_username_password")
            else (si.user, si.password)
        )
        conn = pymysql.connect(
            host=si.host, port=si.port, user=user, password=password,
            database=pair.source_db, connect_timeout=5, autocommit=True,
            charset="utf8mb4",
        )
        try:
            with conn.cursor() as cur:
                safe_table = (table_name or "").replace("`", "")
                cur.execute(
                    "SELECT COLUMN_NAME, COLUMN_COMMENT, COLUMN_TYPE "
                    "FROM information_schema.COLUMNS "
                    "WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s",
                    (pair.source_db, safe_table),
                )
                return {
                    row[0]: {"comment": row[1] or "", "type": row[2] or ""}
                    for row in cur.fetchall()
                }
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "ddl_sync: 查源库列定义失败 pair=%s db=%s table=%s: %s",
            getattr(pair, "id", "?"), getattr(pair, "source_db", "?"),
            table_name, exc,
        )
        return None


def _make_source_column_comment_fetcher(pair):
    \"\"\"返回 callable(source_table, column) -> 源库当前注释 | None | False (按源表缓存)。

    ## CUSTOM-MODIFIED: 2026-12-14 @ mavis
    ## 关联: docs/changelogs/2026-12-14_ddl-sync-doris-modify-comment-only.md
    ##
    ## None = 判不了 (源库查不动 / 源表查不到) -> 调用方保守回落到「整段剥离」;
    ## False = 源表在但没这一列; str = 该列当前注释 (改动前的值)。
    \"\"\"
    cache = {}

    def fetch(source_table, column):
        \"\"\"None = 判不了; False = 源表在但无该列; str = 当前注释。\"\"\"
        if source_table not in cache:
            cache[source_table] = _source_table_columns(pair, source_table)
        table_cols = cache[source_table]
        if not table_cols:
            # None (查不动) 或 {} (源表查不到) -> 都判不了
            return None
        if column not in table_cols:
            return False
        return table_cols[column].get("comment", "")

    return fetch


def _doris_comment_only_modify(info: dict, meta: dict) -> str:""",
)

# ------------------------------------------------- 3. 分流判定改写
rep(
    '''def _handle_doris_modify_column(part: str, target_table: str, meta_fetcher):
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
        # 查不动 (Doris 连不上 / 表不存在) -> 保守, 走原逻辑
        return "unknown", "", ""
    if meta is False:
        # 表在, 但没有这一列 -> MODIFY 无从谈起
        return "drop", "", (
            "MODIFY COLUMN `%s` 未同步到 Doris: Doris 目标表无该列" % column
        )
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
    return "comment_sync", frag, reason''',
    '''def _handle_doris_modify_column(part: str, target_table: str, meta_fetcher,
                                 source_comment_fetcher=None, source_table: str = ""):
    """处理 Doris 目标侧的 MODIFY COLUMN 子句。

    ## CUSTOM-MODIFIED: 2026-12-14 @ mavis
    ## 关联: docs/changelogs/2026-12-14_ddl-sync-doris-modify-comment-only.md
    ##
    ## 判定基准 = **源库当前 (改动前) 的 comment** —— 判定的是
    ## 「这条 ALTER 改没改注释」, 基准必须是改动前的值。
    ## 再叠一道目标侧去重: Doris 侧已是目标注释就不发 (Doris 会拒
    ## "Nothing is changed")。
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

    # --- 1. 注释到底改没改 (基准 = 源库当前值) ---
    if source_comment_fetcher is None:
        # 没给源库取值入口 -> 判不了 -> 走原逻辑
        return "unknown", "", ""
    src_comment = source_comment_fetcher(source_table, column)
    if src_comment is None:
        # 源库查不动 / 源表查不到 -> 判不了, 保守走原逻辑
        return "unknown", "", ""
    if src_comment is False:
        # 源表在, 但没有这一列 -> MODIFY 无从谈起
        return "drop", "", (
            "MODIFY COLUMN `%s` 未同步到 Doris: 源库表 `%s` 无该列, 判不了注释是否变更"
            % (column, source_table or "(未识别)")
        )
    if info["comment"] is None:
        return "drop", "", (
            "MODIFY COLUMN `%s` 未同步到 Doris: Doris 的 value column 不支持 NOT NULL, "
            "且该子句未带 COMMENT (无可同步的注释变更)" % column
        )
    if (src_comment or "") == info["comment"]:
        # 注释没变 -> 实质只改了 NOT NULL -> 不产生任何 Doris 变更
        return "drop", "", (
            "MODIFY COLUMN `%s` 未同步到 Doris: Doris 的 value column 不支持 NOT NULL, "
            "且本次 COMMENT 未变更 (源库当前注释与工单声明一致) "
            "-> 该子句不产生 Doris 变更" % column
        )

    # --- 2. 注释要改 -> 照抄 Doris 目标列现值 (类型/默认值), 绝不带 NOT NULL ---
    meta = meta_fetcher(target_table, column)
    if meta is None:
        # 查不动 (Doris 连不上 / 表不存在) -> 保守, 走原逻辑
        return "unknown", "", ""
    if meta is False:
        # 表在, 但没有这一列 -> MODIFY 无从谈起
        return "drop", "", (
            "MODIFY COLUMN `%s` 未同步到 Doris: Doris 目标表无该列" % column
        )
    if (meta.get("comment") or "") == info["comment"]:
        # Doris 侧已经是目标注释 -> 无需变更 (发了 Doris 会拒 Nothing is changed)
        return "drop", "", (
            "MODIFY COLUMN `%s` 未同步到 Doris: Doris 目标列注释已是目标值, 无需变更"
            % column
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
    return "comment_sync", frag, reason''',
)

# ------------------------------------------------- 4. 转换层签名 + 分流
rep(
    '''def _convert_doris_add_column(coldef: str, target_table: str, meta_fetcher=None) -> dict:
    """MySQL ADD COLUMN -> Doris ADD COLUMN (结构化结果)。

    ## CUSTOM-MODIFIED: 2026-12-14 MODIFY COLUMN 只同步 comment @ mavis
    ## 关联: docs/changelogs/2026-12-14_ddl-sync-doris-modify-comment-only.md
    ## meta_fetcher: callable(target_table, column) -> 列定义 dict | None
    ##   传了就启用 MODIFY COLUMN 分流 (注释变了 -> 只同步注释; 没变 -> 丢弃);
    ##   不传 (None) -> 行为与 2026-12-10 方案 A **完全一致** (整段剥离)。''',
    '''def _convert_doris_add_column(coldef: str, target_table: str, meta_fetcher=None,
                              source_comment_fetcher=None, source_table: str = "") -> dict:
    """MySQL ADD COLUMN -> Doris ADD COLUMN (结构化结果)。

    ## CUSTOM-MODIFIED: 2026-12-14 MODIFY COLUMN 只同步 comment @ mavis
    ## 关联: docs/changelogs/2026-12-14_ddl-sync-doris-modify-comment-only.md
    ## meta_fetcher: callable(target_table, column) -> Doris 列定义 dict | None
    ##   (类型/默认值照抄 Doris 侧现值)
    ## source_comment_fetcher: callable(source_table, column) -> 源库当前注释 | None
    ##   (判定「这条 ALTER 改没改注释」的基准)
    ##   两个都传了就启用 MODIFY COLUMN 分流
    ##   (注释变了 -> 只同步注释; 没变 -> 丢弃);
    ##   不传 (None) -> 行为与 2026-12-10 方案 A **完全一致** (整段剥离)。''',
)

rep(
    """            # ★ MODIFY COLUMN: 拆开看注释变没变 (2026-12-14)
            if unsupported == "MODIFY" and meta_fetcher is not None:
                action, frag, reason = _handle_doris_modify_column(
                    part, target_table, meta_fetcher)""",
    """            # ★ MODIFY COLUMN: 拆开看注释变没变 (2026-12-14)
            #   判定基准 = 源库当前 (改动前) 的注释 -> 两个 fetcher 都要
            if (unsupported == "MODIFY" and meta_fetcher is not None
                    and source_comment_fetcher is not None):
                action, frag, reason = _handle_doris_modify_column(
                    part, target_table, meta_fetcher,
                    source_comment_fetcher=source_comment_fetcher,
                    source_table=source_table)""",
)

# ------------------------------------------------- 5. 兼容入口
rep(
    '''def _to_doris_add_column(coldef: str, target_table: str, meta_fetcher=None) -> tuple:
    """MySQL ADD COLUMN -> Doris ADD COLUMN (兼容入口, 只返回 (sql, note))。

    剥掉 MySQL 专有子句 (ALGORITHM/LOCK/ENGINE/ROW_FORMAT/CHARSET/COLLATE/FIRST ...)
    与 Doris 侧不支持的列级子句 (MODIFY/CHANGE/DROP/ALTER COLUMN, ADD INDEX/KEY/...),
    保留 COMMENT / AFTER / NOT NULL / DEFAULT。

    Returns:
        (sql, note)  sql 空串 = 转换失败;  note = 转换说明 (写日志用)
    """
    result = _convert_doris_add_column(coldef, target_table, meta_fetcher=meta_fetcher)
    return result["sql"], result["note"]''',
    '''def _to_doris_add_column(coldef: str, target_table: str, meta_fetcher=None,
                         source_comment_fetcher=None, source_table: str = "") -> tuple:
    """MySQL ADD COLUMN -> Doris ADD COLUMN (兼容入口, 只返回 (sql, note))。

    剥掉 MySQL 专有子句 (ALGORITHM/LOCK/ENGINE/ROW_FORMAT/CHARSET/COLLATE/FIRST ...)
    与 Doris 侧不支持的列级子句 (MODIFY/CHANGE/DROP/ALTER COLUMN, ADD INDEX/KEY/...),
    保留 COMMENT / AFTER / NOT NULL / DEFAULT。

    meta_fetcher / source_comment_fetcher 见 _convert_doris_add_column() 的说明。

    Returns:
        (sql, note)  sql 空串 = 转换失败;  note = 转换说明 (写日志用)
    """
    result = _convert_doris_add_column(
        coldef, target_table,
        meta_fetcher=meta_fetcher,
        source_comment_fetcher=source_comment_fetcher,
        source_table=source_table,
    )
    return result["sql"], result["note"]''',
)

# ------------------------------------------------- 6. 编排层
rep(
    """    ## 每个同步对建一次 fetcher (按目标表缓存列定义) -> MODIFY COLUMN 能判断
    ## 「注释变没变」, 而不是无脑整段剥掉。
    meta_fetcher = _make_doris_column_meta_fetcher(pair)""",
    """    ## 每个同步对建一次 fetcher (按目标表缓存列定义) -> MODIFY COLUMN 能判断
    ## 「注释变没变」, 而不是无脑整段剥掉。
    meta_fetcher = _make_doris_column_meta_fetcher(pair)
    ## 判定基准 = 源库当前 (改动前) 的注释 -> 另建一个按源表缓存的取值器。
    ## CUSTOM-MODIFIED: 2026-12-14 @ mavis
    ## 关联: docs/changelogs/2026-12-14_ddl-sync-doris-modify-comment-only.md
    source_comment_fetcher = _make_source_column_comment_fetcher(pair)""",
)

rep(
    """                _conv = _convert_doris_add_column(
                    stmt["coldef"], target_table, meta_fetcher=meta_fetcher)""",
    """                _conv = _convert_doris_add_column(
                    stmt["coldef"], target_table,
                    meta_fetcher=meta_fetcher,
                    source_comment_fetcher=source_comment_fetcher,
                    source_table=table)""",
)

# ---------------------------------------------------------------- 应用
def apply_pairs(text, pairs):
    for old, new in pairs:
        n = text.count(old)
        if n != 1:
            print("!!! 匹配数不对 (%d): %s" % (n, old.splitlines()[0][:90]))
            sys.exit(1)
        text = text.replace(old, new)
    return text


def main():
    with io.open(PATH, "rb") as f:
        raw = f.read()
    text = apply_pairs(raw.decode("utf-8"), PAIRS)
    with io.open(PATH, "wb") as f:
        f.write(text.encode("utf-8"))
    out = text.encode("utf-8")
    print("OK 写入 %d bytes; CRLF=%d, 裸LF=%d, 替换符=%d" % (
        len(out), out.count(b"\r\n"),
        out.count(b"\n") - out.count(b"\r\n"),
        out.count(b"\xef\xbf\xbd"),
    ))


if __name__ == "__main__":
    main()
