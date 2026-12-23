# -*- coding: utf-8 -*-
"""慢查分析 —— EXPLAIN 改写器（**白名单式**，纯函数、无 IO）。

## CUSTOM-MODIFIED: 2026-12-22 新增 @ mavis
## 关联设计: docs/designs/2026-12-22_slowquery-analysis-export-design.md §3.6.5 / §3.6.4
## 关联变更: docs/changelogs/2026-12-22_slowquery-phase2-l3-online-explain.md

这是「原 SQL 绝不直接进执行通道」的**第二道闸门**（第一道是 :mod:`classifier`）。

**双重校验，不信任上游**：即使调用方已经把 SQL 交给分类器审过，本模块**再审一遍**，
因为「只加一个 EXPLAIN 前缀」这件事本身不能出错。

判定顺序：

    ① 条数必须 == 1（多语句拒绝，不丢弃）
    ② get_type() 必须是 SELECT（这一条同时覆盖 ``SELECT`` 与 ``WITH ... SELECT``，
       并把 ``WITH ... UPDATE`` 排除掉）
    ③ 首 token 必须在白名单（SELECT / WITH）
    ④ 拒绝 ``EXPLAIN ANALYZE``（MySQL 8.0.18+ 会**真执行**）
    ⑤ 危险构造扫描（复用 :func:`classifier.scan_dangerous`）
    ⑥ 通过 → ``"EXPLAIN " + sql``   ← 只加前缀，不改写语义、不动内容

**一致性原则（设计稿 §3.6.2.2）**：送进 EXPLAIN 的文本**必须就是被审计过的那一份**
（剥离注释后的 SQL），不是「原文加前缀」——
否则 MySQL 特注释 ``/*! … */`` 的内容会被原样交给服务端。
"""

import re

import sqlparse

from . import classifier

#: 允许加 EXPLAIN 前缀的首 token 白名单
ALLOWED_FIRST_TOKENS = ("SELECT", "WITH")

#: MySQL 8.0 的 MAX_EXECUTION_TIME 优化器提示（**5.7 不认**，会报 Unknown optimizer hint）
HINT_TEMPLATE = "/*+ MAX_EXECUTION_TIME(%d) */"

#: 支持 MAX_EXECUTION_TIME hint 的最低 MySQL 版本
HINT_MIN_VERSION = (8, 0, 0)


def first_token(sql):
    """取首个有效 token 的大写文本（跳过空白与注释）。

    :param sql: 已剥离注释的 SQL
    :return: 首个 token 的大写文本，取不到返回 ""
    """
    try:
        statement = sqlparse.parse(sql)[0]
    except Exception:  # pragma: no cover - 调用方已保证可解析
        return ""
    for token in statement.flatten():
        if token.is_whitespace or token.ttype is sqlparse.tokens.Comment:
            continue
        return token.value.upper()
    return ""


def has_explain_analyze(sql):
    """SQL 里是否含 ``EXPLAIN ANALYZE``（大小写不敏感）—— 实现放在分类器里，两处共用一份正则"""
    return classifier.has_explain_analyze(sql)


def is_select_statement(sql):
    """判定是否是「只读 SELECT」。

    * ``SELECT ...``            → True
    * ``WITH c AS (...) SELECT``→ True（CTE 里没有写）
    * ``WITH c AS (...) UPDATE``→ False（CTE 后面是写）
    * 其余                     → False

    用 ``get_type()`` 判定而不是看首 token —— 实测 sqlparse 对 CTE 是准的。
    """
    try:
        statement = sqlparse.parse(sql)[0]
    except Exception:  # pragma: no cover
        return False
    return (statement.get_type() or "").upper() == "SELECT"


def build_explain_sql(sql):
    """构造 EXPLAIN 语句（**只加前缀**）。

    :param sql: 待分析的 SQL（应当是分类器审计过的剥离注释版本）
    :return: ``(explain_sql, reason)`` —— 通过时 reason 为空串，拒绝时 explain_sql 为空串
    """
    text = (sql or "").strip()
    if not text:
        return "", "SQL 为空"

    # ① 条数必须 == 1
    try:
        statements = sqlparse.parse(text)
    except Exception as exc:
        return "", "SQL 解析失败：%s" % exc
    if len(statements) != 1:
        return "", "多语句（%d 条），不做在线分析" % len(statements)

    # ② 拒绝 EXPLAIN ANALYZE（**必须排在 SELECT 判定之前** ——
    #    `EXPLAIN ANALYZE SELECT ...` 的 get_type() 是 UNKNOWN，
    #    先判 SELECT 会给出"不是只读 SELECT"这种驴唇不对马嘴的原因）
    if has_explain_analyze(text):
        return "", "含 EXPLAIN ANALYZE（会真执行该语句），拒绝"

    # ③ 必须是只读 SELECT（同时排除 WITH ... UPDATE）
    if not is_select_statement(text):
        return "", "不是只读 SELECT，不做在线分析"

    # ④ 首 token 白名单
    first = first_token(text)
    if first not in ALLOWED_FIRST_TOKENS:
        return "", "首 token `%s` 不在白名单（%s），不做在线分析" % (
            first or "(空)",
            "/".join(ALLOWED_FIRST_TOKENS),
        )

    # ⑤ 危险构造
    dangerous = classifier.scan_dangerous(text)
    if dangerous:
        return "", "命中危险构造：%s" % "；".join(dangerous)

    return "EXPLAIN " + text, ""


def insert_timeout_hint(sql, timeout_ms, server_version=None):
    """把 ``MAX_EXECUTION_TIME`` 提示插到 SELECT 关键字之后（第一层超时）。

    * **仅 MySQL 8.0+**：5.7 不认这个 hint，会抛 ``Unknown optimizer hint``；
    * **仅以 SELECT 开头的语句**：CTE（``WITH ...``）的 hint 位置不唯一，
      插错位置反而改变语义 ⇒ CTE 走第二层超时（session 变量）;
    * 其它版本 / 形态 → **原样返回**。

    :param sql: SQL 文本
    :param timeout_ms: 超时毫秒
    :param server_version: MySQL 版本元组，如 ``(8, 0, 22)``；``None`` 表示未知
    :return: 加了 hint 的 SQL
    """
    text = (sql or "").strip()
    if not text or not timeout_ms:
        return text
    if not server_version or tuple(server_version) < HINT_MIN_VERSION:
        return text
    if not text.upper().startswith("SELECT"):
        return text

    hint = HINT_TEMPLATE % int(timeout_ms)
    # 只替换**第一个** SELECT 关键字（大小写不敏感），且必须位于词首。
    # ★ 关键字与 hint 之间**必须有空格** —— MySQL 的 hint 语法要求
    #   `SELECT /*+ ... */`（贴着写会被当成注释，hint 直接失效）。
    return re.sub(r"^(\s*select\b)", r"\1 " + hint + " ", text, count=1, flags=re.I)
