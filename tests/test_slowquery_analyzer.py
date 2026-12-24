# -*- coding: utf-8 -*-
"""慢查日志分析（Phase 1）单元测试。

## CUSTOM-MODIFIED: 2026-12-22 新增 @ mavis
## 关联变更: docs/changelogs/2026-12-22_slowquery-phase1-l1-l2-report.md

覆盖：

* ``reporter`` 快照断言（纯函数，设计稿 §10 Phase 1 验收要求）
* L1 指标规则的分级阈值（设计稿 §3.2.2 / Phase 0.5 实测修正）
* L2 soar 解析：伪建议过滤 / 高频降级 / 已知误报 / **命令红线**
* 语句分类器（sqlparse 六分类 + 危险构造，设计稿 §3.6.8 样本矩阵的一部分）
* ``engine`` 编排（mock 掉 soar，全程不连库）
* 两个端点的参数校验 / 权限 / 落库
"""

import json

import pytest

from sql.extensions.slowquery_analyzer.models import (
    SlowQueryAnalysisBatch,
    SlowQueryAnalysisItem,
)
from sql.extensions.slowquery_analyzer.services import (
    classifier,
    engine,
    metrics_rules,
    reporter,
    soar_parser,
)


# ---------------------------------------------------------------- reporter 快照

FIXED_SUGGESTIONS = [
    {
        "rule_code": "M02_scan_amplify",
        "source": "metric_rule",
        "evidence_level": "measured",
        "severity": "P0",
        "title": "扫描放大比 67,000",
        "detail": "扫 67,473 行只返回 1 行。",
        "case": "",
        "evidence": {
            "scan_ratio": 67473.0,
            "rows_examined_sum": 67473,
            "rows_sent_sum": 1,
        },
        "rewrite_sql": "ALTER TABLE t ADD INDEX idx_a (a);",
        "rewrite_source": "",
    },
    {
        "rule_code": "ARG.002",
        "source": "soar_static",
        "evidence_level": "inferred",
        "severity": "P1",
        "title": "建议给字段加别名",
        "detail": "soar 的静态建议。",
        "case": "SELECT a FROM t",
        "evidence": {"soar_severity": "L2"},
        "rewrite_sql": "",
        "rewrite_source": "",
    },
]


def _ctx(**kw):
    ctx = {
        "instance_name": "dev_ins",
        "db_name": "appdb",
        "sql_fingerprint": "abc123",
        "start_time": "2026-12-22 00:00:00",
        "end_time": "2026-12-22 23:59:59",
        "engine_level": "static",
        "engine_used": "static",
        "analysis_scope": "full",
        "duration_ms": 12,
        "generated_at": "2026-12-22 10:00:00",
        "metrics": {"ts_cnt": 3, "Query_time_sum": 7.5},
        "suggestions": list(FIXED_SUGGESTIONS),
        "sources": [
            {"name": "平台指标规则（L1）", "covered": True, "note": ""},
            {"name": "soar 静态规则（L2）", "covered": True, "note": ""},
            {
                "name": "执行计划诊断（L3 在线 EXPLAIN）",
                "covered": False,
                "note": "本阶段未交付在线 EXPLAIN（Phase 2）",
            },
        ],
        "notes": [],
        "demoted_rules": ["ALI.001"],
        "soar_raw": {},
        "explain": None,
    }
    ctx.update(kw)
    return ctx


def test_reporter_snapshot_six_sections():
    md = reporter.render(_ctx())
    for seg in (
        "# 慢 SQL 优化报告",
        "## 一、基本信息",
        "## 二、结论速览",
        "## 三、待整改项",
        "## 四、待确认项",
        "## 五、执行计划",
        "## 六、附录",
    ):
        assert seg in md, "报告缺少段落：%s" % seg


