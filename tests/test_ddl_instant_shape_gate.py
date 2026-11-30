"""DDL INSTANT 形态门回归测试 (2026-11-30)

## 关联: docs/changelogs/2026-11-30_ddl-instant-shape-gate-multicolumn.md

## 触发: 生产工单 #5156「好慧运上线需要调整的表结构」
6 条语句全是**末尾加列**的 ADD COLUMN (业务方最常见写法: 一条 ALTER 加几列),
按产品口径应该走 MySQL 8 online DDL 原生执行 (点「立即执行」即可), 不该进 gh-ost。

实际却被推进了 gh-ost 队列 -> 工单页「立即执行」按钮消失 (has_active_ghost_task 守卫)
-> 提交人 (研发组, 无执行权) 零执行入口 -> 业务方来问人。

## 根因: instant_add_column.check_alter_shape 用裸逗号判「多子句」
`_MULTI_CLAUSE_RE = re.compile(r",")` 让下面三类语句全部被误判成「非纯 ADD COLUMN」:
1. 多列 ADD COLUMN (逗号分隔多个合法 ADD) —— 8.0.12+ 本来就支持 INSTANT
2. 单列 `ADD c decimal(15, 2)` —— 逗号在**类型定义内部**
3. COMMENT 文本里含 after / drop / change 等词 —— 关键字表对整段 body 裸 search

## 核心覆盖
1. check_alter_shape: 多列 / decimal 逗号 / enum / COMMENT 含关键字 → 放行
2. check_alter_shape: AFTER / FIRST / ADD INDEX / AUTO_INCREMENT / 函数默认值 → 拦截
3. classify_alter_operation: 多列末尾 → instant (带列数); AFTER → inplace; MODIFY → copy
4. evaluate_ddl_risk: 大表多列 + 门 3 过 → use_ghost=False (**大表不再进 gh-ost**)
5. evaluate_ddl_risk: 门 3 不过 (分区表) → 降级 INPLACE → 大表仍走 gh-ost (**防呆不能被修坏**)
6. build_big_table_alert: 大表多列 → None (提交页不再自动勾 gh-ost)
"""
import pytest

from sql.extensions.ddl_gh_ost.services import instant_add_column, table_risk
from sql.extensions.ddl_gh_ost.services.instant_add_column import (
    build_instant_alter_sql,
    check_alter_shape,
)
from sql.extensions.ddl_gh_ost.services.table_risk import (
    RISK_COPY,
    RISK_INSTANT,
    RISK_INPLACE,
    RISK_UNKNOWN,
    build_big_table_alert,
    classify_alter_operation,
    evaluate_ddl_risk,
)

MYSQL_8022 = (8, 0, 22)
MYSQL_57 = (5, 7, 44)

SMALL_TABLE = {"rows": 100, "size_bytes": 104857, "size_mb": 0.1, "table_name": "t_small"}
BIG_TABLE = {"rows": 2000000, "size_bytes": 89309184, "size_mb": 85.2,
             "table_name": "t_big"}

# 生产 #5156 的真实语句 (逐字)
WF5156_WAYBILL_INFO = (
    "ALTER TABLE waybill_info\n"
    "    ADD down_type     int          NULL DEFAULT NULL COMMENT '下游类型（1：自有司机 2：外调司机 3：外调车队 4：承运商）',\n"
    "    ADD down_id       bigint       NULL DEFAULT NULL COMMENT '下游id',\n"
    "    ADD down_name     varchar(100) NULL DEFAULT NULL COMMENT '下游名称',\n"
    "    ADD union_waybill tinyint      NULL DEFAULT NULL COMMENT '是否联合承运运单（1：是 2：否）'"
)
WF5156_WAYBILL_PAY = (
    "ALTER TABLE waybill_pay\n"
    "    ADD down_money        decimal(15, 2) NULL DEFAULT NULL COMMENT '实际支付下游应付',\n"
    "    ADD down_money_status tinyint        NULL DEFAULT NULL COMMENT '下游应付状态（0:不可申请 1:待申请（满足条件后） 2:待财务审核 3:财务拒绝 6:已支付）'"
)


