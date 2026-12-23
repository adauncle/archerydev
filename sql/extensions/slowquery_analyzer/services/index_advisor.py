# -*- coding: utf-8 -*-
"""慢查分析 —— 索引顾问（**只读元数据** + 生成索引 DDL 建议）。

## CUSTOM-MODIFIED: 2026-12-23 新增 @ mavis
## 关联设计: docs/designs/2026-12-22_slowquery-analysis-export-design.md §3.7.5 / §10 Phase 3
## 关联变更: docs/changelogs/2026-12-23_slowquery-index-advisor-ddl.md

## 这个模块解决什么

Phase 3 交付后复核发现：报告能体现「该建索引」（扫描放大比 + 执行计划 ``type=ALL``），
但**给不出具体的 ``ALTER TABLE ... ADD INDEX``** ——
慢日志表里没有表结构/索引元数据，而 soar 的索引类规则需要连库才能出
（本项目的 soar 调用是**严禁连库**的红线）。

⇒ 本模块**自己**只读地查元数据、推断候选列、生成 DDL 文本。

## ★ 红线（本模块绝对不做的事）

* ❌ **不执行任何 DDL** —— 只**生成** DDL 文本给人看；
* ❌ **不使用 soar 的任何连库模式**（``online-dsn`` / ``test-dsn`` /
  ``allow-online-as-test`` 一律禁）—— 那些参数会把线上库 COPY 到测试库并执行；
* ❌ **不碰业务数据** —— 只读元数据表。

本模块只做三件事：

===========================  ==============  ==================================
动作                          性质            说明
===========================  ==============  ==================================
``SHOW INDEX FROM db.tbl``    只读元数据      表上已有哪些索引
``SHOW COLUMNS FROM db.tbl``  只读元数据      校验列真实存在
读 EXPLAIN 结果                只读           判断是不是全表扫描
===========================  ==============  ==================================

## ★ 三段证据链（缺一不给 DDL）

1. **EXPLAIN 说这条 SQL 在全表扫描**，且 ``possible_keys`` 为空
   ⇒ MySQL 自己都找不到可用候选索引。
   （``possible_keys`` **非空**的情况**不给"缺索引"建议** ——
   那是"有索引但优化器不选"，加索引解决不了。）
2. **表上确实没有**覆盖候选列的索引（``SHOW INDEX``）。
3. **候选列真实存在**（``SHOW COLUMNS``）⇒ 表名/列名全部来自**校验过的元数据**，
   **绝不把 SQL 文本里的字符串直接拼进 DDL**。

## 只建议单列索引

没有统计信息（选择性 / cardinality）就无法判断复合索引的列序，
硬给复合索引 DDL 是**拍脑袋**。其它候选列会作为"可考虑组成复合索引"写在文字里，
**不给 DDL**。

本模块**不 import 任何 django 模块**（engine 由调用方传入）⇒ 可脱离 Django 单测。
"""

import re

import sqlparse
from sqlparse import tokens as T
from sqlparse.sql import (
    Comparison,
    Function,
    Identifier,
    IdentifierList,
    Parenthesis,
    TokenList,
    Where,
)

#: 新来源标签（reporter 的 SOURCE_LABEL 要同步加）
SOURCE = "index_advisor"

#: 规则码
RULE_CODE = "IDX.missing_index"

#: 候选列的优先级（数字小的优先）
PRIORITY_EQUAL = 1   # 等值：col = const / col IN (...)
PRIORITY_JOIN = 2    # JOIN：a.col = b.col
PRIORITY_RANGE = 3   # 范围：col > const / LIKE
PRIORITY_SORT = 4    # ORDER BY
PRIORITY_GROUP = 5   # GROUP BY

#: 优先级 → 人话（写进报告）
PRIORITY_REASON = {
    PRIORITY_EQUAL: "等值过滤",
    PRIORITY_JOIN: "JOIN 条件",
    PRIORITY_RANGE: "范围过滤",
    PRIORITY_SORT: "排序列",
    PRIORITY_GROUP: "分组列",
}

#: 等值运算符
_EQUAL_OPS = ("=", "IN")
#: 范围运算符
_RANGE_OPS = (">", "<", ">=", "<=", "LIKE", "BETWEEN", "REGEXP", "RLIKE")

