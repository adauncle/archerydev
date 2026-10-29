"""RaccoonX 巡检 Phase 1 · 索引建议模块单测 (路 2 核心)。

## 关联 changelog: docs/changelogs/2026-10-29_raccoonx-phase1-implementation.md §6
## 关联设计: docs/designs/2026-10-28_raccoonx-integration-design-v2.md
##           §「Phase 1 路线修订（路 2）」§C

覆盖:
1. ★ 三类假阳性过滤 (计数查询 / 写操作 / 元数据查询) —— **路 2 最大风险点**
2. ★ 列解析: 用 134 dev **真实 performance_schema digest 文本**做样本
   (MySQL digest 高度括号化 + 列名带表限定, 这两点是实测踩出来的)
3. 同名列去重 (否则会生成 INDEX (c, c) 这种非法 DDL)
4. DDL 生成 + 索引名 64 字符截断
5. 缺索引判定 (已有索引覆盖 → 不提建议)
6. A/B 敏感性: 把假阳性过滤改坏, 本文件必须变红
"""
import pytest

from sql.extensions.sql_inspect.services import index_advisor as ia


# ===========================================================================
# 1) 三类假阳性过滤
# ===========================================================================

@pytest.mark.parametrize("sql,expect_reason_part", [
    # --- 计数查询 (聚合在最外层) ---
    ("SELECT COUNT ( * ) FROM `big_scan` WHERE `create_time` >= ?", "聚合查询"),
    ("SELECT COUNT(*) FROM `big_scan` WHERE `create_time` >= ?", "聚合查询"),
    ("SELECT SUM ( `amt` ) , COUNT ( * ) FROM `t`", "聚合查询"),
    ("SELECT AVG ( `x` ) FROM `t`", "聚合查询"),
    ("SELECT MIN ( `x` ) FROM `t`", "聚合查询"),
    ("SELECT MAX ( `x` ) FROM `t`", "聚合查询"),
    # --- 写操作 ---
    ("INSERT INTO `big_scan` ( `id` ) VALUES ( ? )", "写操作"),
    ("UPDATE `big_scan` SET `x` = ?", "写操作"),
    ("DELETE FROM `big_scan` WHERE `id` = ?", "写操作"),
    ("REPLACE INTO `t` ( `a` ) VALUES ( ? )", "写操作"),
    # --- 元数据查询 ---
    ("SHOW TABLES", "元数据查询"),
    ("SHOW CREATE TABLE `t`", "元数据查询"),
    ("SELECT * FROM `information_schema`.`TABLES` WHERE `a` = ?", "元数据查询"),
    ("SELECT * FROM `performance_schema`.`x` WHERE `a` = ?", "元数据查询"),
    ("SELECT * FROM `mysql`.`user` WHERE `a` = ?", "元数据查询"),
])
def test_false_positives_are_excluded(sql, expect_reason_part):
    excluded, reason = ia.is_false_positive(sql)
    assert excluded is True, "应该被排除: %s" % sql
    assert expect_reason_part in reason, \
        "排除原因应含 %r, 实际 %r" % (expect_reason_part, reason)


@pytest.mark.parametrize("sql", [
    "SELECT `id` FROM `big_scan` WHERE `create_time` >= ?",
    "SELECT `id` , `biz_type` , `payload` FROM `big_scan` WHERE `create_time` >= ?",
    "SELECT * FROM `t` WHERE `a` = ?",
])
def test_normal_selects_are_not_excluded(sql):
    excluded, reason = ia.is_false_positive(sql)
    assert excluded is False, "不该被排除: %s (%s)" % (sql, reason)
    assert reason == ""


def test_column_named_max_is_not_mistaken_for_aggregate():
    """列名叫 max_amount / min_id 时不能误判成聚合函数。"""
    for sql in ("SELECT `max_amount` FROM `t` WHERE `a` = ?",
                "SELECT `min_id` FROM `t` WHERE `a` = ?"):
        excluded, _ = ia.is_false_positive(sql)
        assert excluded is False, "误判成聚合查询: %s" % sql