class _FakeInstance:
    id = 999
    instance_name = "fake"


@pytest.fixture(autouse=True)
def _clear_cache():
    instant_add_column.clear_table_conditions_cache()
    yield
    instant_add_column.clear_table_conditions_cache()


@pytest.fixture
def fake_probe(monkeypatch):
    """mock 版本 / 表大小 / 门 3, 不碰真库。门 3 默认通过。"""
    monkeypatch.setattr(table_risk, "fetch_mysql_version", lambda instance: MYSQL_8022)

    def _size(instance, db_name, table_name):
        info = dict(BIG_TABLE if "big" in table_name else SMALL_TABLE)
        info["table_name"] = table_name
        return info

    monkeypatch.setattr(table_risk, "fetch_table_size", _size)
    monkeypatch.setattr(
        instant_add_column, "check_table_conditions_cached",
        lambda instance, db, table: (True, "InnoDB / Dynamic, 符合 INSTANT 表条件", {}),
    )
    return _size


# =====================================================================
# 1) 形态门: 之前被误拦、现在必须放行的
# =====================================================================

@pytest.mark.parametrize("sql, expect_cols", [
    ("ALTER TABLE t ADD c int NULL DEFAULT NULL", 1),
    ("ALTER TABLE t ADD COLUMN c int NULL DEFAULT NULL", 1),
    # ★ 逗号在类型定义内部 —— 老代码裸逗号会误拦
    ("ALTER TABLE t ADD c decimal(15, 2) NULL DEFAULT NULL", 1),
    ("ALTER TABLE t ADD c enum('a','b') NULL DEFAULT NULL", 1),
    ("ALTER TABLE t ADD c set('x','y') NULL DEFAULT NULL", 1),
    ("ALTER TABLE t ADD c point(1, 2) NULL DEFAULT NULL", 1),
    # ★ 多列末尾 ADD COLUMN —— 8.0.12+ 支持 INSTANT, 老代码全拦
    ("ALTER TABLE t ADD a int NULL, ADD b bigint NULL", 2),
    ("ALTER TABLE t ADD a int NULL, ADD b bigint NULL, ADD c varchar(50) NULL", 3),
    ("ALTER TABLE t ADD a decimal(15,2) NULL, ADD b int NULL", 2),
    # ★ COMMENT 自由文本含关键字 —— 老代码整段裸 search 会误伤
    ("ALTER TABLE t ADD c int NULL COMMENT 'after the change'", 1),
    ("ALTER TABLE t ADD c int NULL COMMENT 'drop the old col'", 1),
    ("ALTER TABLE t ADD c int NULL COMMENT 'change it'", 1),
    ("ALTER TABLE t ADD c int NULL COMMENT 'first drop, then add'", 1),
    # 列名本身叫 after / first —— 不该被当成位置子句
    ("ALTER TABLE t ADD after int NULL", 1),
    ("ALTER TABLE t ADD first int NULL", 1),
    # 生产真实语句
    (WF5156_WAYBILL_INFO, 4),
    (WF5156_WAYBILL_PAY, 2),
])
def test_shape_allows_instant_candidates(sql, expect_cols):
    """★ 这些语句必须判 INSTANT 形态 (老代码全部误拦成 inplace)"""
    ok, msg, ev = check_alter_shape(sql)
    assert ok, "应放行 INSTANT 形态, 实际被拦: %s" % msg
    assert ev.get("column_count") == expect_cols, \
        "列数应为 %d, 实际 %s" % (expect_cols, ev.get("column_count"))


# =====================================================================
# 2) 形态门: 必须继续拦的 (产品口径: AFTER/FIRST 一律不走原生)
# =====================================================================

