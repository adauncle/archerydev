# -*- coding: utf-8 -*-
"""慢查分析 —— 索引顾问的单元测试。

## CUSTOM-MODIFIED: 2026-12-23 新增 @ mavis
## 关联变更: docs/changelogs/2026-12-23_slowquery-index-advisor-ddl.md

覆盖：

* 候选列提取（纯函数）：等值 / JOIN / 范围 / 排序 / 分组；表别名；函数列排除
* EXPLAIN 判定：只认 ``type=ALL`` **且** ``possible_keys`` 为空的表
* 已有索引去重 + 列存在性校验（**表名/列名必须来自元数据，防注入**）
* DDL 生成：索引名合法 / 唯一 / 长度合规；非法标识符一律拒绝
"""

from sql.extensions.slowquery_analyzer.services import index_advisor as ia
from sql.extensions.slowquery_analyzer.services import reporter as reporter_svc


# ---------------------------------------------------------------- 候选列提取（纯函数）


def test_extract_tables_and_aliases():
    tables, aliases = ia.extract_tables(
        "SELECT a.id FROM t_noindex_demo a JOIN t_order b ON a.user_id = b.user_id"
    )
    assert "t_noindex_demo" in tables
    assert "t_order" in tables
    assert aliases["a"] == "t_noindex_demo"
    assert aliases["b"] == "t_order"


def test_candidate_columns_equal_first():
    cols = ia.columns_for_table(
        "SELECT * FROM t_noindex_demo WHERE biz_no = 'BIZ-1' AND user_id = 88888 "
        "ORDER BY update_time DESC",
        "t_noindex_demo",
    )
    names = [c for c, _ in cols]
    assert names[0] == "biz_no"          # 等值优先
    assert "user_id" in names
    assert "update_time" in names        # 排序列也在
    # 等值 < 排序列
    assert cols[0][1] < cols[-1][1]


def test_candidate_columns_with_alias():
    cols = ia.columns_for_table(
        "SELECT * FROM t_noindex_demo t WHERE t.biz_no = 'X'", "t_noindex_demo"
    )
    assert ("biz_no", ia.PRIORITY_EQUAL) in cols


def test_function_column_excluded():
    """``YEAR(create_time) = '2026'`` 的列不是 create_time（是表达式）⇒ 不可建索引"""
    cols = ia.columns_for_table(
        "SELECT * FROM t_noindex_demo t WHERE YEAR(t.create_time) = '2026'",
        "t_noindex_demo",
    )
    assert [c for c, _ in cols] == []


def test_having_alias_excluded():
    """HAVING 里的是 SELECT 别名，不是列 ⇒ 不能当候选列"""
    cols = ia.columns_for_table(
        "SELECT biz_no, COUNT(*) AS c FROM t_noindex_demo GROUP BY biz_no HAVING c > 10",
        "t_noindex_demo",
    )
    assert "c" not in [c for c, _ in cols]
    assert "biz_no" in [c for c, _ in cols]


def test_multi_table_unqualified_column_not_attributed():
    """★ 多表 + 无限定符 ⇒ 归属不明 ⇒ 不猜"""
    cols = ia.columns_for_table(
        "SELECT * FROM t_noindex_demo a JOIN t_order b ON a.user_id = b.user_id "
        "WHERE biz_no = 'X'",
        "t_noindex_demo",
    )
    assert "biz_no" not in [c for c, _ in cols]


def test_join_column_captured():
    cols = ia.columns_for_table(
        "SELECT * FROM t_noindex_demo a JOIN t_order b ON a.user_id = b.user_id",
        "t_noindex_demo",
    )
    assert ("user_id", ia.PRIORITY_JOIN) in cols


# ---------------------------------------------------------------- EXPLAIN 判定


def _explain_rows(table, rtype="ALL", possible="", key="", rows=50000):
    cols = ["id", "select_type", "table", "partitions", "type", "possible_keys",
            "key", "key_len", "ref", "rows", "filtered", "Extra"]
    row = [1, "SIMPLE", table, None, rtype, possible, key, None, None, rows, 19.0, "Using where"]
    return cols, [row]