def test_reporter_snapshot_measured_and_inferred_split():
    md = reporter.render(_ctx())
    # measured 进第三节，inferred 进第四节
    assert "### [P0] 扫描放大比 67,000" in md
    assert "### [待确认] 建议给字段加别名" in md
    third = md.split("## 三、待整改项")[1].split("## 四、待确认项")[0]
    assert "建议给字段加别名" not in third
    # 证据数字按千分位渲染
    assert "scan_ratio: 67,473" in md
    # 改写建议走代码块
    assert "```sql" in md
    assert "ALTER TABLE t ADD INDEX idx_a (a);" in md


def test_reporter_inferred_item_has_no_disclaimer_but_keeps_content():
    """★ 待确认项不再挂免责话术（「未经实测验证，请人工确认后再改」），
    但条目本身的内容（标题 / 规则码 / 说明 / 示例）一条都不能丢。"""
    md = reporter.render(_ctx())
    # 内容保留
    assert "### [待确认] 建议给字段加别名" in md
    assert "`ARG.002`" in md
    assert "soar 的静态建议。" in md
    assert "SELECT a FROM t" in md
    # 免责话术全部消失
    assert "本条由静态规则匹配得出" not in md
    assert "未经实测验证" not in md
    assert "请人工确认后再改" not in md
    # 证据等级只在「来源」标签里出现一次
    assert "（规则推断）" in md
    assert "## 四、待确认项（不直接算 P0，证据等级见每条「来源」）" in md


def test_reporter_never_shows_soar_score():
    md = reporter.render(_ctx())
    assert "★" not in md
    assert "0分" not in md


def test_reporter_distinguishes_no_problem_from_not_checked():
    """「没问题」与「没查到问题」必须分开说（设计稿 §3.7.9 硬规则 1）。"""
    md = reporter.render(_ctx(suggestions=[]))
    # L3 未覆盖 => 必须写"未覆盖"及原因
    assert "未覆盖" in md
    assert "Phase 2" in md
    # 没有建议 ≠ 没查过：措辞不能是"未发现问题"
    assert "未发现问题" not in md
    assert "未发现可自动判定的问题" in md


def test_reporter_max_items_folds_rest():
    sugg = []
    for i in range(8):
        sugg.append(
            {
                "rule_code": "M%02d_x" % i,
                "source": "metric_rule",
                "evidence_level": "measured",
                "severity": "P1",
                "title": "第 %d 条" % i,
                "detail": "",
                "case": "",
                "evidence": {},
                "rewrite_sql": "",
                "rewrite_source": "",
            }
        )
    md = reporter.render(_ctx(suggestions=sugg))
    assert md.count("### [P1]") == reporter.MAX_ITEMS
    assert "另有 **3** 条实测类建议已折叠" in md
    assert reporter.fold_count(sugg) == 3


def test_reporter_sort_order_p0_first():
    md = reporter.render(_ctx())
    assert md.index("### [P0]") < md.index("### [待确认]")


# ---------------------------------------------------------------- L1 指标规则


def _m(metrics, sql="", soar_skipped=False):
    return metrics_rules.evaluate(metrics, sql=sql, soar_skipped=soar_skipped)


def _code(hits):
    return [s["rule_code"] for s in hits]


def test_m02_scan_amplify_levels():
    hit = _m({"ts_cnt": 1, "Rows_sent_sum": 1, "Rows_examined_sum": 200000})
    s = [x for x in hit if x["rule_code"] == "M02_scan_amplify"][0]
    assert s["severity"] == "P1"
    assert s["evidence_level"] == "measured"

    hit = _m({"ts_cnt": 1, "Rows_sent_sum": 1, "Rows_examined_sum": 2000000})
    s = [x for x in hit if x["rule_code"] == "M02_scan_amplify"][0]
    assert s["severity"] == "P0"

    # ratio <= 100 不命中
    hit = _m({"ts_cnt": 1, "Rows_sent_sum": 1, "Rows_examined_sum": 100})
    assert "M02_scan_amplify" not in _code(hit)


