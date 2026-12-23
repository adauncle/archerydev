# -*- coding: utf-8 -*-
"""慢查日志分析（Phase 2 —— L3 在线 EXPLAIN）单元测试。

## CUSTOM-MODIFIED: 2026-12-22 新增 @ mavis
## 关联变更: docs/changelogs/2026-12-22_slowquery-phase2-l3-online-explain.md

覆盖：

* **设计稿 §3.6.8 的 14 个样本矩阵** —— 分类正确 + 改写器拒绝 + **不连库**
* EXPLAIN 改写器的白名单与各条拒绝路径（双重校验）
* 第一层超时 hint 的版本门槛（5.7 不认 ⇒ 不加）
* soar explain-digest 的输入格式（竖线表格）
* soar rewrite 的「逐条规则单独跑」与「没改写就不产出」
* ``engine`` 编排：online 档真跑 L3 / 失败降级 / static 档不连库
* ``reporter`` 第五段（执行计划 + 解读 + 降级标注）

**全程不连库**：L3 用假 engine / 假 soar 子进程。
"""

import pytest

from sql.extensions.slowquery_analyzer.services import (
    classifier,
    engine,
    explain_rewriter,
    online,
    reporter,
)


# ---------------------------------------------------------------- 设计稿 §3.6.8 样本矩阵

#: (样本, 期望分类, 期望改写器行为)
#: 期望改写器行为："allow" = 放行；"reject" = 拒绝并给出原因
MATRIX = [
    ("UPDATE t SET x=1 WHERE id=1", classifier.WRITE, "reject"),
    ("INSERT INTO t VALUES (1)", classifier.WRITE, "reject"),
    ("DELETE FROM t WHERE id=1", classifier.WRITE, "reject"),
    ("REPLACE INTO t VALUES (1)", classifier.WRITE, "reject"),
    ("TRUNCATE TABLE t", classifier.WRITE, "reject"),
    ("LOAD DATA INFILE 'x' INTO TABLE t", classifier.WRITE, "reject"),
    ("SELECT 1; UPDATE t SET x=1", classifier.REJECT, "reject"),
    ("WITH c AS (SELECT 1) UPDATE t SET x=1", classifier.WRITE, "reject"),
    ("-- 注释\nUPDATE t SET x=1", classifier.WRITE, "reject"),
    ("/*!50000 UPDATE t SET x=1 */", classifier.REJECT, "reject"),
    ("SELECT 'update t set x=1'", classifier.SELECT, "allow"),
    ("EXPLAIN ANALYZE UPDATE t SET x=1", classifier.REJECT, "reject"),
    ("SELECT * FROM t INTO OUTFILE '/tmp/x'", classifier.REJECT, "reject"),
    ("SELECT GET_LOCK('a',10)", classifier.REJECT, "reject"),
]


@pytest.mark.parametrize("sql,expected_category,expected_rewriter", MATRIX)
def test_matrix_classification_and_rewriter(sql, expected_category, expected_rewriter):
    """§3.6.8 的 14 个样本：分类正确 + 改写器判定正确"""
    cls = classifier.classify(sql)
    assert cls["category"] == expected_category, "分类错误：%s -> %s（原因：%s）" % (
        sql,
        cls["category"],
        cls["reason"],
    )
    explain_sql, reason = explain_rewriter.build_explain_sql(cls.get("stripped_sql") or "")
    if expected_rewriter == "allow":
        assert explain_sql.startswith("EXPLAIN "), "应当放行：%s" % sql
        assert not reason
    else:
        assert not explain_sql, "应当拒绝：%s" % sql
        assert reason


def test_matrix_dangerous_constructs_all_rejected():
    """危险构造一个都不能进 EXPLAIN"""
    for sql in (
        "SELECT * FROM t FOR UPDATE",
        "SELECT * FROM t LOCK IN SHARE MODE",
        "SELECT SLEEP(30)",
        "SELECT BENCHMARK(1000000, MD5('a'))",
        "SELECT * FROM t INTO DUMPFILE '/tmp/x'",
    ):
        cls = classifier.classify(sql)
        assert cls["category"] == classifier.REJECT, sql
        explain_sql, reason = explain_rewriter.build_explain_sql(cls["stripped_sql"])
        assert not explain_sql and reason, sql