@pytest.mark.parametrize("sql, expect_kw", [
    ("ALTER TABLE t ADD c int NULL AFTER id", "after"),
    ("ALTER TABLE t ADD c int NULL FIRST", "first"),
    ("ALTER TABLE t ADD a int NULL, ADD b int NULL AFTER id", "after"),
    ("ALTER TABLE t ADD c int NULL AFTER id COMMENT 'x'", "after"),
    ("ALTER TABLE t ADD c int NULL, ALGORITHM=INPLACE", "algorithm"),
    ("ALTER TABLE t ADD c int NULL, LOCK=NONE", "lock"),
    ("ALTER TABLE t ADD c int AUTO_INCREMENT", "auto_increment"),
    ("ALTER TABLE t ADD c int PRIMARY KEY", "primary"),
    ("ALTER TABLE t ADD c int UNIQUE", "unique"),
    ("ALTER TABLE t ADD c int GENERATED ALWAYS AS (a+1) STORED", "stored"),
    ("ALTER TABLE t ADD c int INVISIBLE", "visible"),
    ("ALTER TABLE t ADD c timestamp DEFAULT NOW()", "now"),
    ("ALTER TABLE t ADD c int, ADD INDEX idx_c (c)", "index"),
    ("ALTER TABLE t ADD CONSTRAINT fk FOREIGN KEY (a) REFERENCES b(id)", "constraint"),
    ("ALTER TABLE t ADD PRIMARY KEY (id)", ""),
])
def test_shape_still_blocks_dangerous(sql, expect_kw):
    """★ 这些仍必须被拦 (走 gh-ost 保守方向)"""
    ok, msg, ev = check_alter_shape(sql)
    assert not ok, "应被拦, 实际放行了: %s" % sql
    if expect_kw:
        assert expect_kw in msg.lower() or expect_kw in msg, \
            "拦截原因应含 %r, 实际: %s" % (expect_kw, msg)


@pytest.mark.parametrize("sql", [
    "CREATE INDEX idx_c ON t (c)",
    "SELECT 1",
    "",
])
def test_shape_rejects_non_alter(sql):
    ok, msg, ev = check_alter_shape(sql)
    assert not ok


# =====================================================================
# 3) 分类器
# =====================================================================

def test_classify_multicolumn_is_instant():
    """★ 生产 #5156 的多列语句必须判 instant (老代码判 inplace)"""
    risk, label = classify_alter_operation(WF5156_WAYBILL_INFO)
    assert risk == RISK_INSTANT, "应判 INSTANT, 实际 %s (%s)" % (risk, label)
    assert "×4" in label, "matched 应带列数, 实际: %s" % label


def test_classify_single_decimal_is_instant():
    """★ 单列 decimal(15,2) 必须判 instant (老代码判 inplace)"""
    risk, label = classify_alter_operation(
        "ALTER TABLE t ADD c decimal(15, 2) NULL DEFAULT NULL COMMENT 'x'")
    assert risk == RISK_INSTANT, "应判 INSTANT, 实际 %s (%s)" % (risk, label)


def test_classify_comment_keyword_not_copy():
    """★ COMMENT 里的 change 不得被判成 COPY (老代码会)"""
    risk, label = classify_alter_operation(
        "ALTER TABLE t ADD c int NULL COMMENT 'change the value'")
    assert risk == RISK_INSTANT, "应判 INSTANT, 实际 %s (%s)" % (risk, label)


def test_classify_after_still_inplace():
    risk, label = classify_alter_operation("ALTER TABLE t ADD c int NULL AFTER id")
    assert risk == RISK_INPLACE
    assert label == "add_column_after"


def test_classify_modify_still_copy():
    risk, label = classify_alter_operation("ALTER TABLE t MODIFY COLUMN c int")
    assert risk == RISK_COPY
    assert label == "modify"


def test_classify_create_index_regression_bug52():
    """DBA-bug-52 回归: 独立 CREATE INDEX 仍判 INPLACE, 不能被修坏"""
    risk, label = classify_alter_operation("CREATE INDEX idx_c ON t (c)")
    assert risk == RISK_INPLACE
    assert label == "create_index"


# =====================================================================
# 4) 风险评估: 大表多列不再进 gh-ost
# =====================================================================

def test_big_table_multicolumn_runs_native(fake_probe):
    """★ 大表 + 多列末尾 ADD COLUMN -> 走原生 INSTANT (老代码进 gh-ost 队列)"""
    d = evaluate_ddl_risk(_FakeInstance(), "hly_platform", "t_big", WF5156_WAYBILL_INFO)
    assert d["use_ghost"] is False, \
        "大表多列末尾加列应走原生, 实际 use_ghost=%s reason=%s" % (d["use_ghost"], d["reason"])
    assert d["threshold_source"] == "instant"
    assert d["risk_level"] == RISK_INSTANT