def test_m06_lock_share_threshold():
    """Phase 0.5 E8：原来按 Lock_time_sum>0 判，99.27% 命中 = 纯噪声。"""
    hit = _m({"ts_cnt": 1, "Query_time_sum": 100, "Lock_time_sum": 5})
    assert "M06_lock_wait" not in _code(hit)

    hit = _m({"ts_cnt": 1, "Query_time_sum": 100, "Lock_time_sum": 20})
    s = [x for x in hit if x["rule_code"] == "M06_lock_wait"][0]
    assert s["severity"] == "P1"

    hit = _m({"ts_cnt": 1, "Query_time_sum": 100, "Lock_time_sum": 60})
    s = [x for x in hit if x["rule_code"] == "M06_lock_wait"][0]
    assert s["severity"] == "P0"


def test_m08_avg_time_levels():
    hit = _m({"ts_cnt": 10, "Query_time_sum": 110})  # avg = 11s
    s = [x for x in hit if x["rule_code"] == "M08_slow_avg"][0]
    assert s["severity"] == "P0"

    hit = _m({"ts_cnt": 10, "Query_time_sum": 50})  # avg = 5s
    s = [x for x in hit if x["rule_code"] == "M08_slow_avg"][0]
    assert s["severity"] == "P1"

    hit = _m({"ts_cnt": 10, "Query_time_sum": 20})  # avg = 2s
    s = [x for x in hit if x["rule_code"] == "M08_slow_avg"][0]
    assert s["severity"] == "P2"


def test_no_rule_depends_on_null_only_columns():
    """Phase 0.5 实测：这些列全表恒为 NULL，规则不得依赖它们。"""
    for code in (
        "M01_full_scan",
        "M03_cartesian",
        "M04_tmp_disk",
        "M05_filesort_disk",
        "M11_buffer_miss",
    ):
        assert code not in [c for c, _ in metrics_rules.RULES]
    hit = _m(
        {
            "ts_cnt": 1,
            "Full_scan_cnt": 999999,
            "Tmp_table_on_disk_cnt": 999999,
            "Filesort_on_disk_cnt": 999999,
        }
    )
    assert _code(hit) == []


def test_text_features_in_list():
    sql = "SELECT * FROM t WHERE id IN (%s)" % ",".join(str(i) for i in range(1, 151))
    feats = metrics_rules.text_features(sql)
    assert feats["max_in_list"] == 150
    assert feats["sample_len"] == len(sql)


def test_m12_huge_in_list():
    sql = "SELECT * FROM t WHERE id IN (%s)" % ",".join(str(i) for i in range(1, 1201))
    hit = _m({"ts_cnt": 1}, sql=sql)
    s = [x for x in hit if x["rule_code"] == "M12_huge_in_list"][0]
    assert s["severity"] == "P1"
    assert s["evidence"]["max_in_list"] == 1200


def test_m12b_long_stmt():
    sql = "SELECT * FROM t WHERE a = '%s'" % ("x" * 30050)
    hit = _m({"ts_cnt": 1}, sql=sql)
    s = [x for x in hit if x["rule_code"] == "M12b_long_stmt"][0]
    assert s["severity"] == "P1"
    assert s["evidence"]["soar_skipped_by_gate"] is False

    hit = _m({"ts_cnt": 1}, sql=sql, soar_skipped=True)
    s = [x for x in hit if x["rule_code"] == "M12b_long_stmt"][0]
    assert s["evidence"]["soar_skipped_by_gate"] is True
    assert "未做 soar 静态分析" in s["detail"]


def test_m13_big_payload():
    hit = _m({"ts_cnt": 1, "Bytes_sum": 10 * 102400})
    s = [x for x in hit if x["rule_code"] == "M13_big_payload"][0]
    assert s["severity"] == "P2"


# ---------------------------------------------------------------- L2 soar 解析


def test_build_cmd_never_contains_dsn():
    """安全红线（设计稿 §3.6.6）：soar 命令绝不能带 online-dsn / test-dsn。"""
    cmd = soar_parser.build_cmd("/opt/archery/bin/soar", "SELECT 1")
    assert cmd[0] == "/opt/archery/bin/soar"
    assert cmd[1] == "-report-type=json"
    assert cmd[2] == "-query=SELECT 1"
    assert len(cmd) == 3
    joined = " ".join(cmd)
    for bad in soar_parser.FORBIDDEN_ARGS:
        assert bad not in joined


