"""Archery 侧自算的缺索引建议 —— 路 2 核心模块。

## CUSTOM-MODIFIED: RaccoonX 接入 Archery Phase 1 (路 2) @ 2026-10-29 @ mavis
## 关联设计: docs/designs/2026-10-28_raccoonx-integration-design-v2.md
##           §「Phase 1 路线修订（路 2）」§C
## 关联 changelog: docs/changelogs/2026-10-29_raccoonx-phase1-implementation.md §6

## 背景 (Phase 0 实测)
RaccoonX v26.10.27.1 在 MySQL 8.0 上**给不出**「建议加索引」结论 (生死线判定 = 结局 C):
  路径 A: index_health.analyze_mysql_indexes 用 5.7 的 performance_schema.table_statistics
          (8.0 已移除) → ERROR 1146 → 被 except 吞掉 → missing_indexes 恒空
  路径 B: engine.py:1084 的 index_health_result 只对 DM8 赋值, MySQL 分支不调
  路径 C: slow_query.py 的 (SUM_ROWS_EXAMINED - SUM_ROWS_SENT) 无符号减法溢出
          → ERROR 1690 → 整条查询失败 → full_table_scan_sql 恒空
→ 决策人拍板路 2: **"缺索引 → CREATE INDEX DDL" 由本模块在 Archery 侧自算。**

## ⚠️ 本模块最大的风险点: 假阳性
过滤不全 → 给 DBA 一堆没用的建索引建议 → 业务不信 → **重演 8/19**。
→ 过滤规则写死 + 配单测 + **排除原因落库** (详情页可追溯「为什么这条没建议」)。

## 设计原则: 只做能确定的, 不猜
解析不出列的 SQL **不出建议** (宁可少给, 不可给错)。
RaccoonX 自己的 issue 清单照常展示 —— 那是另一条链路, 不受影响。
"""

import logging
import re

logger = logging.getLogger("default")


# ===========================================================================
# 阈值 (集中放这里, 便于调整 + 单测引用)
# ===========================================================================

## 扫描行数达到这个量级算高风险
HIGH_ROWS_THRESHOLD = 100000
## 扫描行数达到这个量级算中风险
MEDIUM_ROWS_THRESHOLD = 10000
## 一次巡检最多产出多少条索引建议 (防止刷屏)
MAX_ADVICE_PER_INSPECT = 50
## 一次巡检最多采集多少条候选 SQL
DEFAULT_CANDIDATE_LIMIT = 50
## 复合索引最多带几个列 (MySQL 左前缀原则, 太多列索引会变胖)
MAX_INDEX_COLUMNS = 3
## MySQL 索引名最长 64 字符
MAX_INDEX_NAME_LEN = 64


# ===========================================================================
# SQL 形态识别 (正则)
# ===========================================================================