def test_rewriter_rejects_multi_statement_without_dropping():
    """多语句必须「拒绝」，不能静默丢弃后面的语句"""
    cls = classifier.classify("SELECT 1; UPDATE t SET x=1")
    assert cls["category"] == classifier.REJECT
    assert "多语句" in cls["reason"]
    explain_sql, reason = explain_rewriter.build_explain_sql(cls["stripped_sql"])
    assert not explain_sql
    assert "多语句" in reason


def test_rewriter_rejects_explain_analyze():
    """EXPLAIN ANALYZE 会真执行 ⇒ 必须拒绝"""
    assert explain_rewriter.has_explain_analyze("EXPLAIN ANALYZE SELECT 1")
    assert explain_rewriter.has_explain_analyze("explain   analyze  select 1")
    cls = classifier.classify("EXPLAIN ANALYZE SELECT 1 FROM t")
    explain_sql, reason = explain_rewriter.build_explain_sql(cls["stripped_sql"])
    assert not explain_sql
    assert "EXPLAIN ANALYZE" in reason


def test_rewriter_only_adds_prefix():
    """只加前缀，不改写语义、不动内容"""
    sql = "select id from t where user_id = 1"
    explain_sql, reason = explain_rewriter.build_explain_sql(sql)
    assert not reason
    assert explain_sql == "EXPLAIN " + sql


def test_rewriter_keeps_with_select():
    """WITH ... SELECT 是只读 ⇒ 放行"""
    explain_sql, reason = explain_rewriter.build_explain_sql("WITH c AS (SELECT 1) SELECT * FROM c")
    assert not reason
    assert explain_sql.startswith("EXPLAIN WITH c AS (SELECT 1)")


# ---------------------------------------------------------------- 第一层超时 hint

def test_timeout_hint_only_on_mysql80():
    """5.7 不认 MAX_EXECUTION_TIME hint（会报 Unknown optimizer hint）⇒ 不加"""
    sql = "select * from t"
    assert explain_rewriter.insert_timeout_hint(sql, 30000, server_version=(5, 7, 44)) == sql
    assert explain_rewriter.insert_timeout_hint(sql, 30000, server_version=None) == sql
    out = explain_rewriter.insert_timeout_hint(sql, 30000, server_version=(8, 0, 22))
    assert "MAX_EXECUTION_TIME(30000)" in out
    assert out.lower().startswith("select /*+")


def test_timeout_hint_not_inserted_into_cte():
    """CTE 的 hint 位置不唯一 ⇒ 不插，走第二层超时"""
    sql = "WITH c AS (SELECT 1) SELECT * FROM c"
    assert explain_rewriter.insert_timeout_hint(sql, 30000, server_version=(8, 0, 22)) == sql


# ---------------------------------------------------------------- soar 输入格式

def test_render_box_table_shape():
    """竖线表格（soar explain-digest 认这个格式）"""
    text = online.render_box_table(
        ["id", "type"], [[1, "ALL"], [2, "ref"]]
    )
    lines = text.splitlines()
    assert lines[0].startswith("+") and lines[0].endswith("+")
    assert lines[1].startswith("| id ")
    assert "| 1  | ALL" in text
    assert text.count("|") >= 8


def test_normalize_plan_for_digest_fills_empty_id():
    """UNION RESULT 伪行的 id 是空的 ⇒ soar 整张表都解析不出来 ⇒ 补行号"""
    columns = ["id", "select_type", "table", "Extra"]
    rows = [[1, "PRIMARY", "t_order", "Using index"],
            [2, "UNION", "t_order_archive", "Using index"],
            [None, "UNION RESULT", "<union1,2>", "Using temporary"]]
    out = online.normalize_plan_for_digest(columns, rows)
    assert [r[0] for r in out] == [1, 2, 3]
    # 原始数据不能被就地改掉
    assert rows[2][0] is None
    # 没有 id 列时原样返回
    same = online.normalize_plan_for_digest(["a", "b"], [[1, 2]])
    assert same == [[1, 2]]