def test_pseudo_items_filtered_before_severity_map():
    """判据是 Item 不是 Severity；过滤必须在等级映射之前。"""
    out = json.dumps(
        {
            "abc": {
                "OK": {"Item": "OK", "Severity": "L0", "Summary": "OK", "Content": ""},
                "ERR.000": {
                    "Item": "ERR.000",
                    "Severity": "L0",
                    "Summary": "parse failed",
                    "Content": "",
                },
                "SEC.001": {
                    "Item": "SEC.001",
                    "Severity": "L0",
                    "Summary": "TRUNCATE 属于高危操作",
                    "Content": "x",
                },
            }
        }
    )
    res = soar_parser.parse_soar_output(out, sql="SELECT a FROM t WHERE id=1")
    codes = [s["rule_code"] for s in res["suggestions"]]
    assert "OK" not in codes
    assert "ERR.000" not in codes
    assert "SEC.001" in codes, "L0 的真高危规则不能被误杀"
    assert res["status"] == "ok"


def test_map_severity_caps_inferred_at_p1():
    """设计稿 §3.7.7：inferred 一律不得进 P0。"""
    assert soar_parser.map_severity("L0") == "P1"
    assert soar_parser.map_severity("L1") == "P1"
    assert soar_parser.map_severity("L2") == "P1"
    assert soar_parser.map_severity("L3") == "P1"
    assert soar_parser.map_severity("L4") == "P2"
    assert soar_parser.map_severity("L8") == "P2"
    assert soar_parser.map_severity("") == "P2"


def test_demoted_codes_not_in_suggestions():
    out = json.dumps(
        {
            "abc": {
                "ALI.001": {
                    "Item": "ALI.001",
                    "Severity": "L4",
                    "Summary": "建议用 AS 声明别名",
                    "Content": "",
                },
                "ARG.002": {
                    "Item": "ARG.002",
                    "Severity": "L2",
                    "Summary": "参数建议",
                    "Content": "",
                },
            }
        }
    )
    res = soar_parser.parse_soar_output(out, sql="SELECT a FROM t")
    codes = [s["rule_code"] for s in res["suggestions"]]
    assert "ALI.001" not in codes
    assert "ARG.002" in codes
    assert "ALI.001" in res["demoted"]


def test_known_false_positive_facts():
    """平台侧事实判定优先于 soar（设计稿 §3.7.8）。"""
    fp, reason = soar_parser.is_known_false_positive("CLA.001", "SELECT a FROM t WHERE id=1")
    assert fp is True
    assert "WHERE" in reason
    fp, _ = soar_parser.is_known_false_positive("CLA.001", "SELECT a FROM t")
    assert fp is False

    fp, _ = soar_parser.is_known_false_positive("FUN.001", "SELECT COUNT(*) FROM t")
    assert fp is True
    fp, _ = soar_parser.is_known_false_positive("FUN.001", "SELECT a FROM t WHERE f(a)=1")
    assert fp is False


def test_parse_soar_output_json_fail():
    res = soar_parser.parse_soar_output("not json at all")
    assert res["status"] == "json_fail"
    assert res["suggestions"] == []


def test_soar_length_gate_skips_long_sql():
    res = soar_parser.run_static("x" * 30001, soar_path="/bin/true")
    assert res["status"] == "skipped_length"
    assert res["skipped"] is True
    assert res["suggestions"] == []


# ---------------------------------------------------------------- collector 取数口径