def test_big_table_single_decimal_runs_native(fake_probe):
    """★ 大表 + 单列 decimal(15,2) -> 走原生"""
    d = evaluate_ddl_risk(
        _FakeInstance(), "hly_platform", "t_big",
        "ALTER TABLE t_big ADD c decimal(15, 2) NULL DEFAULT NULL COMMENT 'x'")
    assert d["use_ghost"] is False, d["reason"]


def test_big_table_alert_none_for_multicolumn(fake_probe):
    """★ 大表多列 -> 不告警 -> 提交页不再自动勾 gh-ost"""
    alert = build_big_table_alert(
        _FakeInstance(), "hly_platform", "t_big", WF5156_WAYBILL_INFO)
    assert alert is None, "大表多列末尾加列不该报大表告警, 实际: %s" % alert


def test_big_table_after_still_ghost(fake_probe):
    """★ 大表 + AFTER 仍必须走 gh-ost (防呆不能被修坏)"""
    d = evaluate_ddl_risk(
        _FakeInstance(), "hly_platform", "t_big",
        "ALTER TABLE t_big ADD c int NULL AFTER id")
    assert d["use_ghost"] is True, d["reason"]


def test_big_table_modify_still_ghost(fake_probe):
    """★ 大表 + MODIFY (锁写) 仍必须走 gh-ost"""
    d = evaluate_ddl_risk(
        _FakeInstance(), "hly_platform", "t_big",
        "ALTER TABLE t_big MODIFY COLUMN c int")
    assert d["use_ghost"] is True, d["reason"]


# =====================================================================
# 5) 门 3 补齐: 表条件不过 -> 降级 INPLACE, 大表仍走 gh-ost
# =====================================================================

def test_gate3_blocks_instant_for_partitioned_table(fake_probe, monkeypatch):
    """★ 门 3 不过 (分区表) -> 不能 INSTANT -> 降级 INPLACE -> 大表仍走 gh-ost"""
    monkeypatch.setattr(
        instant_add_column, "check_table_conditions_cached",
        lambda instance, db, table: (False, "分区表有 3 个分区，INSTANT 不支持，走 gh-ost", {}),
    )
    d = evaluate_ddl_risk(_FakeInstance(), "hly_platform", "t_big", WF5156_WAYBILL_INFO)
    assert d["use_ghost"] is True, \
        "门 3 不过时大表必须仍走 gh-ost, 实际 use_ghost=%s" % d["use_ghost"]
    assert d["table_gate"] is not None and d["table_gate"]["passed"] is False
    assert d["risk_level"] == RISK_INPLACE


def test_gate3_block_small_table_still_native(fake_probe, monkeypatch):
    """门 3 不过 + 小表 -> 仍走原生 (INPLACE < 50MB)"""
    monkeypatch.setattr(
        instant_add_column, "check_table_conditions_cached",
        lambda instance, db, table: (False, "ROW_FORMAT=Compressed，INSTANT 不支持，走 gh-ost", {}),
    )
    d = evaluate_ddl_risk(_FakeInstance(), "hly_platform", "t_small", WF5156_WAYBILL_INFO)
    assert d["use_ghost"] is False, d["reason"]
    assert d["threshold_source"] == "inplace"


# =====================================================================
# 6) 版本门: 5.7 无 INSTANT -> 走 COPY 阈值
# =====================================================================

def test_mysql57_multicolumn_goes_copy_threshold(fake_probe, monkeypatch):
    monkeypatch.setattr(table_risk, "fetch_mysql_version", lambda instance: MYSQL_57)
    d = evaluate_ddl_risk(_FakeInstance(), "hly_platform", "t_small", WF5156_WAYBILL_INFO)
    assert d["use_ghost"] is False, "小表即使 5.7 也走原生"
    assert d["risk_level"] == RISK_COPY
    assert d["threshold_source"] == "copy"