#: MySQL 标识符合法字符（建索引名时用）
_IDENT_RE = re.compile(r"[^0-9a-zA-Z_]")

#: 索引名最大长度（MySQL 限制）
MAX_INDEX_NAME = 64


# ---------------------------------------------------------------- 纯函数：SQL 结构解析


def _strip_quotes(name):
    """去掉反引号/引号"""
    if not name:
        return ""
    return str(name).strip().strip("`").strip('"').strip("'")


def _is_valid_identifier(name):
    """是不是一个可用的 MySQL 标识符（防注入的第一道）"""
    if not name:
        return False
    return bool(re.match(r"^[0-9a-zA-Z_$]+$", name))


def _classify_op(op):
    """运算符 → 优先级（None 表示不是候选列）"""
    op = (op or "").upper().strip()
    if op in _EQUAL_OPS:
        return PRIORITY_EQUAL
    if op in _RANGE_OPS:
        return PRIORITY_RANGE
    return None


def _identifier_parts(token):
    """从 Identifier 里取出 ``(限定符, 列名)``；不是普通列则返回 ``None``。

    ★ sqlparse 的 ``get_real_name()`` 对 ``db.tbl.col`` 这类**三段式**会返回中间那段
    （``tbl``）而不是真正的列名 ⇒ 必须先按"点数"把三段式剔掉。
    """
    if not isinstance(token, Identifier):
        return None
    dots = 0
    for sub in token.tokens:
        if sub.ttype is T.Punctuation and (sub.value or "") == ".":
            dots += 1
    if dots > 1:
        return None  # db.tbl.col —— 单表场景处理不了
    name = _strip_quotes(token.get_real_name())
    if not name:
        return None
    qualifier = _strip_quotes(token.get_parent_name()) or None
    return qualifier, name


def _comparison_sides(tok):
    """取比较式左右两侧（跳过空白）；取不到返回 ``(None, None)``"""
    sides = [t for t in tok.tokens if t.ttype is not T.Text.Whitespace]
    if not sides:
        return None, None
    return sides[0], sides[-1]


def _contains_select(node):
    """这个分组里是否有嵌套的 SELECT（= 子查询）"""
    for tok in node.tokens:
        if tok.ttype is T.Keyword.DML and (tok.value or "").upper() == "SELECT":
            return True
        if isinstance(tok, TokenList) and _contains_select(tok):
            return True
    return False


def extract_tables(sql):
    """从 SQL 里提取表与别名。

    :return: ``(tables, aliases)`` —— ``tables`` 是真实表名列表（保序、去重），
             ``aliases`` 是 ``{别名: 真实表名}``
    """
    tables = []
    aliases = {}
    try:
        stmts = sqlparse.parse(sql or "")
    except Exception:
        return tables, aliases

    for stmt in stmts:
        expect_table = False
        for tok in stmt.tokens:
            if tok.ttype is T.Keyword or tok.ttype is T.Keyword.DML:
                val = (tok.value or "").upper()
                if val in ("FROM", "JOIN", "UPDATE", "INTO"):
                    expect_table = True
                continue
            if not expect_table:
                continue
            if isinstance(tok, (Identifier, Function, IdentifierList)):
                items = tok.get_identifiers() if isinstance(tok, IdentifierList) else [tok]
                for item in items:
                    if not isinstance(item, Identifier):
                        continue
                    real = _strip_quotes(item.get_real_name())
                    alias = _strip_quotes(item.get_alias())
                    if not real:
                        continue
                    if real not in tables:
                        tables.append(real)
                    if alias:
                        aliases[alias] = real
                    # ★ 表名本身也映射到自己 —— 否则 ``FROM t x`` 搭配
                    #   ``WHERE t.col = 1``（用真表名限定）会被误判成"不属于该表"
                    aliases.setdefault(real, real)
                expect_table = False
    return tables, aliases


