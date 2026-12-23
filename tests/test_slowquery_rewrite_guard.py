# -*- coding: utf-8 -*-
"""慢查分析 —— 改写产物守卫的单元测试。

## CUSTOM-MODIFIED: 2026-12-23 新增 @ mavis
## 关联变更: docs/changelogs/2026-12-23_slowquery-rewrite-guard.md

覆盖：

* 语义守卫（纯函数）：顶层 DISTINCT / GROUP BY / LIMIT / UNION / WHERE 丢失
* EXPLAIN 试跑：报错 ⇒ 拒绝；通过 ⇒ 放行
* 降级：不合格 ⇒ 清空 rewrite_sql + 保留规则含义 + 写明原因
* 放行：合格 ⇒ **原样保留**（不能误杀正常的 or2in / orderbynull 改写）
"""

from sql.extensions.slowquery_analyzer.services import reporter, rewrite_guard


# ---------------------------------------------------------------- 语义守卫（纯函数）


def test_top_level_distinct_detection():
    """顶层 DISTINCT 的判据：第一个 SELECT 后面跟 DISTINCT"""
    assert rewrite_guard.has_top_level_distinct("SELECT DISTINCT * FROM t") is True
    assert rewrite_guard.has_top_level_distinct("select  distinct  a from t") is True
    assert rewrite_guard.has_top_level_distinct("SELECT DISTINCT a, b FROM t") is True
    # COUNT(DISTINCT x) 不是顶层 DISTINCT —— 不能误杀
    assert rewrite_guard.has_top_level_distinct("SELECT COUNT(DISTINCT x) FROM t") is False
    assert rewrite_guard.has_top_level_distinct("SELECT * FROM t") is False
    # 注释里的 DISTINCT 不算
    assert rewrite_guard.has_top_level_distinct("/* SELECT DISTINCT x */ SELECT * FROM t") is False


def test_semantic_guard_catches_lost_distinct():
    """★ distinctstar 规则：产物把 DISTINCT 删了 ⇒ 语义守卫必须拦下"""
    problems = rewrite_guard.semantic_regressions(
        "SELECT DISTINCT * FROM t_noindex_demo WHERE user_id = 88888",
        "SELECT * FROM t_noindex_demo WHERE user_id = 88888",
    )
    assert problems, "DISTINCT 丢失必须被拦下"
    assert "DISTINCT" in problems[0]


def test_semantic_guard_catches_lost_keywords():
    """关键结构丢失一律拦下"""
    assert rewrite_guard.semantic_regressions(
        "SELECT a FROM t WHERE b = 1 GROUP BY a", "SELECT a FROM t"
    )
    assert rewrite_guard.semantic_regressions(
        "SELECT a FROM t LIMIT 10", "SELECT a FROM t"
    )
    assert rewrite_guard.semantic_regressions(
        "SELECT a FROM t UNION SELECT b FROM t2", "SELECT a FROM t"
    )
    assert rewrite_guard.semantic_regressions(
        "SELECT a FROM t WHERE b = 1", "SELECT a FROM t"
    )


def test_semantic_guard_passes_good_rewrites():
    """★ 正常改写**不能**被误杀"""
    # or2in：WHERE 保留、没有丢结构
    assert rewrite_guard.semantic_regressions(
        "SELECT * FROM t WHERE biz_no = 'A' OR biz_no = 'B'",
        "select * from t where biz_no in ('A', 'B')",
    ) == []
    # orderbynull：只加 ORDER BY NULL
    assert rewrite_guard.semantic_regressions(
        "SELECT biz_no, COUNT(*) AS c FROM t WHERE update_time > 'x' GROUP BY biz_no HAVING c > 10",
        "select biz_no, COUNT(*) as c from t where update_time > 'x' group by biz_no having c > 10 order by null",
    ) == []


# ---------------------------------------------------------------- EXPLAIN 试跑


class _FakeResult:
    def __init__(self, error=""):
        self.error = error
        self.rows = []
        self.column_list = []


class _FakeEngine:
    """记录收到的 SQL，按预设返回错误"""

    def __init__(self, error=""):
        self.error = error
        self.calls = []

    def query(self, db_name=None, sql=None, close_conn=True, max_execution_time=None):
        self.calls.append({"db_name": db_name, "sql": sql})
        return _FakeResult(self.error)


def test_explain_check_rejects_on_error():
    """EXPLAIN 报错 ⇒ 拒绝，并把原因带回来"""
    eng = _FakeEngine("1054 Unknown column 'c' in 'where clause'")
    ok, reason = rewrite_guard.explain_check(eng, "appdb", "select 1 from t where c > 10")
    assert ok is False
    assert "1054" in reason
    # 走的是 EXPLAIN，**不是执行**
    assert eng.calls[0]["sql"].startswith("EXPLAIN ")