# =====================================================================
# 7) ALGORITHM=INSTANT 兜底
# =====================================================================

def test_build_instant_sql_appends_algorithm():
    sql = build_instant_alter_sql("ALTER TABLE t ADD a int, ADD b int")
    assert sql.endswith(", ALGORITHM=INSTANT")
    assert "ADD a int" in sql and "ADD b int" in sql


def test_build_instant_sql_keeps_existing_algorithm():
    sql = build_instant_alter_sql("ALTER TABLE t ADD a int, ALGORITHM=INPLACE")
    assert sql == "ALTER TABLE t ADD a int, ALGORITHM=INPLACE"


# =====================================================================
# 8) 缺陷 5: information_schema 统计陈旧 -> 保守走 gh-ost
# =====================================================================

class _FakeCursor:
    def __init__(self, row):
        self._row = row

    def execute(self, sql, args=None):
        pass

    def fetchone(self):
        return self._row

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _FakeConn:
    def __init__(self, row):
        self._row = row

    def cursor(self):
        return _FakeCursor(self._row)

    def close(self):
        pass


@pytest.fixture
def fake_table_row(monkeypatch):
    """把 information_schema.TABLES 的返回值固定下来。"""
    from sql.extensions.ddl_gh_ost.services import db as db_mod
    monkeypatch.setattr(db_mod, "_get_creds",
                        lambda instance: ("u", "p", ("h", 3306)))
    state = {"row": (0, 0, 0)}

    def _connect(**kwargs):
        return _FakeConn(state["row"])

    monkeypatch.setattr(table_risk.pymysql, "connect", _connect)
    return state


def test_stale_statistics_treated_as_unknown(fake_table_row):
    """★ 25 万行但 DATA_LENGTH=16KB (统计 24h 未刷新) -> 当查不到处理 -> 保守"""
    fake_table_row["row"] = (250000, 16384, 0)
    info = table_risk.fetch_table_size(_FakeInstance(), "db1", "t1")
    assert info is None, "统计陈旧必须当查不到处理, 实际 %s" % (info,)


def test_fresh_statistics_used(fake_table_row):
    """ANALYZE 之后的真实大小要正常读出来"""
    fake_table_row["row"] = (245443, 76136448, 0)
    info = table_risk.fetch_table_size(_FakeInstance(), "db1", "t1")
    assert info is not None
    assert info["size_mb"] == 72.6
    assert info["rows"] == 245443


def test_empty_table_not_treated_as_stale(fake_table_row):
    """空表 (rows=0, size=0) 是合理的, 不能被当查不到 (否则空表也进 gh-ost)"""
    fake_table_row["row"] = (0, 0, 0)
    info = table_risk.fetch_table_size(_FakeInstance(), "db1", "t1")
    assert info is not None
    assert info["size_mb"] == 0.0


def test_one_row_table_not_treated_as_stale(fake_table_row):
    """1 行的表 size=16KB 是合理的"""
    fake_table_row["row"] = (1, 16384, 0)
    info = table_risk.fetch_table_size(_FakeInstance(), "db1", "t1")
    assert info is not None


def test_missing_row_returns_none(fake_table_row):
    """查不到行 -> None -> 保守走 gh-ost"""
    fake_table_row["row"] = None
    assert table_risk.fetch_table_size(_FakeInstance(), "db1", "t1") is None


def test_stale_statistics_forces_ghost(fake_table_row, monkeypatch):
    """★ 统计陈旧的大表 -> evaluate_ddl_risk 保守走 gh-ost (不误判成小表走原生)"""
    # 只 mock 版本探测, fetch_table_size 走**真实逻辑** (pymysql 已 mock)
    monkeypatch.setattr(table_risk, "fetch_mysql_version", lambda instance: MYSQL_8022)
    fake_table_row["row"] = (250000, 16384, 0)
    d = evaluate_ddl_risk(_FakeInstance(), "db1", "t_big", WF5156_WAYBILL_INFO)
    assert d["use_ghost"] is True, \
        "统计陈旧的大表必须保守走 gh-ost, 实际 %s reason=%s" % (d["use_ghost"], d["reason"])
    assert d["degraded"] is True

