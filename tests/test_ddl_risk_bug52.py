"""DBA-bug 52 回归测试: 空表 CREATE INDEX 被误报"大表 DDL"

## 关联: docs/changelogs/2026-10-28_dba-bug-52-create-index-false-big-table-alert.md

生产实例 (10/28): hly_mid_monitor.t_party_api, 0 行 / 0.1 MB, SQL 为
`CREATE INDEX idx_channel_id ON t_party_api (channel_id);`
提交页弹红色"大表 DDL"告警 + 自动勾选 gh-ost —— 阈值 10w 行 / 100MB, 差三个数量级。

根因: table_risk.classify_alter_operation 只认 ALTER TABLE, CREATE INDEX 落到
"未知类型 -> 保守走 gh-ost" -> 误判大表 (执行层也被带偏: 小表建索引被强制拉进 gh-ost)。

核心覆盖:
1. classify_alter_operation: 独立索引语句 (CREATE [UNIQUE|FULLTEXT|SPATIAL] INDEX /
   DROP INDEX) 判 INPLACE, 不再是 unknown
2. evaluate_ddl_risk: 小表 CREATE INDEX -> use_ghost=False (不再误报大表)
3. evaluate_ddl_risk: 大表 CREATE INDEX -> use_ghost=True (**大表防呆不能被修坏**)
4. build_big_table_alert: 小表 -> None; 大表 -> 有 alert
5. 回归: ALTER ADD INDEX / MODIFY / DROP COLUMN / CREATE TABLE 分类不变
"""
import pytest

from sql.extensions.ddl_gh_ost.services import table_risk
from sql.extensions.ddl_gh_ost.services.table_risk import (
    RISK_COPY,
    RISK_INPLACE,
    RISK_UNKNOWN,
    build_big_table_alert,
    classify_alter_operation,
    evaluate_ddl_risk,
)

MYSQL_8022 = (8, 0, 22)
SMALL_TABLE = {"rows": 0, "size_bytes": 104857, "size_mb": 0.1, "table_name": "t_small"}
BIG_TABLE = {"rows": 2000000, "size_bytes": 209715200, "size_mb": 200.0,
             "table_name": "t_big"}

CREATE_INDEX_SQL = "CREATE INDEX `idx_channel_id` ON `t_party_api` (`channel_id`)"


@pytest.fixture
def fake_probe(monkeypatch):
    """mock 版本探测 + 表大小探测, 不碰真库"""
    monkeypatch.setattr(table_risk, "fetch_mysql_version", lambda instance: MYSQL_8022)

    def _size(instance, db_name, table_name):
        info = dict(BIG_TABLE if "big" in table_name else SMALL_TABLE)
        info["table_name"] = table_name
        return info

    monkeypatch.setattr(table_risk, "fetch_table_size", _size)
    return _size


# ===== 1) 分类器: 独立索引语句 =====

@pytest.mark.parametrize("sql", [
    "CREATE INDEX idx_c ON t (c)",
    "CREATE INDEX `idx_c` ON `t` (`c`)",
    "CREATE UNIQUE INDEX idx_c ON t (c)",
    "CREATE FULLTEXT INDEX idx_c ON t (c)",
    "CREATE SPATIAL INDEX idx_c ON t (c)",
    "create index idx_c on t (c)",
])
def test_create_index_classified_as_inplace(sql):
    """★ CREATE INDEX 必须判 INPLACE (等价 ALTER TABLE ADD INDEX), 不能是 unknown"""
    risk, label = classify_alter_operation(sql)
    assert risk == RISK_INPLACE, "CREATE INDEX 应判 INPLACE, 实际 %s (%s)" % (risk, label)
    assert label == "create_index"


def test_drop_index_classified_as_inplace():
    risk, label = classify_alter_operation("DROP INDEX idx_c ON t")
    assert risk == RISK_INPLACE, "DROP INDEX 应判 INPLACE, 实际 %s (%s)" % (risk, label)
    assert label == "drop_index"