## SELECT 开头
_RE_SELECT_HEAD = re.compile(r"^\s*select\b", re.I)
## 写操作
_RE_WRITE = re.compile(r"^\s*(insert|update|delete|replace)\b", re.I)
## 元数据查询: SHOW / information_schema / performance_schema / mysql.*
## ⚠️ `mysql` 在 digest 文本里是带反引号的 (`mysql`.`user`), 点号两侧都可能带空格
_RE_META = re.compile(
    r"(^\s*show\b)|(\binformation_schema\b)|(\bperformance_schema\b)"
    r"|(\bmysql\b\s*`?\s*\.\s*`?)",
    re.I,
)
## 聚合函数 (最外层)
_RE_AGG = re.compile(r"\b(count|sum|avg|min|max)\s*\(", re.I)
## JOIN
_RE_JOIN = re.compile(r"\bjoin\b", re.I)
## EXISTS 子查询
_RE_EXISTS = re.compile(r"\bexists\b", re.I)
## SELECT 出现次数 (判子查询)
_RE_SELECT_ANY = re.compile(r"\bselect\b", re.I)
## OR 混合条件 (顶层判定改用 _split_top_level, 这个只做快速预筛)
_RE_OR = re.compile(r"\bor\b", re.I)
## 条件值是不是"另一个列" —— col = col 是连接条件, 不是过滤条件
_RE_VALUE_IS_COLUMN = re.compile(
    r"^`?[A-Za-z_][\w$]*`?(\s*\.\s*`?[A-Za-z_][\w$]*`?)?$",
)
## 不是列的"关键字值"
_RE_VALUE_KEYWORDS = {"NULL", "TRUE", "FALSE", "DEFAULT"}
## FROM 表名 (支持 `db`.`table` / `table` / db.table)
_RE_FROM = re.compile(
    r"\bfrom\s+(?P<t1>`?[A-Za-z_][\w$]*`?)(?:\s*\.\s*(?P<t2>`?[A-Za-z_][\w$]*`?))?",
    re.I,
)
## WHERE 子句
_RE_WHERE = re.compile(r"\bwhere\b(?P<rest>.*)$", re.I | re.S)
## WHERE 之后需要截断的尾部
_RE_TAIL = re.compile(
    r"\b(group\s+by|order\s+by|having|limit|union|for\s+update)\b", re.I,
)
## 单个条件: **限定列** + 操作符 + 值
## ⚠️ MySQL digest 文本里列名常带表限定 —— 134 dev 实测样本:
##    SELECT `query_log` . `id` AS `id` ... WHERE ( `query_log` . `favorite` = ? AND ... )
##    注意 digest 会在点号两侧加空格 (`query_log` . `favorite`)
_RE_COND_QUALIFIED = re.compile(
    r"^\s*(?P<qual>`?[A-Za-z_][\w$]*`?)\s*\.\s*(?P<col>`?[A-Za-z_][\w$]*`?)"
    r"\s*(?P<op><>|!=|<=|>=|=|<|>|in)\s*"
    r"(?P<val>.+?)\s*$",
    re.I,
)
## 单个条件: 裸列 + 操作符 + 值
_RE_COND = re.compile(
    r"^\s*(?P<col>`?[A-Za-z_][\w$]*`?)"
    r"\s*(?P<op><>|!=|<=|>=|=|<|>|in)\s*"
    r"(?P<val>.+?)\s*$",
    re.I,
)

## 支持的操作符: 等值 / IN / 范围
## 注意 **不含 != / <>** —— 非等值条件用不上索引, 出了建议就是错的
_SUPPORTED_OPS = ("=", "IN", ">", ">=", "<", "<=")
## 范围类操作符 (复合索引里排在等值列之后)
_RANGE_OPS = (">", ">=", "<", "<=")


# ===========================================================================
# 假阳性过滤
# ===========================================================================

def is_false_positive(sql):
    """假阳性过滤。

    Returns:
        (是否排除, 排除原因)。未排除时原因为空串。

    三类必过滤 (设计 v2 §C.1):
      1. 计数查询   —— 聚合函数 COUNT/SUM/AVG/MIN/MAX 出现在最外层
      2. 写操作     —— INSERT/UPDATE/DELETE/REPLACE
      3. 元数据查询 —— SHOW / information_schema / performance_schema / mysql.*
    """
    s = (sql or "").strip()
    if not s:
        return True, "空 SQL"
    if _RE_WRITE.match(s):
        return True, "写操作: 非 SELECT, 不适用索引建议"
    if _RE_META.search(s):
        return True, "元数据查询: 非业务表"
    if _RE_AGG.search(s):
        return True, "聚合查询: 索引不改变聚合结果"
    return False, ""


# ===========================================================================
# 列解析
# ===========================================================================

def _strip_backtick(name):
    """去掉标识符的反引号。"""
    return (name or "").strip().strip("`")