def test_only_full_scan_without_candidate_keys():
    """★ 只有 type=ALL **且** possible_keys 为空的表才进候选"""
    cols, rows = _explain_rows("t_noindex_demo")
    assert ia._explain_full_scan_tables(cols, rows) == [("t_noindex_demo", 50000)]

    # 有候选索引却没用 ⇒ 不是"缺索引"问题
    cols, rows = _explain_rows("t_noindex_demo", possible="idx_x", key="")
    assert ia._explain_full_scan_tables(cols, rows) == []

    # 不是全表扫描
    cols, rows = _explain_rows("t_noindex_demo", rtype="ref", possible="idx_x", key="idx_x")
    assert ia._explain_full_scan_tables(cols, rows) == []

    # 派生表不是真实表
    cols, rows = _explain_rows("<derived2>")
    assert ia._explain_full_scan_tables(cols, rows) == []


# ---------------------------------------------------------------- DDL 生成


def test_build_index_ddl():
    ddl = ia.build_index_ddl("appdb", "t_noindex_demo", ["biz_no"], set())
    assert ddl.startswith("ALTER TABLE `appdb`.`t_noindex_demo` ADD INDEX ")
    assert "`biz_no`" in ddl
    assert "ALGORITHM=INPLACE" in ddl


def test_build_index_ddl_rejects_bad_identifiers():
    """★ 防注入：非法标识符一律拒绝"""
    assert ia.build_index_ddl("appdb", "t`; DROP TABLE x; --", ["biz_no"], set()) is None
    assert ia.build_index_ddl("appdb", "t_demo", ["biz`no"], set()) is None
    assert ia.build_index_ddl("appdb; --", "t_demo", ["biz_no"], set()) is None


def test_build_index_name_unique_and_bounded():
    name = ia.build_index_name("t_noindex_demo", ["biz_no"], {"idx_t_noindex_demo_biz_no"})
    assert name != "idx_t_noindex_demo_biz_no"
    assert len(name) <= ia.MAX_INDEX_NAME
    long_name = ia.build_index_name("t" * 80, ["c" * 40], set())
    assert len(long_name) <= ia.MAX_INDEX_NAME


# ---------------------------------------------------------------- 编排（假 engine）


class _FakeResult:
    def __init__(self, rows=None, error=""):
        self.rows = rows or []
        self.column_list = []
        self.error = error


class _FakeEngine:
    """按 SQL 前缀返回预置结果"""

    def __init__(self, indexes=None, columns=None):
        self.indexes = indexes if indexes is not None else [
            ["t_noindex_demo", "0", "PRIMARY", 1, "id", "BTREE", "", "", "", "", "", ""],
        ]
        self.columns = columns if columns is not None else ["id", "biz_no", "user_id", "amount", "update_time"]
        self.queries = []

    def query(self, db_name=None, sql=None, close_conn=True, max_execution_time=None):
        self.queries.append(sql)
        s = sql.strip().upper()
        if s.startswith("SHOW INDEX"):
            return _FakeResult(self.indexes)
        if s.startswith("SHOW COLUMNS"):
            return _FakeResult([[c] for c in self.columns])
        return _FakeResult([], "unsupported")


def test_advise_produces_ddl():
    eng = _FakeEngine()
    cols, rows = _explain_rows("t_noindex_demo")
    out = ia.advise(
        engine=eng, db_name="appdb",
        sql="SELECT * FROM t_noindex_demo WHERE biz_no = 'BIZ-1'",
        explain_columns=cols, explain_rows=rows,
    )
    assert len(out) == 1
    s = out[0]
    assert s["rule_code"] == ia.RULE_CODE
    assert s["source"] == ia.SOURCE
    assert s["evidence_level"] == "inferred"
    assert "ADD INDEX" in s["ddl_sql"]
    assert "`biz_no`" in s["ddl_sql"]
    assert s["evidence"]["explain_type"] == "ALL"
    assert s["evidence"]["existing_indexes"] == ["PRIMARY"]
    # ★ 只读：不能出现任何 DDL 执行
    assert all(not q.strip().upper().startswith(("ALTER", "CREATE", "DROP"))
               for q in eng.queries)


def test_advise_skips_already_indexed_column():
    """候选列已经被索引覆盖 ⇒ 不重复建议"""
    eng = _FakeEngine(
        indexes=[["t_noindex_demo", "1", "idx_biz_no", 1, "biz_no", "BTREE", "", "", "", "", "", ""]],
    )
    cols, rows = _explain_rows("t_noindex_demo")
    out = ia.advise(
        engine=eng, db_name="appdb",
        sql="SELECT * FROM t_noindex_demo WHERE biz_no = 'BIZ-1'",
        explain_columns=cols, explain_rows=rows,
    )
    assert out == []