def test_normalize_sql_detects_no_change():
    assert online.normalize_sql("SELECT  a  FROM t;") == online.normalize_sql("select a from t")
    assert online.normalize_sql("select a from t") != online.normalize_sql("select a from t where x=1")


def test_normalize_sql_ignores_format_only_diff():
    """★ 纯格式差异（逗号空格 / 反引号 / 大小写）**不是**改写"""
    # 逗号后的空格
    assert online.normalize_sql(
        "SELECT id,user_id FROM t"
    ) == online.normalize_sql("select id, user_id from t")
    # 标识符反引号
    assert online.normalize_sql(
        "UPDATE t_order SET status = 2 WHERE id = 1001"
    ) == online.normalize_sql("update t_order set `status` = 2 where id = 1001")
    # 结尾分号
    assert online.normalize_sql("select a from t;") == online.normalize_sql("select a from t")


def test_normalize_sql_keeps_real_rewrite():
    """真改写必须仍然看得出来"""
    assert online.normalize_sql(
        "select id from t where user_id = 1 or user_id = 2"
    ) != online.normalize_sql("select id from t where user_id in (1, 2)")


def test_normalize_sql_keeps_literal_spaces():
    """字面量内部的空格**不能**被抹掉（抹掉会把真改写漏判成没改写）"""
    assert online.normalize_sql(
        "select a from t where name = 'a b'"
    ) != online.normalize_sql("select a from t where name = 'a  b'")


def test_soar_commands_never_carry_dsn():
    """soar 命令行绝不能出现 dsn 类参数"""
    cmd = online.build_rewrite_cmd("/opt/soar", "or2in", "select 1")
    for bad in online.FORBIDDEN_ARGS:
        assert bad not in cmd
    cmd = online.build_digest_cmd("/opt/soar")
    for bad in online.FORBIDDEN_ARGS:
        assert bad not in cmd


def test_rewrite_rules_run_one_by_one(monkeypatch):
    """逐条规则单独跑；没改写的规则不产出建议"""
    calls = []

    def fake_run(cmd, stdin_text=None, timeout=None):
        calls.append(cmd)
        rule = [c for c in cmd if c.startswith("-rewrite-rules=")][0].split("=", 1)[1]
        original = "select id from t where user_id = 1 or user_id = 2"
        if rule == "or2in":
            return 0, "select id from t where user_id in (1, 2)", "", []
        if rule == "having":
            return 0, original, "", []  # 原样返回 ⇒ 这条规则没有改写
        return 0, "<nil>", "", []

    monkeypatch.setattr(online, "_run", fake_run)
    suggestions, _, noise = online.run_rewrite_rules(
        "select id from t where user_id = 1 or user_id = 2",
        rules=("or2in", "having", "unionall"),
        soar_path="/opt/soar",
    )
    assert len(calls) == 3  # 每条规则一个进程
    assert len(suggestions) == 1
    assert noise == []
    sug = suggestions[0]
    assert sug["rule_code"] == "REWRITE.or2in"
    assert sug["source"] == "soar_online"
    assert sug["evidence_level"] == "inferred"
    assert sug["rewrite_sql"] == "select id from t where user_id in (1, 2)"


# ---------------------------------------------------------------- soar 环境噪声

#: soar 打不开自己的日志文件时写的那两行（stdout / stderr 各一行）
NOISE_STDOUT = "open /opt/archery/bin/soar.log: permission denied"
NOISE_STDERR = "logs.BeeLogger.SetLogger: open /opt/archery/bin/soar.log: permission denied"


def test_strip_soar_noise_removes_both_streams():
    """噪声行要剔干净（stdout 形态 + stderr 形态）"""
    clean, noise = online.strip_soar_noise(
        "%s\n##  Explain信息\n\n| id |\n|---|\n| 1 |\n" % NOISE_STDOUT
    )
    assert clean.startswith("##  Explain信息")
    assert NOISE_STDOUT not in clean
    assert noise == [NOISE_STDOUT]
    clean2, noise2 = online.strip_soar_noise(NOISE_STDERR)
    assert clean2 == ""
    assert noise2 == [NOISE_STDERR]