def _strip_outer_parens(text):
    """剥掉整段文本最外层的成对括号。

    ⚠️ MySQL digest 会把每个比较表达式都包一层括号 —— 134 dev 实测样本:
        WHERE ( ( `id` > ? ) ) AND ( ( `id` < ? ) OR ( ( `id` = ? ) ) )
        WHERE ( `query_log` . `favorite` = ? AND `query_log` . `username` = ? )
    不剥掉就没法按条件拆开。
    """
    s = (text or "").strip()
    while s.startswith("(") and s.endswith(")"):
        depth = 0
        matched_end = False
        for i, ch in enumerate(s):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    if i == len(s) - 1:
                        matched_end = True
                    break
        if not matched_end:
            break
        s = s[1:-1].strip()
    return s


def _is_word_char(ch):
    return bool(ch) and (ch.isalnum() or ch in "_$")


def _split_top_level(text, keyword="AND"):
    """按**顶层**关键字切分 (括号内的不算)。

    Returns:
        list[str] —— 至少 1 段
    """
    s = text or ""
    kw = keyword.upper()
    kw_len = len(kw)
    parts = []
    buf = []
    depth = 0
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if ch == "(":
            depth += 1
            buf.append(ch)
            i += 1
            continue
        if ch == ")":
            depth -= 1
            buf.append(ch)
            i += 1
            continue
        if depth == 0 and s[i:i + kw_len].upper() == kw:
            before_ok = i == 0 or not _is_word_char(s[i - 1])
            after_idx = i + kw_len
            after_ok = after_idx >= n or not _is_word_char(s[after_idx])
            if before_ok and after_ok:
                parts.append("".join(buf))
                buf = []
                i = after_idx
                continue
        buf.append(ch)
        i += 1
    parts.append("".join(buf))
    return [p.strip() for p in parts]


def _has_top_level(text, keyword="AND"):
    """文本里是否存在顶层关键字。"""
    return len(_split_top_level(text, keyword)) > 1


def analyze_sql(sql, default_schema=""):
    """解析一条 SQL, 返回结构化结果。

    Returns:
        dict:
          ok        bool  —— 是否解析成功
          reason    str  —— 失败原因 (ok=True 时为空串)
          columns   list —— 等值列在前、范围列在后的候选索引列
          schema    str  —— 库名
          table     str  —— 表名
    """
    s = (sql or "").strip()
    result = {
        "ok": False, "reason": "", "columns": [], "schema": "", "table": "",
    }
    if not s:
        result["reason"] = "空 SQL"
        return result
    if not _RE_SELECT_HEAD.match(s):
        result["reason"] = "非 SELECT 语句"
        return result
    if _RE_JOIN.search(s):
        result["reason"] = "多表 JOIN, 无法确定索引归属"
        return result
    if _RE_EXISTS.search(s):
        result["reason"] = "含 EXISTS 子查询"
        return result
    if len(_RE_SELECT_ANY.findall(s)) > 1:
        result["reason"] = "含子查询"
        return result

    fm = _RE_FROM.search(s)
    if not fm:
        result["reason"] = "解析不出 FROM 表名"
        return result
    raw_t1 = fm.group("t1") or ""
    raw_t2 = fm.group("t2") or ""
    if raw_t2:
        schema = _strip_backtick(raw_t1)
        table = _strip_backtick(raw_t2)
    else:
        schema = (default_schema or "").strip()
        table = _strip_backtick(raw_t1)
    if not table:
        result["reason"] = "解析不出表名"
        return result

    from_tail = s[fm.end():]
    wm = _RE_WHERE.search(from_tail)
    if not wm:
        result["reason"] = "无 WHERE 条件 (全表扫描定位不到列)"
        return result
    before_where = from_tail[:wm.start()]
    if "," in before_where:
        result["reason"] = "多表 (逗号连接)"
        return result

    where_part = _RE_TAIL.split(wm.group("rest"))[0]
    if not where_part.strip():
        result["reason"] = "WHERE 条件为空"
        return result

    eq_cols, range_cols, reason = _parse_conditions(where_part, table)
    if reason:
        result["reason"] = reason
        return result

    columns = (eq_cols + range_cols)[:MAX_INDEX_COLUMNS]
    if not columns:
        result["reason"] = "未解析出任何索引列"
        return result

    result["ok"] = True
    result["columns"] = columns
    result["schema"] = schema
    result["table"] = table
    return result