def test_aggregate_sql_uses_real_column_names():
    """慢日志表列名是大写开头的，模型字段名是小写 —— 聚合必须用表里的真实列名。

    (2026-12-22 端到端真跑才发现：拿 `Query_time_sum` 去 ORM aggregate 会 FieldError，
     而 `Bytes_sum` 这一列模型里压根没有。)
    """
    from sql.extensions.slowquery_analyzer.services import collector

    sql, params = collector.build_aggregate_sql(
        "1.2.3.4:3306", "abc123", "2026-12-01", "2026-12-02", db_name="appdb"
    )
    for col in collector.SUM_METRIC_COLUMNS + collector.MAX_METRIC_COLUMNS:
        assert "`%s`" % col in sql, "SQL 里缺列 %s" % col
    assert "hostname_max = %s" in sql
    assert "checksum = %s" in sql
    assert "ts_min BETWEEN %s AND %s" in sql
    assert "db_max = %s" in sql
    assert params == ["1.2.3.4:3306", "abc123", "2026-12-01", "2026-12-02", "appdb"]
    # 不能出现模型里根本不存在的 bytes_sum 之外的东西
    assert "Bytes_sum" in sql


def test_aggregate_sql_without_db_filter():
    from sql.extensions.slowquery_analyzer.services import collector

    sql, params = collector.build_aggregate_sql(
        "1.2.3.4:3306", "abc123", "2026-12-01", "2026-12-02"
    )
    assert "db_max = %s" not in sql
    assert len(params) == 4


# ---------------------------------------------------------------- 语句分类器


@pytest.mark.parametrize(
    "sql,expect",
    [
        ("SELECT id FROM t WHERE id=1", classifier.SELECT),
        ("WITH c AS (SELECT 1) SELECT * FROM c", classifier.SELECT),
        ("SHOW CREATE TABLE t", classifier.META),
        ("EXPLAIN SELECT 1", classifier.META),
        ("UPDATE t SET a=1 WHERE id=1", classifier.WRITE),
        ("INSERT INTO t (a) VALUES (1)", classifier.WRITE),
        ("DELETE FROM t WHERE id=1", classifier.WRITE),
        ("REPLACE INTO t (a) VALUES (1)", classifier.WRITE),
        ("TRUNCATE TABLE t", classifier.WRITE),
        ("LOAD DATA INFILE 'x' INTO TABLE t", classifier.WRITE),
        ("CREATE TABLE t (id int)", classifier.DDL),
        ("ALTER TABLE t ADD COLUMN a int", classifier.DDL),
        ("DROP TABLE t", classifier.DDL),
        ("CALL some_proc()", classifier.OTHER),
        ("SET @x=1", classifier.OTHER),
    ],
)
def test_classify(sql, expect):
    assert classifier.classify(sql)["category"] == expect


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM t INTO OUTFILE '/tmp/x'",
        "SELECT * FROM t FOR UPDATE",
        "SELECT * FROM t LOCK IN SHARE MODE",
        "SELECT GET_LOCK('a', 1)",
        "SELECT SLEEP(10)",
        "SELECT BENCHMARK(1000000, MD5('a'))",
        "SELECT 1; SELECT 2",
        "SELECT /*!50000 SQL_NO_CACHE */ * FROM t",
    ],
)
def test_classify_rejects(sql):
    r = classifier.classify(sql)
    assert r["category"] == classifier.REJECT
    assert r["reason"]


def test_analysis_scope_mapping():
    assert classifier.analysis_scope(classifier.SELECT) == "full"
    assert classifier.analysis_scope(classifier.META) == "full"
    assert classifier.analysis_scope(classifier.WRITE) == "static_only"
    assert classifier.analysis_scope(classifier.DDL) == "static_only"
    assert classifier.analysis_scope(classifier.REJECT) == "rejected"


# ---------------------------------------------------------------- engine 编排


def _fake_soar(suggestions=None, status="ok"):
    def _run(sql, **kw):
        return {
            "status": status,
            "suggestions": list(suggestions or []),
            "raw": {},
            "demoted": [],
            "dropped_fp": [],
            "pseudo": [],
            "message": "",
            "elapsed_ms": 1,
            "skipped": False,
        }

    return _run