# ===========================================================================
# 2) 列解析 (真实 digest 文本)
# ===========================================================================

@pytest.mark.parametrize("sql,default_schema,expect_cols", [
    # 简单等值 / 范围
    ("SELECT `id` FROM `t` WHERE `a` = ?", "d", ["a"]),
    ("SELECT `id` FROM `t` WHERE `a` >= ?", "d", ["a"]),
    ("SELECT `id` FROM `t` WHERE `a` > ?", "d", ["a"]),
    ("SELECT `id` FROM `t` WHERE `a` < ?", "d", ["a"]),
    ("SELECT `id` FROM `t` WHERE `a` <= ?", "d", ["a"]),
    ("SELECT `id` FROM `t` WHERE `a` IN ( ? , ? )", "d", ["a"]),
    # 多条件: 等值列在前, 范围列在后
    ("SELECT `id` FROM `t` WHERE `a` = ? AND `b` = ?", "d", ["a", "b"]),
    ("SELECT `id` FROM `t` WHERE `a` > ? AND `b` = ?", "d", ["b", "a"]),
    # ⚠️ MySQL digest 真实形态: 每个比较表达式都包一层括号
    ("SELECT `id` FROM `t` WHERE ( `a` = ? )", "d", ["a"]),
    ("SELECT `id` FROM `t` WHERE ( ( `a` = ? ) )", "d", ["a"]),
    ("SELECT `id` FROM `t` WHERE ( ( `a` > ? ) ) AND ( ( `b` = ? ) )", "d", ["b", "a"]),
    # ⚠️ digest 真实形态: 整个 AND 表达式被包一层括号
    ("SELECT `id` FROM `t` WHERE ( `a` = ? AND `b` = ? )", "d", ["a", "b"]),
    # ⚠️ digest 真实形态: 列名带表限定 (点号两侧有空格)
    ("SELECT `query_log` . `id` FROM `query_log` WHERE ( `query_log` . `favorite` = ? )",
     "archery_prod", ["favorite"]),
    ("SELECT `query_log` . `id` FROM `query_log` WHERE ( `query_log` . `favorite` = ? "
     "AND `query_log` . `username` = ? )", "archery_prod", ["favorite", "username"]),
    # 134 dev 真实样本: 8/19 痛点那条
    ("SELECT `id` , `biz_type` , `payload` FROM `big_scan` WHERE `create_time` >= ?",
     "raccoonx_probe", ["create_time"]),
])
def test_parse_where_columns_supported(sql, default_schema, expect_cols):
    assert ia.parse_where_columns(sql, default_schema) == expect_cols


@pytest.mark.parametrize("sql,default_schema,expect_reason_part", [
    # 无 WHERE
    ("SELECT `id` FROM `t`", "d", "无 WHERE"),
    # OR 混合
    ("SELECT `id` FROM `t` WHERE `a` = ? AND ( `b` = ? OR `c` = ? )", "d", "OR"),
    ("SELECT `id` FROM `t` WHERE ( ( `a` < ? ) OR ( ( `a` = ? ) ) )", "d", "OR"),
    # JOIN
    ("SELECT `id` FROM `t` JOIN `t2` ON `t`.`id` = `t2`.`id` WHERE `t`.`a` = ?",
     "d", "JOIN"),
    # 子查询
    ("SELECT `id` FROM `t` WHERE `a` = ? AND `b` = ( SELECT `c` FROM `t2` )", "d", "子查询"),
    ("SELECT `id` FROM `t` WHERE EXISTS ( SELECT 1 FROM `t2` )", "d", "EXISTS"),
    # 函数包裹的列
    ("SELECT `id` FROM `t` WHERE DATE ( `create_time` ) = ?", "d", "无法解析"),
    ("SELECT `id` FROM `t` WHERE LOWER ( `name` ) = ?", "d", "无法解析"),
    # 非等值/非范围操作符
    ("SELECT `id` FROM `t` WHERE `a` != ?", "d", "不适用索引"),
    ("SELECT `id` FROM `t` WHERE `a` <> ?", "d", "不适用索引"),
    ("SELECT `id` FROM `t` WHERE `a` LIKE ?", "d", "无法解析"),
    ("SELECT `id` FROM `t` WHERE `a` IS NOT NULL", "d", "无法解析"),
    # col = col 是连接条件, 不是过滤条件
    ("SELECT `id` FROM `t` WHERE `a` = `b`", "d", "连接条件"),
    # 限定列的表与 FROM 表不一致
    ("SELECT `id` FROM `t` WHERE `other`.`a` = ?", "d", "不一致"),
    # 非 SELECT
    ("SHOW TABLES", "d", "非 SELECT"),
])
def test_parse_where_columns_unsupported_returns_empty(sql, default_schema,
                                                       expect_reason_part):
    info = ia.analyze_sql(sql, default_schema)
    assert info["ok"] is False, "应该解析失败: %s" % sql
    assert ia.parse_where_columns(sql, default_schema) == []
    assert expect_reason_part in info["reason"], \
        "原因应含 %r, 实际 %r" % (expect_reason_part, info["reason"])