def extract_candidate_columns(sql):
    """从 SQL 里提取候选索引列。

    :return: list of ``(限定符|None, 列名, 优先级)``（按优先级、再按出现顺序）
    """
    out = []
    seen = set()
    try:
        stmts = sqlparse.parse(sql or "")
    except Exception:
        return out

    def _add(qualifier, column, priority):
        key = (qualifier, column, priority)
        if key in seen:
            return
        seen.add(key)
        out.append((qualifier, column, priority))

    def _handle_comparison(tok, ctx):
        left, right = _comparison_sides(tok)
        parts = _identifier_parts(left)
        if not parts:
            return
        op = None
        for t in tok.tokens:
            if t.ttype is T.Comparison:
                op = (t.value or "").upper()
                break
        if ctx == "join":
            # ★ JOIN 条件**两侧**都是候选列（两张表各受益）
            other = _identifier_parts(right)
            _add(parts[0], parts[1], PRIORITY_JOIN)
            if other:
                _add(other[0], other[1], PRIORITY_JOIN)
            return
        priority = _classify_op(op)
        if priority is None:
            return
        if ctx == "other":
            return  # HAVING / SET 里的多半是别名，不是列
        _add(parts[0], parts[1], priority)

    def _walk(node, ctx):
        expect_cols = None
        # ★ 还没配上运算符的列（``col IN (...)`` / ``col BETWEEN ...`` 这种
        #   sqlparse **不会**生成 Comparison 组的形式）
        pending = None

        for tok in node.tokens:
            # ★ 空白必须跳过 —— 否则 "ORDER BY" 与它后面的列之间隔着的空白
            #   会把"期待一个列"的标记提前清掉（排序/分组列就丢了）
            if tok.ttype is T.Text.Whitespace:
                continue
            if tok.ttype is T.Keyword or tok.ttype is T.Keyword.DML:
                val = (tok.value or "").upper()
                if val == "WHERE":
                    ctx = "where"
                    pending = None
                elif val == "ON":
                    ctx = "join"
                    pending = None
                elif val in ("ORDER BY", "GROUP BY"):
                    ctx = "sort"
                    expect_cols = (
                        PRIORITY_SORT if val == "ORDER BY" else PRIORITY_GROUP
                    )
                    pending = None
                elif val in ("HAVING", "SET", "VALUES", "LIMIT", "UNION"):
                    ctx = "other"
                    expect_cols = None
                    pending = None
                elif val == "IN" and pending and ctx in ("where", "join"):
                    _add(pending[0], pending[1], PRIORITY_EQUAL)
                    pending = None
                elif val == "BETWEEN" and pending and ctx in ("where", "join"):
                    _add(pending[0], pending[1], PRIORITY_RANGE)
                    pending = None
                continue

            if isinstance(tok, Comparison):
                _handle_comparison(tok, ctx)
                expect_cols = None
                pending = None
                continue

            if expect_cols is not None:
                if isinstance(tok, (Identifier, IdentifierList)):
                    items = tok.get_identifiers() if isinstance(tok, IdentifierList) else [tok]
                    for item in items:
                        parts = _identifier_parts(item)
                        if parts:
                            _add(parts[0], parts[1], expect_cols)
                    expect_cols = None
                    pending = None
                    continue
                expect_cols = None

            if isinstance(tok, Identifier):
                # 只在 WHERE / ON 语境里等 IN / BETWEEN 的"列"
                parts = _identifier_parts(tok)
                pending = parts if (parts and ctx in ("where", "join")) else None
                continue

            # ★ sqlparse 会把 "WHERE ..." 整段包成一个 ``Where`` token
            #   （它的 ttype 是 None，**不是** Keyword）⇒ 必须单独识别，
            #   否则 WHERE 里的比较会被当成"其它上下文"而漏掉。
            if isinstance(tok, Where):
                ctx = "where"
            if isinstance(tok, TokenList):
                # ★ 子查询里的列属于**内层**表 ⇒ 整个括号跳过，不归到外层表
                if isinstance(tok, Parenthesis) and _contains_select(tok):
                    continue
                _walk(tok, ctx)

    for stmt in stmts:
        _walk(stmt, "other")
    return out


