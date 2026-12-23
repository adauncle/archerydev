# -*- coding: utf-8 -*-
"""慢查分析 —— 改写产物守卫（语义守卫 + EXPLAIN 试跑）。

## CUSTOM-MODIFIED: 2026-12-23 新增 @ mavis
## 关联设计: docs/designs/2026-12-22_slowquery-analysis-export-design.md §3.7.5
## 关联变更: docs/changelogs/2026-12-23_slowquery-rewrite-guard.md

## 为什么需要这道守卫

2026-12-23 在 134 dev 实测抓到 soar 的 **2 条 rewrite 规则产物有缺陷**：

* ``having``      —— 产物把 GROUP BY 的别名搬进 WHERE
  ⇒ MySQL 报 ``1054 Unknown column 'c' in 'where clause'``（**跑不了**）
* ``distinctstar`` —— 产物把 ``DISTINCT`` 删掉 ⇒ **语义变了**（去重失效）

平台原先只判「soar 有没有真的改写」（归一化后与原文不同即算改写），
**挡得住"原样回显"，挡不住"改写了但改坏了"** ⇒ 等于把坏 SQL 交给开发。

⇒ 这里加**两道守卫**：

1. **语义守卫**（纯函数，不连库）—— 改写后不能丢掉原 SQL 的关键语义结构；
2. **EXPLAIN 试跑**（只读，不执行）—— 改写产物在本库能不能被优化器接受。

任一不过 ⇒ **降级为文字建议**（清空 ``rewrite_sql``，保留规则含义 + 说明原因），
**不是丢弃** —— 规则本身仍有参考价值。

本模块**不 import 任何 django 模块**（engine 由调用方传入）⇒ 可脱离 Django 单测。
"""

import re

#: 改写产物的**说明文案**前缀（降级时写进 detail）
REJECTED_PREFIX = "改写产物未通过校验"

#: 注释（行注释 / 块注释）—— 判定关键字前先剥掉
_COMMENT_RE = re.compile(r"/\*.*?\*/|--[^\n]*", re.S)

#: 顶层 SELECT 的判据：第一个 SELECT 后面是否跟 DISTINCT（ALL 可选）
_TOP_DISTINCT_RE = re.compile(r"\bSELECT\b\s+(?:ALL\s+)?(DISTINCT)\b", re.I)

#: 需要「不许丢」的关键语义结构 —— (规则名, 关键字正则, 人类可读的丢失后果)
PRESERVE_KEYWORDS = (
    ("GROUP BY", re.compile(r"\bGROUP\s+BY\b", re.I), "分组语义丢失"),
    ("LIMIT", re.compile(r"\bLIMIT\b", re.I), "返回行数上限丢失"),
    ("UNION", re.compile(r"\bUNION\b", re.I), "集合语义丢失"),
    ("WHERE", re.compile(r"\bWHERE\b", re.I), "过滤条件丢失"),
)


def strip_comments(sql):
    """去掉注释（纯函数）"""
    return _COMMENT_RE.sub(" ", sql or "")


def has_top_level_distinct(sql):
    """原文的**顶层** SELECT 是否带 DISTINCT。

    ★ 取**第一个** ``SELECT`` 关键字后的下一个 token：
    ``SELECT COUNT(DISTINCT x)`` 的第一个 SELECT 后面跟的是 ``COUNT`` ⇒ 不算顶层 DISTINCT
    （否则会误杀大量正常 SQL）。
    判不出来时返回 False —— **保守放行**，不误杀。
    """
    text = strip_comments(sql)
    m = _TOP_DISTINCT_RE.search(text)
    return bool(m)


def semantic_regressions(original_sql, rewritten_sql):
    """语义守卫：改写产物相对原文丢了哪些关键语义结构。

    :param original_sql: 原始 SQL
    :param rewritten_sql: soar 的改写产物
    :return: list of str（人类可读的丢失说明）；**空列表 = 通过**
    """
    original = strip_comments(original_sql)
    rewritten = strip_comments(rewritten_sql)
    problems = []

    # ① 顶层 DISTINCT 丢失 —— distinctstar 规则的产物就是这样（去重失效）
    if has_top_level_distinct(original) and not has_top_level_distinct(rewritten):
        problems.append("改写产物丢掉了顶层 DISTINCT（去重语义失效）")

    # ② 关键结构丢失
    for name, pattern, consequence in PRESERVE_KEYWORDS:
        if pattern.search(original) and not pattern.search(rewritten):
            problems.append("改写产物丢掉了 %s（%s）" % (name, consequence))

    return problems


def explain_check(engine, db_name, sql, timeout_ms=30000):
    """EXPLAIN 试跑（**只读，不执行**）。

    :param engine: ``sql.engines`` 出来的引擎对象
    :param db_name: 目标库
    :param sql: 改写产物
    :return: ``(ok, reason)`` —— ``reason`` 为空串表示通过
    """
    if engine is None or not db_name or not sql:
        return False, "缺少可用的数据库连接信息，无法做 EXPLAIN 校验"
    try:
        rs = engine.query(
            db_name=db_name,
            sql="EXPLAIN " + sql,
            close_conn=True,
            max_execution_time=int(timeout_ms),
        )
    except Exception as exc:  # pragma: no cover - 兜底
        return False, "EXPLAIN 试跑异常：%s: %s" % (type(exc).__name__, exc)
    error = getattr(rs, "error", "") or ""
    if error:
        return False, "改写产物在本库无法执行 EXPLAIN：%s" % error
    return True, ""


def guard_rewrite(
    suggestion,
    original_sql,
    engine=None,
    db_name=None,
    do_explain=False,
    timeout_ms=30000,
):
    """给**一条** rewrite 建议过守卫；不合格就降级为文字建议。

    :param suggestion: rewrite 建议（``online.build_rewrite_suggestion`` 的产物）
    :param original_sql: 原始 SQL（语义守卫的比对基准）
    :param engine: 数据库引擎（``do_explain=True`` 时必需）
    :param db_name: 目标库
    :param do_explain: 是否做 EXPLAIN 试跑（**只对 SELECT 做** —— 见调用方注释）
    :param timeout_ms: EXPLAIN 超时
    :return: **新的** suggestion dict（不合格的那条会被就地降级）
    """
    rewritten = suggestion.get("rewrite_sql") or ""
    if not rewritten:
        return suggestion

    reasons = semantic_regressions(original_sql, rewritten)

    if not reasons and do_explain:
        ok, reason = explain_check(engine, db_name, rewritten, timeout_ms=timeout_ms)
        if not ok:
            reasons.append(reason)

    if not reasons:
        return suggestion

    reason_text = "；".join(reasons)
    rule = suggestion.get("evidence", {}).get("rewrite_rule") or suggestion.get("rule_code")

    evidence = dict(suggestion.get("evidence") or {})
    evidence["rewrite_rejected"] = True
    evidence["rewrite_reject_reason"] = reason_text
    evidence["rewrite_rule"] = rule

    return {
        "rule_code": suggestion.get("rule_code"),
        "source": suggestion.get("source"),
        "evidence_level": suggestion.get("evidence_level"),
        "severity": suggestion.get("severity"),
        "title": "%s（未给出可用改写）" % (suggestion.get("title") or ""),
        "detail": "soar 的 `%s` 规则命中了这条 SQL，但%s：%s。"
                  "因此**不给出具体改写 SQL**，仅保留这条规则作为文字提示，"
                  "请人工评估该方向。" % (rule, REJECTED_PREFIX, reason_text),
        "case": suggestion.get("case") or "",
        "evidence": evidence,
        "rewrite_sql": "",
        "rewrite_source": "",
    }