def test_production_sql_classified_as_inplace():
    """生产原样 SQL (带反引号 + 末尾分号)"""
    risk, label = classify_alter_operation(
        "CREATE INDEX `idx_channel_id` ON `t_party_api` (`channel_id`);")
    assert risk == RISK_INPLACE, "生产 SQL 应判 INPLACE, 实际 %s (%s)" % (risk, label)


# ===== 2) 回归: 原有分类不变 =====

@pytest.mark.parametrize("sql,expected", [
    ("ALTER TABLE t ADD INDEX idx_c (c)", RISK_INPLACE),
    ("ALTER TABLE t ADD UNIQUE KEY uk_c (c)", RISK_INPLACE),
    ("ALTER TABLE t DROP INDEX idx_c", RISK_INPLACE),
    ("ALTER TABLE t DROP COLUMN c", RISK_INPLACE),
    ("ALTER TABLE t MODIFY COLUMN c INT NOT NULL", RISK_COPY),
    ("ALTER TABLE t CHANGE COLUMN c d INT", RISK_COPY),
    ("ALTER TABLE t CONVERT TO CHARACTER SET utf8mb4", RISK_COPY),
    ("ALTER TABLE t ENGINE=InnoDB", RISK_COPY),
    ("CREATE TABLE t (id int)", RISK_UNKNOWN),
    ("SELECT 1 FROM t", RISK_UNKNOWN),
    ("INSERT INTO t (c) VALUES (1)", RISK_UNKNOWN),
])
def test_existing_classification_unchanged(sql, expected):
    risk, _label = classify_alter_operation(sql)
    assert risk == expected, "%s 分类变了: %s" % (sql, risk)


# ===== 3) 决策: 小表不该走 gh-ost =====

def test_small_table_create_index_uses_native(fake_probe):
    """★ 小表 (0 行 / 0.1MB) 建索引 -> 走原生, 不走 gh-ost"""
    d = evaluate_ddl_risk(None, "db1", "t_small", CREATE_INDEX_SQL)
    assert d["use_ghost"] is False, (
        "小表建索引不该走 gh-ost, 实际 use_ghost=%s reason=%s" % (d["use_ghost"], d["reason"]))
    assert d["risk_level"] == RISK_INPLACE
    assert d["degraded"] is False, "不该是降级判定: %s" % d["reason"]


def test_big_table_create_index_still_uses_ghost(fake_probe):
    """★ 大表建索引 -> 仍走 gh-ost (防呆不能被修坏)"""
    d = evaluate_ddl_risk(None, "db1", "t_big", CREATE_INDEX_SQL)
    assert d["use_ghost"] is True, "大表建索引必须走 gh-ost, reason=%s" % d["reason"]
    assert d["risk_level"] == RISK_INPLACE
    assert d["threshold_source"] == "inplace"


# ===== 4) alert 层 =====

def test_build_big_table_alert_none_for_small_table(fake_probe):
    """★ 小表 -> 不产 alert (前端不弹红色大表告警, 不自动勾 gh-ost)"""
    alert = build_big_table_alert(
        instance=None, db_name="db1", table_name="t_small",
        alter_sql=CREATE_INDEX_SQL)
    assert alert is None, "小表不该产大表 alert: %s" % (alert,)


def test_build_big_table_alert_present_for_big_table(fake_probe):
    """大表 -> 仍产 alert"""
    alert = build_big_table_alert(
        instance=None, db_name="db1", table_name="t_big",
        alter_sql=CREATE_INDEX_SQL)
    assert alert is not None, "大表必须产 alert"
    assert alert["table_name"] == "t_big"
    assert alert["risk_level"] == RISK_INPLACE


# ===== 5) 未知类型仍然保守 (安全网不能拆) =====

def test_unknown_operation_still_conservative(fake_probe):
    """非 ALTER / 非索引语句 -> 仍然保守走 gh-ost (不能因为修了 CREATE INDEX 就放松)"""
    d = evaluate_ddl_risk(None, "db1", "t_big", "CREATE TABLE t2 (id int)")
    assert d["use_ghost"] is True, "未知类型必须保守走 gh-ost"
    assert d["risk_level"] == RISK_UNKNOWN
    assert d["degraded"] is True