def test_strip_soar_noise_does_not_hurt_sql_text():
    """SQL 正文里的 open / write / update 这些词**不能**被误当成噪声"""
    sql = "select open_id, write_count from t where name = 'open x: permission denied'"
    clean, noise = online.strip_soar_noise(sql)
    assert clean == sql
    assert noise == []


class _FakeProc:
    """假的 subprocess.CompletedProcess（只给本模块用到的三个属性）"""

    def __init__(self, rc, out, err):
        self.returncode = rc
        self.stdout = out
        self.stderr = err


def test_rewrite_rules_no_false_suggestion_when_noisy(monkeypatch):
    """★ 噪声会让「soar 有没有真的改写」的判断失真 ⇒ 原样返回的规则会变成假建议"""

    def fake_run(cmd, **kw):
        rule = [c for c in cmd if c.startswith("-rewrite-rules=")][0].split("=", 1)[1]
        original = "select id from t where user_id = 1"
        if rule == "or2in":
            return _FakeProc(0, "%s\nselect id from t where user_id in (1, 2)" % NOISE_STDOUT, "")
        # 这条规则其实没改写，只是把原 SQL 小写回显
        return _FakeProc(0, "%s\n%s" % (NOISE_STDOUT, original.lower()), "")

    monkeypatch.setattr(online.subprocess, "run", fake_run)
    suggestions, _, noise = online.run_rewrite_rules(
        "select id from t where user_id = 1",
        rules=("or2in", "having"),
        soar_path="/opt/soar",
    )
    codes = [s["rule_code"] for s in suggestions]
    # having 并没有真改写 ⇒ 不能产出建议（改前会因噪声行产出假建议）
    assert codes == ["REWRITE.or2in"]
    assert "REWRITE.having" not in codes
    # 真改写的那条，rewrite_sql 里不能带噪声
    assert NOISE_STDOUT not in suggestions[0]["rewrite_sql"]
    assert noise == [NOISE_STDOUT]


def test_dml2select_output_is_clean(monkeypatch):
    """★ dml2select 的输出带噪声 ⇒ 坏 SELECT 会被送进 EXPLAIN"""

    def fake_run(cmd, **kw):
        return _FakeProc(
            0, "%s\nselect * from t_order where id = 1001" % NOISE_STDOUT, ""
        )

    monkeypatch.setattr(online.subprocess, "run", fake_run)
    select_sql, msg, noise = online.dml2select(
        "UPDATE t_order SET status = 3 WHERE id = 1001", soar_path="/opt/soar"
    )
    assert not msg
    assert select_sql == "select * from t_order where id = 1001"
    assert NOISE_STDOUT not in select_sql
    assert noise == [NOISE_STDOUT]


def test_explain_digest_output_is_clean(monkeypatch):
    """解读文本里不能带噪声行"""

    def fake_run(cmd, **kw):
        return _FakeProc(
            0, "%s\n##  Explain信息\n\n* ALL: 全表扫描\n" % NOISE_STDOUT, ""
        )

    monkeypatch.setattr(online.subprocess, "run", fake_run)
    digest, msg, noise = online.explain_digest("+---+\n", soar_path="/opt/soar")
    assert not msg
    assert digest.startswith("##  Explain信息")
    assert NOISE_STDOUT not in digest
    assert noise == [NOISE_STDOUT]