def _parse_conditions(where_part, table=None):
    """拆 WHERE 条件, 提取等值列 / 范围列。

    ⚠️ 同一列可能被多个条件命中 (134 dev 实测样本:
        WHERE `create_time` >= ? AND `create_time` <= ?
       → 去重后只留一个, 否则会生成 `INDEX (create_time, create_time)` 这种非法 DDL)

    Returns:
        (eq_cols, range_cols, reason) —— reason 非空表示解析失败
    """
    eq_cols, range_cols = [], []
    seen = set()
    for seg in _split_top_level(_strip_outer_parens(where_part), "AND"):
        if not seg:
            return [], [], "WHERE 条件为空"
        inner = _strip_outer_parens(seg)
        # MySQL digest 常把整个 AND 表达式再包一层括号, 剥完还有顶层 AND 就再拆一层
        sub_segs = _split_top_level(inner, "AND") if _has_top_level(inner, "AND") \
            else [inner]
        for sub in sub_segs:
            sub = _strip_outer_parens(sub)
            if not sub:
                return [], [], "WHERE 条件为空"
            if _has_top_level(sub, "OR"):
                return [], [], "含 OR 混合条件"
            col, op, ok, why = _parse_condition(sub, table)
            if not ok:
                return [], [], why
            bucket = eq_cols if op in ("=", "IN") else range_cols
            # 同名列只保留第一次出现的 (大小写不敏感, 与 MySQL 列名语义一致)
            if col.lower() in seen:
                continue
            seen.add(col.lower())
            bucket.append(col)
    return eq_cols, range_cols, ""


def _parse_condition(cond, table=None):
    """解析单个 WHERE 条件。

    Args:
        cond: 单个条件文本 (已剥掉最外层括号)。
        table: FROM 里的表名 —— 用于校验限定列的表是否一致。

    Returns:
        (列名, 操作符, 是否成功, 失败原因)
    """
    qual = None
    m = _RE_COND_QUALIFIED.match(cond)
    if m:
        qual = _strip_backtick(m.group("qual"))
        col = _strip_backtick(m.group("col"))
        op = m.group("op").upper()
        val = m.group("val").strip()
    else:
        m = _RE_COND.match(cond)
        if not m:
            # 典型失败: 列被函数包裹 (DATE(create_time) = ?) / BETWEEN / 复杂表达式
            return "", "", False, "条件无法解析 (可能含函数包裹/BETWEEN/复杂表达式)"
        col = _strip_backtick(m.group("col"))
        op = m.group("op").upper()
        val = m.group("val").strip()

    if not col:
        return "", "", False, "条件无法解析 (列名为空)"
    if qual and table and qual != table:
        return "", "", False, "限定列的表 (%s) 与 FROM 表 (%s) 不一致" % (qual, table)
    if op not in _SUPPORTED_OPS:
        return "", "", False, "操作符 %s 不适用索引 (仅等值/IN/范围)" % op
    if op == "IN":
        if not (val.startswith("(") and val.endswith(")")):
            return "", "", False, "IN 条件格式异常"
        inner = val[1:-1].strip()
        if not inner:
            return "", "", False, "IN 列表为空"
        if _RE_SELECT_ANY.search(inner):
            return "", "", False, "IN 列表含子查询"
    else:
        if _RE_SELECT_ANY.search(val):
            return "", "", False, "条件值含子查询"
        if _RE_VALUE_IS_COLUMN.match(val) and val.upper() not in _RE_VALUE_KEYWORDS:
            # col = col 是连接条件, 不是过滤条件 → 对 col 建索引没意义
            return "", "", False, "条件值是另一个列 (连接条件, 非过滤条件)"
    return col, op, True, ""