def columns_for_table(sql, table, aliases=None):
    """挑出**属于某张表**的候选列。

    ★ 限定符为空（未写表名）时，**只有当整个语句只有一张表**才归属 ——
    多表时归属不明 ⇒ 不猜。

    :return: list of ``(列名, 优先级)``（按优先级排）
    """
    tables, alias_map = extract_tables(sql)
    if aliases:
        alias_map = dict(alias_map)
        alias_map.update(aliases)
    # ★ 该表必须是**本语句顶层**的表 —— 子查询里的表不在这里，
    #   否则外层的无限定列会被错记到内层表头上
    if table not in tables:
        return []
    candidates = extract_candidate_columns(sql)
    single_table = len(tables) <= 1

    picked = []
    for qualifier, column, priority in candidates:
        if qualifier:
            real = alias_map.get(qualifier) or alias_map.get(qualifier.lower())
            if real != table:
                continue
        else:
            if not single_table:
                continue  # 多表 + 无限定符 ⇒ 不猜
        if (column, priority) not in picked:
            picked.append((column, priority))
    picked.sort(key=lambda x: x[1])
    return picked


# ---------------------------------------------------------------- 只读元数据采集


def _query(engine, sql):
    """跑一条只读查询，返回 ``(rows, error)``"""
    try:
        rs = engine.query(sql=sql, close_conn=True)
    except Exception as exc:
        return [], "%s: %s" % (type(exc).__name__, exc)
    error = getattr(rs, "error", "") or ""
    if error:
        return [], error
    return list(getattr(rs, "rows", []) or []), ""


def fetch_table_indexes(engine, db_name, table):
    """读表上已有的索引。

    :return: ``{"names": set(索引名), "columns": set(被索引覆盖的列)}``；
             出错时返回 ``None``
    """
    if not _is_valid_identifier(table) or not _is_valid_identifier(db_name):
        return None
    sql = "SHOW INDEX FROM `%s`.`%s`" % (db_name, table)
    rows, error = _query(engine, sql)
    if error:
        return None
    names = set()
    columns = set()
    for row in rows:
        # SHOW INDEX 的列序：Table, Non_unique, Key_name, Seq_in_index, Column_name, ...
        if len(row) < 5:
            continue
        names.add(str(row[2]))
        columns.add(str(row[4]))
    return {"names": names, "columns": columns}


def fetch_table_columns(engine, db_name, table):
    """读表上真实存在的列。

    :return: set of 列名；出错时返回 ``None``
    """
    if not _is_valid_identifier(table) or not _is_valid_identifier(db_name):
        return None
    sql = "SHOW COLUMNS FROM `%s`.`%s`" % (db_name, table)
    rows, error = _query(engine, sql)
    if error:
        return None
    cols = set()
    for row in rows:
        if not row:
            continue
        cols.add(str(row[0]))
    return cols


# ---------------------------------------------------------------- DDL 生成


def build_index_name(table, columns, existing_names=None):
    """生成索引名（合法、唯一、长度合规）"""
    base = "idx_%s_%s" % (table, "_".join(columns))
    base = _IDENT_RE.sub("_", base)
    base = base[:MAX_INDEX_NAME]
    if not existing_names:
        return base
    if base not in existing_names:
        return base
    for i in range(2, 100):
        candidate = ("%s_%d" % (base[: MAX_INDEX_NAME - 3], i))[:MAX_INDEX_NAME]
        if candidate not in existing_names:
            return candidate
    return None


def build_index_ddl(db_name, table, columns, existing_names=None):
    """生成 ``ALTER TABLE ... ADD INDEX ...`` 文本。

    :return: DDL 字符串；**任何一环不满足**（标识���非法 / 索引名冲突 / 列不合法）
             返回 ``None``
    """
    if not columns:
        return None
    if not _is_valid_identifier(db_name) or not _is_valid_identifier(table):
        return None
    for col in columns:
        if not _is_valid_identifier(col):
            return None
    name = build_index_name(table, columns, existing_names)
    if not name:
        return None
    col_sql = ", ".join("`%s`" % c for c in columns)
    return (
        "ALTER TABLE `%s`.`%s` ADD INDEX `%s` (%s), ALGORITHM=INPLACE;"
        % (db_name, table, name, col_sql)
    )


# ---------------------------------------------------------------- 编排