SOAR_SUGGESTION = {
    "rule_code": "ARG.002",
    "source": "soar_static",
    "evidence_level": "inferred",
    "severity": "P1",
    "title": "soar 建议",
    "detail": "",
    "case": "",
    "evidence": {},
    "rewrite_sql": "",
    "rewrite_source": "",
}


def _data(sql="SELECT id FROM t WHERE id=1", **metrics):
    m = {"ts_cnt": 1, "Rows_sent_sum": 1, "Rows_examined_sum": 2000000, "Query_time_sum": 5}
    m.update(metrics)
    return {
        "instance_name": "dev_ins",
        "db_name": "appdb",
        "sample": sql,
        "fingerprint": "fp",
        "metrics": m,
    }


def test_engine_merges_l1_and_l2(monkeypatch):
    monkeypatch.setattr(soar_parser, "run_static", _fake_soar([SOAR_SUGGESTION]))
    res = engine.analyze(_data(), engine_level="static", generated_at="2026-12-22 10:00:00")
    codes = [s["rule_code"] for s in res["suggestions"]]
    assert "M02_scan_amplify" in codes
    assert "ARG.002" in codes
    assert res["level"] == "P0"
    assert res["engine_used"] == "static"
    assert res["analysis_scope"] == "full"
    # 报告里两者都出现
    assert "M02_scan_amplify" in res["report_md"]
    assert "ARG.002" in res["report_md"]
    # L3 未覆盖必须写进附录
    assert "未覆盖" in res["report_md"]


def test_engine_online_degrades_with_note(monkeypatch):
    monkeypatch.setattr(soar_parser, "run_static", _fake_soar(status="no_hit"))
    res = engine.analyze(_data(), engine_level="online", generated_at="2026-12-22 10:00:00")
    assert res["engine_used"] == "static"
    assert any("降级" in n for n in res["notes"])


def test_engine_rejected_statement_never_calls_soar(monkeypatch):
    called = []

    def _spy(sql, **kw):
        called.append(sql)
        return _fake_soar()(sql, **kw)

    monkeypatch.setattr(soar_parser, "run_static", _spy)
    res = engine.analyze(
        _data(sql="SELECT * FROM t INTO OUTFILE '/tmp/x'"),
        engine_level="static",
        generated_at="2026-12-22 10:00:00",
    )
    assert called == []
    assert res["analysis_scope"] == "rejected"
    assert any("未做 soar 静态分析" in n for n in res["notes"])
    # L2 必须如实写成"未覆盖 + 原因"，不能笼统说"没问题"
    l2 = [s for s in res["sources"] if "soar" in s["name"]]
    assert l2 and l2[0]["covered"] is False
    assert l2[0]["note"]


def test_engine_dedupes_same_rule_code(monkeypatch):
    dup = dict(SOAR_SUGGESTION)
    monkeypatch.setattr(soar_parser, "run_static", _fake_soar([dict(dup), dict(dup)]))
    res = engine.analyze(_data(), engine_level="static", generated_at="2026-12-22 10:00:00")
    codes = [s["rule_code"] for s in res["suggestions"]]
    assert codes.count("ARG.002") == 1


# ---------------------------------------------------------------- 端点


@pytest.mark.django_db
def test_start_single_requires_permission():
    """没有 sql.slowquery_analyze 权限时必须在进 view 之前就被拦下。

    注意: 这里**直接调被装饰的 view 函数**，不走 HTTP 链路。
    原因是 134 dev 上 403 错误页的渲染链会把 MySQL 连接掐断
    (OperationalError 2006) 并把事务打成 broken —— 上游 ddl_sync 的同款
    perm 守卫行为完全一样（见 tests/test_probe_403_upstream.py 的对照实验），
    所以这是 dev 环境既有行为，不是本次改动引入的。
    """
    from django.core.exceptions import PermissionDenied
    from django.test import RequestFactory

    from sql.extensions.slowquery_analyzer import views as sq_views
    from sql.models import Users

    user = Users.objects.create_user(
        username="no_slowquery_perm", password="pwd", email="no_perm@test.local"
    )
    request = RequestFactory().post("/slowquery/analysis/start_single/", {})
    request.user = user
    with pytest.raises(PermissionDenied):
        sq_views.start_single(request)