def parse_where_columns(sql, default_schema=""):
    """解析 WHERE 条件里的列 (设计 v2 §C 的公开签名)。

    只支持单表简单等值/范围条件; JOIN / 子查询 / 函数包裹 / OR 混合 → 解析不出来返回 []。

    Returns:
        list[str] —— 等值列在前、范围列在后的候选索引列。解析失败返回 []。
    """
    info = analyze_sql(sql, default_schema)
    return info["columns"] if info["ok"] else []


# ===========================================================================
# 取数: 高扫描 SQL
# ===========================================================================

## ⚠️ CAST(... AS SIGNED) 是必须的:
## upstream RaccoonX 原 SQL 用 (SUM_ROWS_EXAMINED - SUM_ROWS_SENT), 两列都是
## BIGINT UNSIGNED, 任意一行 examined < sent 就无符号减法溢出 → ERROR 1690 →
## 整条查询失败 → 规则永不触发 (Phase 0 实测路径 C)。
## 加 CAST 后溢出消失, 已在 134 dev 实测验证。
HIGH_SCAN_SQL = """
SELECT
    SCHEMA_NAME,
    DIGEST_TEXT,
    COUNT_STAR AS exec_count,
    CAST(SUM_ROWS_EXAMINED AS SIGNED) AS rows_examined,
    CAST(SUM_ROWS_SENT AS SIGNED) AS rows_sent
FROM performance_schema.events_statements_summary_by_digest
WHERE SCHEMA_NAME IS NOT NULL
  AND DIGEST_TEXT IS NOT NULL
  AND DIGEST_TEXT LIKE 'SELECT%%'
  AND SUM_ROWS_EXAMINED > SUM_ROWS_SENT
ORDER BY (CAST(SUM_ROWS_EXAMINED AS SIGNED) - CAST(SUM_ROWS_SENT AS SIGNED)) DESC
LIMIT %s
"""


def collect_high_scan_sql(conn, limit=DEFAULT_CANDIDATE_LIMIT):
    """从 performance_schema 取高扫描 SQL。

    Args:
        conn: PyMySQL 连接 (连目标实例, 不指定默认库)。
        limit: 最多取多少条。

    Returns:
        list[dict] —— 每条含 schema / sql / exec_count / rows_examined / rows_sent。

    Raises:
        Exception: 查询失败时向上抛 (上层标 task failed)。
    """
    with conn.cursor() as cur:
        cur.execute(HIGH_SCAN_SQL, (int(limit),))
        rows = list(cur.fetchall())

    results = []
    for row in rows:
        # pymysql 默认 tuple 行; DictCursor 则是 dict
        if isinstance(row, dict):
            data = row
        else:
            data = {
                "SCHEMA_NAME": row[0], "DIGEST_TEXT": row[1],
                "exec_count": row[2], "rows_examined": row[3],
                "rows_sent": row[4],
            }
        results.append({
            "schema": data.get("SCHEMA_NAME") or "",
            "sql": data.get("DIGEST_TEXT") or "",
            "exec_count": _to_int(data.get("exec_count")),
            "rows_examined": _to_int(data.get("rows_examined")),
            "rows_sent": _to_int(data.get("rows_sent")),
        })
    return results


def _to_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


# ===========================================================================
# 索引比对
# ===========================================================================