def test_parse_dedupe_same_column():
    """⚠️ 134 dev 实测样本: 同一列被两个条件命中 → 必须去重, 否则生成非法 DDL"""
    sql = ("SELECT `date_format` ( `create_time` , ? ) , COUNT ( * ) FROM `query_log` "
           "WHERE `create_time` >= ? AND `create_time` <= ? "
           "GROUP BY `date_format` ( `create_time` , ? )")
    cols = ia.parse_where_columns(sql, "archery_prod")
    assert cols == ["create_time"], "同名列必须去重, 实际 %s" % cols
    assert len(cols) == len(set(cols)), "索引列不允许重复: %s" % cols


def test_parse_respects_max_index_columns():
    sql = "SELECT `id` FROM `t` WHERE `a` = ? AND `b` = ? AND `c` = ? AND `d` = ?"
    cols = ia.parse_where_columns(sql, "d")
    assert len(cols) == ia.MAX_INDEX_COLUMNS, \
        "复合索引列数必须封顶 %d, 实际 %s" % (ia.MAX_INDEX_COLUMNS, cols)


def test_analyze_sql_returns_schema_and_table():
    info = ia.analyze_sql("SELECT `id` FROM `big_scan` WHERE `create_time` >= ?",
                           "raccoonx_probe")
    assert info["ok"] is True
    assert info["schema"] == "raccoonx_probe"
    assert info["table"] == "big_scan"


def test_analyze_sql_qualified_table_wins_over_default_schema():
    info = ia.analyze_sql(
        "SELECT `id` FROM `archery_dev` . `bug47_instant` WHERE `id` > ?", "other_db",
    )
    assert info["schema"] == "archery_dev"
    assert info["table"] == "bug47_instant"


# ===========================================================================
# 3) DDL 生成
# ===========================================================================

def test_build_create_index_ddl_single_column():
    ddl = ia.build_create_index_ddl("raccoonx_probe", "big_scan", ["create_time"])
    assert ddl == ("CREATE INDEX `idx_big_scan_create_time` "
                   "ON `raccoonx_probe`.`big_scan` (`create_time`);")


def test_build_create_index_ddl_composite():
    ddl = ia.build_create_index_ddl("d", "t", ["a", "b"])
    assert ddl == "CREATE INDEX `idx_t_a_b` ON `d`.`t` (`a`, `b`);"


def test_build_create_index_ddl_without_schema():
    ddl = ia.build_create_index_ddl("", "t", ["a"])
    assert ddl == "CREATE INDEX `idx_t_a` ON `t` (`a`);"


def test_build_create_index_ddl_empty_columns_returns_empty():
    assert ia.build_create_index_ddl("d", "t", []) == ""
    assert ia.build_create_index_ddl("d", "", ["a"]) == ""