def test_engine_records_soar_noise_as_note(monkeypatch):
    """噪声要被写进附录异常记录（DBA 看得见环境问题），但不能进报告正文"""

    def fake_run_online(instance, db_name, sql, cls, **kw):
        return {
            "status": "ok",
            "scope": "full",
            "explain": {
                "columns": ["id"],
                "rows": [[1]],
                "explain_sql": "EXPLAIN select id from t",
                "source_sql": sql,
                "dml_to_select": False,
                "digest": "### Explain信息解读\n\n* ALL: 全表扫描\n",
                "digest_message": "",
                "degrade_reason": "",
                "soar_noise": [NOISE_STDOUT],
            },
            "suggestions": [],
            "message": "",
            "elapsed_ms": 5,
        }

    monkeypatch.setattr(engine.online, "run_online", fake_run_online)
    res = engine.analyze(_data(), engine_level="online", generated_at="2026-12-23 10:00:00",
                          instance=object())
    assert any("环境噪声" in n for n in res["notes"])
    md = res["report_md"]
    assert "环境噪声" in md
    # 噪声原文只允许出现在附录的异常记录里，**不能**进第五段正文
    section5 = md.split("## 五、执行计划")[-1].split("## 六、附录")[0]
    assert NOISE_STDOUT not in section5
    assert md.count(NOISE_STDOUT) == 1


# ---------------------------------------------------------------- reporter 第五段

def _ctx(**kw):
    ctx = {
        "instance_name": "dev_ins",
        "db_name": "appdb",
        "sql_fingerprint": "abc123",
        "start_time": "2026-12-22 00:00:00",
        "end_time": "2026-12-22 23:59:59",
        "engine_level": "online",
        "engine_used": "online",
        "analysis_scope": "full",
        "duration_ms": 12,
        "generated_at": "2026-12-22 10:00:00",
        "metrics": {},
        "suggestions": [],
        "sources": [],
        "notes": [],
        "demoted_rules": [],
        "soar_raw": {},
        "explain": None,
        "online_status": "not_run",
        "online_message": "",
    }
    ctx.update(kw)
    return ctx


def test_reporter_section5_without_explain():
    md = reporter.render(_ctx())
    assert "## 五、执行计划" in md
    assert "**本次未产出执行计划。**" in md


def test_reporter_section5_with_explain():
    explain = {
        "columns": ["id", "type", "rows"],
        "rows": [[1, "ALL", 1131]],
        "explain_sql": "EXPLAIN select * from film",
        "source_sql": "select * from film",
        "dml_to_select": False,
        "digest": "## Explain信息\n\n| id |\n|---|\n| 1 |\n\n### Explain信息解读\n\n* ALL: 全表扫描\n",
        "digest_message": "",
        "degrade_reason": "",
    }
    md = reporter.render(_ctx(explain=explain))
    assert "## 五、执行计划" in md
    assert "| id | type | rows |" in md
    assert "| 1 | ALL | 1131 |" in md
    # soar 的二级标题要下沉一级，不能破坏报告自己的六段式结构
    assert "### Explain信息" in md
    assert "## Explain信息" not in md.replace("### Explain信息", "")
    # 原始执行计划块要去掉（我们自己已经原样渲染了表格）
    assert "原始执行计划" not in md


def test_reporter_section5_dml_note():
    explain = {
        "columns": ["id"],
        "rows": [[1]],
        "dml_to_select": True,
        "digest": "",
        "digest_message": "",
    }
    md = reporter.render(_ctx(explain=explain, analysis_scope="dml_to_select"))
    assert "写语句" in md
    assert "原语句未被执行" in md


def test_reporter_shows_degrade_reason():
    md = reporter.render(_ctx(explain=None, online_status="degraded",
                              online_message="在线分析失败，已降级为静态分析：连接超时"))
    assert "连接超时" in md


def test_reporter_inferred_section_renders_rewrite_sql():
    """改写建议（soar rewrite）落在「待确认项」里，要能显示改写后的 SQL"""
    ctx = _ctx(
        suggestions=[
            {
                "rule_code": "REWRITE.or2in",
                "source": "soar_online",
                "evidence_level": "inferred",
                "severity": "P2",
                "title": "soar 改写建议（or2in 规则）",
                "detail": "改写后的 SQL 只是建议，未被执行。",
                "case": "",
                "evidence": {"rewrite_rule": "or2in"},
                "rewrite_sql": "select id from t where user_id in (1, 2)",
                "rewrite_source": "soar_rewrite",
            }
        ]
    )
    md = reporter.render(ctx)
    assert "**改写建议**：" in md
    assert "select id from t where user_id in (1, 2)" in md
    # inferred 一律不得进 P0
    assert "[P0]" not in md


