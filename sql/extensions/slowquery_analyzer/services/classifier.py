# -*- coding: utf-8 -*-
"""慢查分析 —— 语句分类器（sqlparse，**不靠正则**）。

## CUSTOM-MODIFIED: 2026-12-22 新增 @ mavis
## 关联设计: docs/designs/2026-12-22_slowquery-analysis-export-design.md §3.6.2 / §3.6.4
## 关联变更: docs/changelogs/2026-12-22_slowquery-phase1-l1-l2-report.md

**红线**：这是"原 SQL 绝不直接进执行通道"的第一道闸门（Phase 2 的在线 EXPLAIN 依赖它）。

判定顺序固定为：

    ① 原文含 ``/*!``      → reject  （MySQL 特注释里的内容服务端会真执行，sqlparse 看不见）
    ② 多语句（条数 != 1） → reject  （必须拒绝，不能静默丢弃后面的语句）
    ③ 剥离注释后分类
    ④ 危险子句扫描        → reject
    ⑤ ``get_type()`` 为 UNKNOWN 时用首 token 兜底

实测依据（设计稿 §3.6.2.1，19 个样本逐条跑出来的）：

* ``get_type()`` 对 CTE 是准的（``WITH c AS (SELECT 1) SELECT ...`` → SELECT）
* ``get_type()`` 对 ``LOAD DATA`` / ``SHOW CREATE TABLE`` / ``CALL proc()`` / ``EXPLAIN ANALYZE`` 全是 UNKNOWN
  ⇒ **不能只看 get_type()**，UNKNOWN 一律走保守分支
* ``INTO OUTFILE`` / ``FOR UPDATE`` / ``GET_LOCK()`` / ``SLEEP()`` 的 ``get_type()`` **全是 SELECT**
  ⇒ 危险子句必须自己扫 token
* 字面量里的关键字、注释里的关键字都不会误判（真解析器比正则强）

本模块不 import django，可脱离 Django 直接单测。
"""

import re

import sqlparse

#: 分类结果
SELECT = "select"
META = "meta"
WRITE = "write"
DDL = "ddl"
OTHER = "other"
REJECT = "reject"

#: ``EXPLAIN ANALYZE`` —— MySQL 8.0.18+ 会**真执行**该语句 ⇒ 必须拦在分类器这一层
#: （设计稿 §3.6.8 样本 12）。注意：单纯的 ``EXPLAIN`` 不执行，是安全的 meta 语句。
EXPLAIN_ANALYZE_RE = re.compile(r"\bexplain\s+analyze\b", re.I)


def has_explain_analyze(sql):
    """SQL 里是否含 ``EXPLAIN ANALYZE``（大小写不敏感）"""
    return bool(EXPLAIN_ANALYZE_RE.search(sql or ""))

#: 允许进入在线执行通道（L3）的类别 —— Phase 1 不连库，这里只是把口径固定下来
ONLINE_ALLOWED = (SELECT, META)

#: get_type() 为 UNKNOWN 时按首 token 兜底
FIRST_TOKEN_MAP = {
    "SHOW": META,
    "DESC": META,
    "DESCRIBE": META,
    "EXPLAIN": META,
    "SELECT": SELECT,
    "WITH": SELECT,
    "INSERT": WRITE,
    "UPDATE": WRITE,
    "DELETE": WRITE,
    "REPLACE": WRITE,
    "TRUNCATE": WRITE,
    "LOAD": WRITE,
    "CREATE": DDL,
    "ALTER": DDL,
    "DROP": DDL,
    "RENAME": DDL,
    "CALL": OTHER,
    "SET": OTHER,
    "DO": OTHER,
    "HANDLER": OTHER,
    "LOCK": OTHER,
    "UNLOCK": OTHER,
    "GRANT": OTHER,
    "REVOKE": OTHER,
    "FLUSH": OTHER,
    "USE": OTHER,
    "ANALYZE": OTHER,
    "OPTIMIZE": OTHER,
    "REPAIR": OTHER,
    "CHECK": OTHER,
    "KILL": OTHER,
    "START": OTHER,
    "COMMIT": OTHER,
    "ROLLBACK": OTHER,
    "BEGIN": OTHER,
}

#: 危险构造（token 扫描）—— 每个都是"SELECT 语法上只读但有真实副作用"
DANGEROUS_PATTERNS = (
    # (说明, 需要的 token 序列)
    ("SELECT ... INTO OUTFILE / INTO DUMPFILE（写服务器本地文件）", ("INTO", "OUTFILE")),
    ("SELECT ... INTO DUMPFILE（写服务器本地文件）", ("INTO", "DUMPFILE")),
    ("SELECT ... FOR UPDATE（加行锁）", ("FOR", "UPDATE")),
    ("LOCK IN SHARE MODE（加行锁）", ("LOCK", "IN", "SHARE")),
    ("GET_LOCK()（占具名锁）", ("GET_LOCK",)),
    ("SLEEP()（占连接）", ("SLEEP",)),
    ("BENCHMARK()（烧 CPU）", ("BENCHMARK",)),
)


class ClassificationError(Exception):
    """分类失败（无法判定）"""


def _tokens(sql):
    """取语句的扁平 token 列表（跳过空白与注释）"""
    out = []
    for stmt in sqlparse.parse(sql):
        for token in stmt.flatten():
            if token.is_whitespace or token.ttype is sqlparse.tokens.Comment:
                continue
            out.append(token)
    return out