def test_index_name_truncated_to_64_chars():
    name = ia.build_index_name("a_very_long_table_name_for_truncation_test",
                               ["c1", "c2", "c3", "c4"])
    assert len(name) <= 64, "MySQL 索引名上限 64: %s (%d)" % (name, len(name))
    assert name.startswith("idx_")


# ===========================================================================
# 4) 缺索引判定 (mock conn)
# ===========================================================================

class _FakeCursor:
    """按 SQL 关键字返回预置行。"""

    def __init__(self, rows_by_kind):
        self.rows_by_kind = rows_by_kind
        self.last_sql = ""
        self._rows = []

    def execute(self, sql, params=None):
        self.last_sql = sql
        low = sql.lower()
        if "information_schema.statistics" in low:
            self._rows = self.rows_by_kind.get("indexes", [])
        elif "information_schema.columns" in low:
            self._rows = self.rows_by_kind.get("columns", [])
        else:
            self._rows = self.rows_by_kind.get("default", [])

    def fetchall(self):
        return list(self._rows)

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _FakeConn:
    def __init__(self, rows_by_kind):
        self.rows_by_kind = rows_by_kind
        self.cursor_obj = _FakeCursor(rows_by_kind)

    def cursor(self):
        return self.cursor_obj


def test_missing_index_columns_returns_candidates_when_no_index():
    conn = _FakeConn({
        "columns": [{"COLUMN_NAME": "create_time"}, {"COLUMN_NAME": "id"}],
        "indexes": [{"INDEX_NAME": "PRIMARY", "SEQ_IN_INDEX": 1,
                     "COLUMN_NAME": "id", "NON_UNIQUE": 0, "INDEX_TYPE": "BTREE"}],
    })
    got = ia.missing_index_columns(conn, "d", "t", ["create_time"])
    assert got == ["create_time"], "没有索引覆盖时应给建议, 实际 %s" % got


def test_missing_index_columns_returns_empty_when_covered():
    """已有索引以该列开头 → 不提建议 (已有索引还建议建索引 = 业务不信的典型来源)"""
    conn = _FakeConn({
        "columns": [{"COLUMN_NAME": "create_time"}],
        "indexes": [{"INDEX_NAME": "idx_ct", "SEQ_IN_INDEX": 1,
                     "COLUMN_NAME": "create_time", "NON_UNIQUE": 1,
                     "INDEX_TYPE": "BTREE"}],
    })
    got = ia.missing_index_columns(conn, "d", "t", ["create_time"])
    assert got == [], "已有索引覆盖时不应给建议, 实际 %s" % got


def test_missing_index_columns_returns_empty_when_column_absent():
    conn = _FakeConn({
        "columns": [{"COLUMN_NAME": "id"}],
        "indexes": [],
    })
    got = ia.missing_index_columns(conn, "d", "t", ["no_such_col"])
    assert got == [], "表上没这个字段时不能给建议"


def test_missing_index_columns_returns_empty_when_table_unknown():
    conn = _FakeConn({"columns": [], "indexes": []})
    assert ia.missing_index_columns(conn, "d", "t", ["a"]) == []


# ===========================================================================
# 5) 主入口: generate_index_advice
# ===========================================================================