def test_advise_skips_nonexistent_column():
    """列不在元数据里 ⇒ 不给 DDL"""
    eng = _FakeEngine(columns=["id", "user_id"])
    cols, rows = _explain_rows("t_noindex_demo")
    out = ia.advise(
        engine=eng, db_name="appdb",
        sql="SELECT * FROM t_noindex_demo WHERE biz_no = 'BIZ-1'",
        explain_columns=cols, explain_rows=rows,
    )
    assert out == []


def test_advise_no_explain_no_advice():
    """没有 EXPLAIN ⇒ 没有判据 ⇒ 不给建议"""
    eng = _FakeEngine()
    out = ia.advise(
        engine=eng, db_name="appdb",
        sql="SELECT * FROM t_noindex_demo WHERE biz_no = 'BIZ-1'",
        explain_columns=None, explain_rows=None,
    )
    assert out == []


def test_advise_never_executes_ddl():
    """★ 顾问**只生成** DDL 文本，绝不执行"""
    eng = _FakeEngine()
    cols, rows = _explain_rows("t_noindex_demo")
    ia.advise(
        engine=eng, db_name="appdb",
        sql="SELECT * FROM t_noindex_demo WHERE biz_no = 'BIZ-1'",
        explain_columns=cols, explain_rows=rows,
    )
    for q in eng.queries:
        up = q.strip().upper()
        assert not up.startswith("ALTER")
        assert not up.startswith("CREATE")
        assert not up.startswith("DROP")
        assert up.startswith("SHOW")


# ---------------------------------------------------------------- 报告渲染


def _render_one(suggestion):
    return reporter_svc.render(
        {
            "suggestions": [suggestion],
            "sources": [{"name": "索引顾问（只读元数据）", "covered": True, "note": ""}],
            "db_name": "appdb",
            "sql_text": "SELECT * FROM t_noindex_demo WHERE biz_no = 'BIZ-1'",
            "generated_at": "2026-12-23 16:00:00",
        }
    )


def _one_suggestion():
    eng = _FakeEngine()
    cols, rows = _explain_rows("t_noindex_demo")
    out = ia.advise(
        engine=eng, db_name="appdb",
        sql="SELECT * FROM t_noindex_demo WHERE biz_no = 'BIZ-1'",
        explain_columns=cols, explain_rows=rows,
    )
    assert len(out) == 1
    return out[0]


def test_report_renders_ddl_block():
    """报告里必须有「索引建议（DDL）」代码块 + 未执行警示"""
    md = _render_one(_one_suggestion())
    assert "索引建议（DDL）" in md
    assert "ALTER TABLE `appdb`.`t_noindex_demo` ADD INDEX" in md
    assert "未执行任何 DDL" in md
    assert "```sql" in md


def test_report_has_no_per_item_disclaimer():
    """★ 报告里不再给待确认项挂免责话术（「未经实测验证，请人工确认后再改」这类
    没有行动价值的结论）；证据等级只在「来源」标签里说一次。"""
    md = _render_one(_one_suggestion())
    assert "本条由静态规则匹配得出" not in md
    assert "未经实测验证" not in md
    assert "请人工确认后再改" not in md
    # 证据等级仍要出现（单点权威：只在「来源」标签里）
    assert "（实测支撑 + 推断）" in md
    # 要动手前的注意事项写在正文里（不是另起一段免责脚注）
    assert "请先评估写入频率、磁盘余量与该列的选择性再执行" in md


def test_report_keeps_index_suggestion_first():
    """索引建议是同级别里最可执行的一条 ⇒ 排在待确认项最前"""
    idx = _one_suggestion()
    other = dict(idx)
    other.update({
        "rule_code": "ARG.008", "source": "soar_static", "title": "OR 查询索引列时请尽量使用 IN 谓词",
        "ddl_sql": "", "evidence_level": "inferred",
    })
    md = reporter_svc.render(
        {
            "suggestions": [other, idx],
            "sources": [],
            "db_name": "appdb",
            "generated_at": "2026-12-23 16:00:00",
        }
    )
    assert md.index("缺少索引") < md.index("OR 查询索引列")