def test_explain_check_passes_when_no_error():
    eng = _FakeEngine("")
    ok, reason = rewrite_guard.explain_check(eng, "appdb", "select 1 from t")
    assert ok is True
    assert reason == ""


# ---------------------------------------------------------------- 降级 / 放行


def _suggestion(rewrite_sql, rule="having"):
    return {
        "rule_code": "REWRITE.%s" % rule,
        "source": "soar_online",
        "evidence_level": "inferred",
        "severity": "P2",
        "title": "soar 改写建议（%s 规则）" % rule,
        "detail": "soar 的 `%s` 规则把这条 SQL 改写成下面的形式。" % rule,
        "case": "",
        "evidence": {"rewrite_rule": rule},
        "rewrite_sql": rewrite_sql,
        "rewrite_source": "soar_rewrite",
    }


def test_guard_downgrades_bad_rewrite():
    """★ 不合格 ⇒ 降级为文字建议（清空 rewrite_sql，但保留规则含义 + 原因）"""
    bad = _suggestion("select biz_no, COUNT(*) as c from t where c > 10 group by biz_no")
    out = rewrite_guard.guard_rewrite(
        bad,
        original_sql="SELECT biz_no, COUNT(*) AS c FROM t GROUP BY biz_no HAVING c > 10",
        engine=_FakeEngine("1054 Unknown column 'c' in 'where clause'"),
        db_name="appdb",
        do_explain=True,
    )
    assert out["rewrite_sql"] == ""
    assert out["rule_code"] == "REWRITE.having"
    assert "未给出可用改写" in out["title"]
    assert "未通过校验" in out["detail"]
    assert out["evidence"]["rewrite_rejected"] is True
    assert out["evidence"]["rewrite_reject_reason"]
    assert "1054" in out["evidence"]["rewrite_reject_reason"]


def test_guard_keeps_good_rewrite():
    """★ 合格 ⇒ **原样保留**（不能误杀正常的 or2in 改写）"""
    good = _suggestion(
        "select * from t where biz_no in ('A', 'B')", rule="or2in"
    )
    out = rewrite_guard.guard_rewrite(
        good,
        original_sql="SELECT * FROM t WHERE biz_no = 'A' OR biz_no = 'B'",
        engine=_FakeEngine(""),
        db_name="appdb",
        do_explain=True,
    )
    assert out["rewrite_sql"] == "select * from t where biz_no in ('A', 'B')"
    assert not (out.get("evidence") or {}).get("rewrite_rejected")


def test_guard_without_explain_still_catches_semantic():
    """不做 EXPLAIN 试跑时，语义守卫依然生效（distinctstar 场景）"""
    bad = _suggestion("SELECT * FROM t_noindex_demo WHERE user_id = 88888", rule="distinctstar")
    out = rewrite_guard.guard_rewrite(
        bad,
        original_sql="SELECT DISTINCT * FROM t_noindex_demo WHERE user_id = 88888",
        engine=None,
        db_name=None,
        do_explain=False,
    )
    assert out["rewrite_sql"] == ""
    assert out["evidence"]["rewrite_rejected"] is True
    assert "DISTINCT" in out["evidence"]["rewrite_reject_reason"]


def test_guard_noop_when_no_rewrite_sql():
    """没有改写产物的建议原样返回"""
    item = _suggestion("")
    out = rewrite_guard.guard_rewrite(item, original_sql="SELECT 1", do_explain=False)
    assert out is item


# ---------------------------------------------------------------- 报告渲染


def test_reporter_renders_downgrade_note():
    """报告里要出现醒目的降级提示，且**不能**出现改写代码块"""
    ctx = {
        "sql_text": "SELECT DISTINCT * FROM t",
        "metrics": {"ts_cnt": 1},
        "suggestions": [
            {
                "rule_code": "REWRITE.distinctstar",
                "source": "soar_online",
                "evidence_level": "inferred",
                "severity": "P2",
                "title": "soar 改写建议（distinctstar 规则）（未给出可用改写）",
                "detail": "soar 的 `distinctstar` 规则命中了这条 SQL，但改写产物未通过校验："
                          "改写产物丢掉了顶层 DISTINCT（去重语义失效）。",
                "case": "",
                "evidence": {
                    "rewrite_rule": "distinctstar",
                    "rewrite_rejected": True,
                    "rewrite_reject_reason": "改写产物丢掉了顶层 DISTINCT（去重语义失效）",
                },
                "rewrite_sql": "",
                "rewrite_source": "",
            }
        ],
        "explain": None,
        "online_message": "",
        "notes": [],
    }
    md = reporter.render(ctx)
    assert "未通过校验" in md
    assert "已不给出可直接执行的改写 SQL" in md
    assert "```sql" not in md.split("## 六、附录")[0].split("### [待确认]")[1]