def test_generate_index_advice_end_to_end_with_mock_conn(monkeypatch):
    """伪 conn: 1 条该出建议的 + 1 条该被过滤的。"""
    digest_rows = [
        {"SCHEMA_NAME": "raccoonx_probe",
         "DIGEST_TEXT": "SELECT `id` , `biz_type` FROM `big_scan` WHERE `create_time` >= ?",
         "exec_count": 3, "rows_examined": 1500000, "rows_sent": 1241190},
        {"SCHEMA_NAME": "raccoonx_probe",
         "DIGEST_TEXT": "SELECT COUNT ( * ) FROM `big_scan` WHERE `create_time` >= ?",
         "exec_count": 5, "rows_examined": 2500000, "rows_sent": 5},
    ]

    class _AdvCursor(_FakeCursor):
        def execute(self, sql, params=None):
            self.last_sql = sql
            low = sql.lower()
            if "events_statements_summary_by_digest" in low:
                self._rows = digest_rows
            elif "information_schema.statistics" in low:
                self._rows = [{"INDEX_NAME": "PRIMARY", "SEQ_IN_INDEX": 1,
                               "COLUMN_NAME": "id", "NON_UNIQUE": 0,
                               "INDEX_TYPE": "BTREE"}]
            elif "information_schema.columns" in low:
                self._rows = [{"COLUMN_NAME": "id"}, {"COLUMN_NAME": "create_time"}]
            else:
                self._rows = []

    class _AdvConn:
        def cursor(self):
            return _AdvCursor({})

    advices, skips = ia.generate_index_advice(_AdvConn(), limit=50)

    assert len(advices) == 1, "应该只出 1 条建议, 实际 %d: %s" % (
        len(advices), [a["affected_object"] for a in advices])
    a = advices[0]
    assert a["affected_object"] == "raccoonx_probe.big_scan.create_time"
    assert a["suggested_sql"] == (
        "CREATE INDEX `idx_big_scan_create_time` "
        "ON `raccoonx_probe`.`big_scan` (`create_time`);")
    assert a["rows_examined"] == 1500000
    assert a["level"] == "high"
    # 被过滤的那条必须有原因落库
    assert len(skips) == 1
    assert "聚合查询" in skips[0]["reason"]


def test_generate_index_advice_dedup_same_table_columns(monkeypatch):
    """同表同列被多条 SQL 命中 → 只出一条建议 (但不是靠唯一约束, 是靠代码去重)。"""
    digest_rows = [
        {"SCHEMA_NAME": "d",
         "DIGEST_TEXT": "SELECT `id` FROM `t` WHERE `a` = ?",
         "exec_count": 1, "rows_examined": 100000, "rows_sent": 0},
        {"SCHEMA_NAME": "d",
         "DIGEST_TEXT": "SELECT `x` FROM `t` WHERE `a` = ?",
         "exec_count": 2, "rows_examined": 200000, "rows_sent": 0},
    ]

    class _C(_FakeCursor):
        def execute(self, sql, params=None):
            self.last_sql = sql
            low = sql.lower()
            if "events_statements_summary_by_digest" in low:
                self._rows = digest_rows
            elif "information_schema.statistics" in low:
                self._rows = []
            elif "information_schema.columns" in low:
                self._rows = [{"COLUMN_NAME": "a"}]
            else:
                self._rows = []

    class _Conn:
        def cursor(self):
            return _C({})

    advices, _ = ia.generate_index_advice(_Conn(), limit=50)
    assert len(advices) == 1, "同表同列只应出一条建议, 实际 %d" % len(advices)


# ===========================================================================
# 6) A/B 敏感性: 把假阳性过滤改坏 → 本文件必须变红
# ===========================================================================

def test_ab_sensitivity_breaking_each_filter_changes_result(monkeypatch):
    """A/B: 三个假阳性过滤, **每一个**被改坏时行为都要变。

    这才是 A/B 对照的正确形态 —— 不是断言"改坏后仍然排除" (那是自相矛盾),
    而是断言"改坏后结果从排除变成不排除" → 证明本文件的用例对这个回归**敏感**。
    """
    import re

    cases = [
        ("SELECT COUNT ( * ) FROM `t` WHERE `a` = ?", "_RE_AGG"),
        ("INSERT INTO `t` ( `a` ) VALUES ( ? )", "_RE_WRITE"),
        ("SHOW TABLES", "_RE_META"),
    ]
    for sql, attr in cases:
        # 好版本: 必须排除
        assert ia.is_false_positive(sql)[0] is True, \
            "好版本必须排除: %s" % sql
        # 坏版本: 过滤被破坏 → 漏过 → 上面的断言会变红
        monkeypatch.setattr(ia, attr, re.compile(r"NEVER_MATCH_XYZ"))
        assert ia.is_false_positive(sql)[0] is False, \
            "把 %s 改坏后行为必须变化 → 用例对这个回归敏感" % attr
        monkeypatch.undo()