def _token_values(sql):
    """取 token 文本（大写），用于危险构造扫描"""
    return [t.value.upper() for t in _tokens(sql)]


def _has_sequence(values, seq):
    """判断 token 序列里是否出现 seq（连续）"""
    n = len(seq)
    for i in range(len(values) - n + 1):
        if values[i : i + n] == list(seq):
            return True
    return False


def scan_dangerous(sql):
    """扫描危险构造（SELECT 也有副作用的那几类）。

    :return: 命中的危险构造说明列表，空列表表示没命中
    """
    values = _token_values(sql)
    hits = []
    for desc, seq in DANGEROUS_PATTERNS:
        if _has_sequence(values, seq):
            hits.append(desc)
    return hits


def classify(sql):
    """把一条 SQL 归到六类之一。

    :param sql: 原始 SQL 文本
    :return: dict::

        {
            "category": "select" | "meta" | "write" | "ddl" | "other" | "reject",
            "reason": "",        # reject 时给出原因
            "stripped_sql": "",  # 剥离注释后的 SQL（送给下游的就是这一份）
            "statement_count": 1,
            "dangerous": [],
        }
    """
    result = {
        "category": REJECT,
        "reason": "",
        "stripped_sql": "",
        "statement_count": 0,
        "dangerous": [],
    }
    if not sql or not sql.strip():
        result["reason"] = "SQL 为空"
        return result

    # 剥离注释（**先做**，这样即使后面被拒，stripped_sql 也带得上，
    # 下游（改写器）能拿到"被审计过的那一份"文本而不是空串）
    try:
        stripped = sqlparse.format(sql, strip_comments=True).strip()
    except Exception as exc:
        result["reason"] = "SQL 解析失败：%s" % exc
        return result
    result["stripped_sql"] = stripped

    # ① MySQL 特注释：服务端会执行里面的内容，而 sqlparse 整体当注释吞掉
    if "/*!" in sql:
        result["reason"] = "含 MySQL 特注释 /*!（服务端会执行其中内容，静态分析不安全）"
        return result

    # ② EXPLAIN ANALYZE：MySQL 8.0.18+ 会**真执行**该语句（单纯的 EXPLAIN 不执行）
    if has_explain_analyze(sql):
        result["reason"] = "含 EXPLAIN ANALYZE（会真执行该语句），拒绝分析"
        return result

    # ③ 多语句
    try:
        statements = sqlparse.parse(sql)
    except Exception as exc:  # pragma: no cover - sqlparse 极少抛异常
        result["reason"] = "SQL 解析失败：%s" % exc
        return result
    result["statement_count"] = len(statements)
    if len(statements) != 1:
        result["reason"] = "多语句（%d 条），拒绝分析" % len(statements)
        return result

    # ④ 剥离注释后分类
    if not stripped:
        result["reason"] = "剥离注释后 SQL 为空"
        return result

    try:
        statement = sqlparse.parse(stripped)[0]
    except Exception as exc:  # pragma: no cover
        result["reason"] = "SQL 解析失败：%s" % exc
        return result

    sql_type = (statement.get_type() or "UNKNOWN").upper()

    if sql_type == "SELECT":
        category = SELECT
    elif sql_type == "UPDATE":
        category = WRITE
    elif sql_type == "INSERT":
        category = WRITE
    elif sql_type == "DELETE":
        category = WRITE
    elif sql_type == "REPLACE":
        category = WRITE
    elif sql_type == "TRUNCATE":
        category = WRITE
    elif sql_type == "CREATE":
        category = DDL
    elif sql_type == "ALTER":
        category = DDL
    elif sql_type == "DROP":
        category = DDL
    elif sql_type == "RENAME":
        category = DDL
    elif sql_type == "UNKNOWN":
        # ⑤ get_type() 认不出来时用首 token 兜底，认不出就归 other（保守：只跑 L1+L2，不连库）
        first = ""
        for token in statement.flatten():
            if token.is_whitespace or token.ttype is sqlparse.tokens.Comment:
                continue
            first = token.value.upper()
            break
        category = FIRST_TOKEN_MAP.get(first, OTHER)
    else:
        # CALL / SET / DO / SHOW 等
        first = ""
        for token in statement.flatten():
            if token.is_whitespace or token.ttype is sqlparse.tokens.Comment:
                continue
            first = token.value.upper()
            break
        category = FIRST_TOKEN_MAP.get(first, OTHER)
        if category in (SELECT, META):
            # 兜底表里没有的语句类型一律按 other 处理
            category = OTHER

    # ④ 危险构造扫描（SELECT 也要防副作用）
    dangerous = scan_dangerous(stripped)
    if dangerous:
        result["dangerous"] = dangerous
        result["reason"] = "命中危险构造：%s" % "；".join(dangerous)
        result["category"] = REJECT
        return result

    result["category"] = category
    return result


def analysis_scope(category):
    """分类 → 分析范围（设计稿 §4.3 的 analysis_scope 取值）。

    * ``full``          —— SELECT/META，可走 L1+L2+L3（Phase 2 才真正有 L3）
    * ``static_only``   —— 写语句 / DDL / other，只跑 L1+L2，**不连库**
    * ``rejected``      —— 被安全规则拦下
    """
    if category == REJECT:
        return "rejected"
    if category in ONLINE_ALLOWED:
        return "full"
    return "static_only"