@pytest.mark.django_db
def test_start_single_missing_params(client, super_user):
    client.force_login(super_user)
    resp = client.post("/slowquery/analysis/start_single/", {}, HTTP_HOST="127.0.0.1")
    assert resp.status_code == 200
    body = json.loads(resp.content.decode())
    assert body["status"] == 1
    assert "缺少参数" in body["msg"]


@pytest.mark.django_db
def test_start_single_rejects_non_mysql(client, super_user, db_instance):
    db_instance.db_type = "redis"
    db_instance.save()
    client.force_login(super_user)
    resp = client.post(
        "/slowquery/analysis/start_single/",
        {"instance_name": db_instance.instance_name, "SQLId": "abc"},
        HTTP_HOST="127.0.0.1",
    )
    body = json.loads(resp.content.decode())
    assert body["status"] == 1
    assert "MySQL" in body["msg"]


@pytest.mark.django_db
def test_start_single_success_persists_item(client, super_user, db_instance, monkeypatch):
    from sql.extensions.slowquery_analyzer import views as sq_views

    monkeypatch.setattr(
        sq_views.collector,
        "collect_single",
        lambda *a, **kw: {
            "checksum": "abc",
            "fingerprint": "fp",
            "sample": "SELECT 1",
            "db_name": "appdb",
            "start_time": None,
            "end_time": None,
            "metrics": {"ts_cnt": 1},
            "history_rows": 1,
        },
    )
    monkeypatch.setattr(
        sq_views.engine,
        "analyze",
        lambda data, **kw: {
            "suggestions": [],
            "report_md": "# 慢 SQL 优化报告\n",
            "analysis_scope": "full",
            "engine_used": "static",
            "level": "",
            "sources": [],
            "notes": [],
            "demoted_rules": [],
            "soar_raw": {},
            "duration_ms": 5,
            "rejected_reason": "",
        },
    )
    client.force_login(super_user)
    resp = client.post(
        "/slowquery/analysis/start_single/",
        {"instance_name": db_instance.instance_name, "SQLId": "abc", "engine_level": "static"},
        HTTP_HOST="127.0.0.1",
    )
    body = json.loads(resp.content.decode())
    assert body["status"] == 0, body
    item = SlowQueryAnalysisItem.objects.get(id=body["data"]["item_id"])
    assert item.status == "success"
    assert item.checksum == "abc"
    assert item.instance_name == db_instance.instance_name
    batch = SlowQueryAnalysisBatch.objects.get(id=item.batch_id)
    assert batch.trigger_type == "single"
    assert batch.derive_status() == "success"


@pytest.mark.django_db
def test_item_endpoint_returns_report(client, super_user):
    batch = SlowQueryAnalysisBatch.objects.create(
        instance_name="dev_ins", db_name="appdb", engine_level="static", trigger_type="single"
    )
    item = SlowQueryAnalysisItem.objects.create(
        batch=batch,
        checksum="abc",
        instance_name="dev_ins",
        db_name="appdb",
        status="success",
        level="P1",
        report_md="# 慢 SQL 优化报告\n",
        suggestions=[{"rule_code": "M02_scan_amplify", "severity": "P0"}],
    )
    client.force_login(super_user)
    resp = client.get("/slowquery/analysis/item/%d/" % item.id, HTTP_HOST="127.0.0.1")
    body = json.loads(resp.content.decode())
    assert body["status"] == 0
    assert body["data"]["report_md"].startswith("# 慢 SQL 优化报告")
    assert body["data"]["level"] == "P1"
    assert len(body["data"]["suggestions"]) == 1


@pytest.mark.django_db
def test_item_endpoint_not_found(client, super_user):
    client.force_login(super_user)
    resp = client.get("/slowquery/analysis/item/999999/", HTTP_HOST="127.0.0.1")
    body = json.loads(resp.content.decode())
    assert body["status"] == 1
    assert "不存在" in body["msg"]