def fetch_existing_indexes(conn, schema, table):
    """取表上的现有索引。

    Returns:
        list[dict] —— [{"index_name":..., "columns":[...], "non_unique":int, "index_type":str}]
    """
    sql = (
        "SELECT INDEX_NAME, SEQ_IN_INDEX, COLUMN_NAME, NON_UNIQUE, INDEX_TYPE "
        "FROM information_schema.STATISTICS "
        "WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s "
        "ORDER BY INDEX_NAME, SEQ_IN_INDEX"
    )
    with conn.cursor() as cur:
        cur.execute(sql, (schema, table))
        rows = list(cur.fetchall())

    grouped = {}
    order = []
    for row in rows:
        if isinstance(row, dict):
            name = row.get("INDEX_NAME") or ""
            seq = row.get("SEQ_IN_INDEX") or 0
            col = row.get("COLUMN_NAME") or ""
            non_unique = row.get("NON_UNIQUE")
            idx_type = row.get("INDEX_TYPE") or ""
        else:
            name, seq, col, non_unique, idx_type = row[0], row[1], row[2], row[3], row[4]
        if name not in grouped:
            grouped[name] = {
                "index_name": name, "columns": [], "non_unique": non_unique,
                "index_type": idx_type,
            }
            order.append(name)
        grouped[name]["columns"].append(col)
    return [grouped[n] for n in order]


def fetch_table_columns(conn, schema, table):
    """取表的字段列表。"""
    sql = (
        "SELECT COLUMN_NAME FROM information_schema.COLUMNS "
        "WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s ORDER BY ORDINAL_POSITION"
    )
    with conn.cursor() as cur:
        cur.execute(sql, (schema, table))
        rows = list(cur.fetchall())
    cols = []
    for row in rows:
        cols.append((row.get("COLUMN_NAME") if isinstance(row, dict) else row[0]) or "")
    return cols


def missing_index_columns(conn, schema, table, columns):
    """比对 information_schema.STATISTICS, 判断候选列是否真的缺索引。

    判据 (保守):
      - 候选列的第一个列, 若已有某个索引的**首列**是它 → 认为已覆盖 → 返回 []
        (已有索引还建议建索引 = 业务不信的典型来源)
      - 候选列里有表上根本不存在的字段 → 返回 []
      - 字段全部已存在且首列没被覆盖 → 返回 candidates (全部都是缺的)

    Returns:
        list[str] —— 确实缺索引覆盖的候选列; 不缺则返回 []。
    """
    candidates = [c for c in (columns or []) if c]
    if not candidates:
        return []

    table_cols = set(fetch_table_columns(conn, schema, table))
    if not table_cols:
        # 表不存在 (或无权限读 information_schema) → 不出建议
        return []
    unknown = [c for c in candidates if c not in table_cols]
    if unknown:
        return []

    indexes = fetch_existing_indexes(conn, schema, table)
    leading = set()
    for idx in indexes:
        cols = idx.get("columns") or []
        if cols:
            leading.add(cols[0])
    if candidates[0] in leading:
        return []
    return candidates


# ===========================================================================
# DDL 生成
# ===========================================================================

def build_index_name(table, columns):
    """生成索引名: idx_<table>_<col1>[_<col2>...]，超长按 MySQL 上限截断。"""
    cols = [c for c in (columns or []) if c]
    if not cols:
        return ""
    name = "idx_" + table + "_" + "_".join(cols)
    if len(name) <= MAX_INDEX_NAME_LEN:
        return name
    # 截断: 保留 "idx_" 前缀, 尽量保留表名
    suffix = "_" + "_".join(cols)
    prefix = "idx_" + table
    budget = MAX_INDEX_NAME_LEN - len(suffix)
    if budget >= len("idx_") + 4:
        prefix = prefix[:budget]
    name = prefix + suffix
    return name[:MAX_INDEX_NAME_LEN]


def build_create_index_ddl(schema, table, columns, indexes=None):
    """生成 CREATE INDEX DDL。

    Returns:
        str —— 完整可执行的 DDL; 候选列为空时返回 ""。
    """
    cols = [c for c in (columns or []) if c]
    if not cols or not table:
        return ""
    idx_name = build_index_name(table, cols)
    col_list = ", ".join("`%s`" % c for c in cols)
    target = "`%s`.`%s`" % (schema, table) if schema else "`%s`" % table
    return "CREATE INDEX `%s` ON %s (%s);" % (idx_name, target, col_list)