def _explain_full_scan_tables(explain_columns, explain_rows):
    """从 EXPLAIN 里找出「全表扫描 + 没有候选索引」的表。

    :return: list of ``(表名, 该行的 rows 估算)``
    """
    if not explain_columns or not explain_rows:
        return []
    cols = [str(c).lower() for c in explain_columns]
    try:
        i_table = cols.index("table")
        i_type = cols.index("type")
        i_pk = cols.index("possible_keys")
        i_key = cols.index("key")
        i_rows = cols.index("rows")
    except ValueError:
        return []

    out = []
    for row in explain_rows:
        if len(row) <= max(i_table, i_type, i_pk, i_key, i_rows):
            continue
        table = str(row[i_table] or "").strip()
        rtype = str(row[i_type] or "").strip().upper()
        possible = str(row[i_pk] or "").strip()
        used = str(row[i_key] or "").strip()
        if not table or table.startswith("<"):
            continue  # 派生表 / 子查询别名不是真实表
        if rtype != "ALL":
            continue  # 只处理全表扫描
        if possible or used:
            continue  # ★ 有候选索引却没用 ⇒ 不是"缺索引"问题
        try:
            rows_est = int(row[i_rows])
        except (TypeError, ValueError):
            rows_est = 0
        out.append((table, rows_est))
    return out


def advise(engine, db_name, sql, explain_columns=None, explain_rows=None):
    """给一条 SQL 出索引建议。

    :param engine: 数据库引擎（**只读**用）
    :param db_name: 目标库
    :param sql: **被 EXPLAIN 的那份 SQL**（写语句场景是 dml2select 转出来的 SELECT）
    :param explain_columns: EXPLAIN 的列名
    :param explain_rows: EXPLAIN 的行
    :return: list of Suggestion dict
    """
    suggestions = []
    if not sql or not db_name or engine is None:
        return suggestions

    for table, rows_est in _explain_full_scan_tables(explain_columns, explain_rows):
        if not _is_valid_identifier(table):
            continue
        indexes = fetch_table_indexes(engine, db_name, table)
        if indexes is None:
            continue
        columns = fetch_table_columns(engine, db_name, table)
        if not columns:
            continue

        picked = columns_for_table(sql, table)
        if not picked:
            continue
        # 已经被索引覆盖的列 ⇒ 不重复建议
        usable = [(c, p) for c, p in picked if c not in indexes["columns"]]
        if not usable:
            continue
        column, priority = usable[0]
        if column not in columns:
            continue  # 双重保险：列必须真实存在

        ddl = build_index_ddl(db_name, table, [column], indexes["names"])
        if not ddl:
            continue

        others = [c for c, _ in usable[1:]]
        detail = (
            "这条 SQL 在 `%s`.`%s` 上做**全表扫描**"
            "（EXPLAIN：type=ALL，possible_keys 为空，预计扫描 %s 行），"
            "而该表现有索引只有 %s，**没有覆盖过滤列 `%s`**（%s）。"
            % (
                db_name,
                table,
                "{:,}".format(rows_est),
                "、".join("`%s`" % n for n in sorted(indexes["names"])) or "（无）",
                column,
                PRIORITY_REASON.get(priority, "候选列"),
            )
        )
        if others:
            detail += (
                "其它同样可考虑的候选列：%s。"
                "若这几个列常一起出现在条件里，可评估建**复合索引**，"
                "但列序取决于各列的选择性，本平台没有统计信息，**不给出复合索引 DDL**。"
                % "、".join("`%s`" % c for c in others)
            )
        detail += (
            "⚠️ 加索引会**重建表、占用额外磁盘空间、每次写入都要维护索引**；"
            "请先评估写入频率、磁盘余量与该列的选择性再执行。"
        )

        suggestions.append(
            {
                "rule_code": RULE_CODE,
                "source": SOURCE,
                # 「没有这个索引」是实测事实，但「该建什么索引」是推断 ⇒ 归到待确认项
                "evidence_level": "inferred",
                "severity": "P1",
                "title": "⭐ 缺少索引：%s.%s" % (table, column),
                "detail": detail,
                "case": "",
                "evidence": {
                    "table": "%s.%s" % (db_name, table),
                    "explain_type": "ALL",
                    "explain_possible_keys": "（空）",
                    "explain_rows_estimate": rows_est,
                    "existing_indexes": sorted(indexes["names"]),
                    "candidate_column": column,
                    "candidate_reason": PRIORITY_REASON.get(priority, ""),
                },
                "rewrite_sql": "",
                "rewrite_source": "",
                "ddl_sql": ddl,
            }
        )
    return suggestions