# ---------------------------------------------------------------- engine 编排

def _data(sql="select id from t where user_id = 1"):
    return {
        "sample": sql,
        "fingerprint": "abc123",
        "db_name": "appdb",
        "instance_name": "dev_ins",
        "metrics": {"ts_cnt": 3, "Query_time_sum": 7.5},
        "start_time": "2026-12-22 00:00:00",
        "end_time": "2026-12-22 23:59:59",
    }


def test_engine_online_runs_l3(monkeypatch):
    """online 档 + 有实例 ⇒ 真的跑 L3，engine_used=online，报告里出现执行计划"""
    def fake_run_online(instance, db_name, sql, cls, **kw):
        return {
            "status": "ok",
            "scope": "full",
            "explain": {
                "columns": ["id", "type"],
                "rows": [[1, "ALL"]],
                "explain_sql": "EXPLAIN select id from t where user_id = 1",
                "source_sql": sql,
                "dml_to_select": False,
                "digest": "### Explain信息解读\n\n* ALL: 全表扫描\n",
                "digest_message": "",
                "degrade_reason": "",
            },
            "suggestions": [],
            "message": "",
            "elapsed_ms": 5,
        }

    monkeypatch.setattr(engine.online, "run_online", fake_run_online)
    res = engine.analyze(_data(), engine_level="online", generated_at="2026-12-22 10:00:00",
                          instance=object())
    assert res["engine_used"] == "online"
    assert res["online_status"] == "ok"
    assert "执行计划" in res["report_md"]
    l3 = [s for s in res["sources"] if "L3" in s["name"]]
    assert l3 and l3[0]["covered"] is True


def test_engine_online_degrades(monkeypatch):
    """L3 失败 ⇒ 降级，engine_used 回到 static 且写明原因"""

    def fake_run_online(instance, db_name, sql, cls, **kw):
        return {
            "status": "degraded",
            "scope": "static_only",
            "explain": None,
            "suggestions": [],
            "message": "在线分析失败，已降级为静态分析：连接超时",
            "elapsed_ms": 5,
        }

    monkeypatch.setattr(engine.online, "run_online", fake_run_online)
    res = engine.analyze(_data(), engine_level="online", generated_at="2026-12-22 10:00:00",
                          instance=object())
    assert res["engine_used"] == "static"
    assert any("降级" in n for n in res["notes"])
    l3 = [s for s in res["sources"] if "L3" in s["name"]]
    assert l3 and l3[0]["covered"] is False
    assert "连接超时" in l3[0]["note"]


def test_engine_static_never_touches_online(monkeypatch):
    """static 档 ⇒ 一次都不该调 L3"""

    def boom(*args, **kwargs):
        raise AssertionError("static 档不该调用在线层")

    monkeypatch.setattr(engine.online, "run_online", boom)
    res = engine.analyze(_data(), engine_level="static", generated_at="2026-12-22 10:00:00",
                          instance=object())
    assert res["engine_used"] == "static"
    assert any("未连接任何实例" in n for n in res["notes"])


def test_engine_dml_to_select_scope(monkeypatch):
    """写语句转只读后 ⇒ analysis_scope=dml_to_select，且报告写明原语句未被执行"""

    def fake_run_online(instance, db_name, sql, cls, **kw):
        return {
            "status": "ok",
            "scope": "dml_to_select",
            "explain": {
                "columns": ["id"],
                "rows": [[1]],
                "dml_to_select": True,
                "digest": "",
                "digest_message": "",
            },
            "suggestions": [],
            "message": "",
            "elapsed_ms": 5,
        }

    monkeypatch.setattr(engine.online, "run_online", fake_run_online)
    res = engine.analyze(
        _data(sql="UPDATE t_order SET amount = 1 WHERE id = 1"),
        engine_level="online",
        generated_at="2026-12-22 10:00:00",
        instance=object(),
    )
    assert res["analysis_scope"] == "dml_to_select"
    assert res["engine_used"] == "online"
    assert any("原语句**从未被执行**" in n for n in res["notes"])