def _level_for_rows(rows_examined):
    """按扫描行数定级别。"""
    if rows_examined >= HIGH_ROWS_THRESHOLD:
        return "high"
    if rows_examined >= MEDIUM_ROWS_THRESHOLD:
        return "medium"
    return "low"


def _filter_ratio(rows_examined, rows_sent):
    """过滤率 = (扫描 - 返回) / 扫描。"""
    if not rows_examined:
        return None
    return round((rows_examined - rows_sent) / float(rows_examined), 4)


# ===========================================================================
# 主入口
# ===========================================================================

def generate_index_advice(conn, limit=DEFAULT_CANDIDATE_LIMIT,
                          max_advice=MAX_ADVICE_PER_INSPECT):
    """主入口: 采集 → 过滤 → 解析 → 比对索引 → 生成建议。

    Args:
        conn: PyMySQL 连接 (连目标实例)。
        limit: 采集候选 SQL 条数上限。
        max_advice: 产出建议条数上限。

    Returns:
        (advices, skips)
          advices: list[dict] —— 建议列表
          skips:   list[dict] —— 被跳过的候选 + 原因 (落库, 详情页可追溯)
    """
    advices = []
    skips = []
    seen = set()

    try:
        candidates = collect_high_scan_sql(conn, limit=limit)
    except Exception as exc:  # noqa: BLE001
        logger.warning("采集高扫描 SQL 失败: %s", exc)
        raise

    for cand in candidates:
        sql = cand.get("sql") or ""
        schema_default = cand.get("schema") or ""

        excluded, reason = is_false_positive(sql)
        if excluded:
            skips.append({
                "sql": sql[:500], "reason": reason,
                "schema": schema_default, "table": "",
            })
            continue

        info = analyze_sql(sql, schema_default)
        if not info["ok"]:
            skips.append({
                "sql": sql[:500], "reason": info["reason"],
                "schema": info["schema"] or schema_default, "table": info["table"],
            })
            continue

        schema = info["schema"] or schema_default
        table = info["table"]
        columns = info["columns"]

        try:
            missing = missing_index_columns(conn, schema, table, columns)
        except Exception as exc:  # noqa: BLE001
            logger.warning("比对索引失败 %s.%s: %s", schema, table, exc)
            skips.append({
                "sql": sql[:500], "reason": "比对现有索引失败: %s" % exc,
                "schema": schema, "table": table,
            })
            continue

        if not missing:
            skips.append({
                "sql": sql[:500],
                "reason": "已有索引覆盖 (首列 %s 已在某索引的首位)" % (columns[0] if columns else "-"),
                "schema": schema, "table": table,
            })
            continue

        key = (schema, table, tuple(missing))
        if key in seen:
            continue
        seen.add(key)

        try:
            existing = fetch_existing_indexes(conn, schema, table)
        except Exception:  # noqa: BLE001
            existing = []

        ddl = build_create_index_ddl(schema, table, missing, existing)
        if not ddl:
            continue

        rows_examined = cand.get("rows_examined") or 0
        rows_sent = cand.get("rows_sent") or 0
        advices.append({
            "schema": schema,
            "table": table,
            "columns": missing,
            "affected_column": missing[0],
            "affected_object": ".".join([schema, table] + missing),
            "suggested_sql": ddl,
            "evidence_sql": sql[:2000],
            "rows_examined": rows_examined,
            "rows_sent": rows_sent,
            "filter_ratio": _filter_ratio(rows_examined, rows_sent),
            "exec_count": cand.get("exec_count") or 0,
            "existing_indexes": existing,
            "level": _level_for_rows(rows_examined),
            "extra": {"index_name": build_index_name(table, missing)},
        })

        if len(advices) >= max_advice:
            break

    return advices, skips
