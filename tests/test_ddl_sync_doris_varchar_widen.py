# -*- coding: utf-8 -*-
"""DDL 跨库同步 → Doris：varchar()/char() 列统一转 varchar(65533) 单测

关联: docs/changelogs/2026-11-27_ddl-sync-doris-varchar-65533.md

覆盖三块:
1. `_widen_varchar_to_doris_max()` —— 改写规则本身 (命中 / 不命中 / 边界)
2. `_to_doris_add_column()` —— 跟既有 MySQL 专有子句剥离逻辑叠加后的结果
3. handler 端到端 —— Doris 目标库对的镜像工单 SQL 用 varchar(65533);
   **MySQL 目标库对的老行为一点不变** (零回归)

全部用 mock, 不依赖真实 MySQL / Doris。
"""
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from common.utils.const import WorkflowStatus
from sql.extensions.ddl_sync.models import DdlSyncHistory, DdlSyncPair, DdlSyncTable
from sql.extensions.ddl_sync.services import sync_trigger
from sql.extensions.ddl_sync.services.sync_trigger import (
    _DORIS_VARCHAR_MAX_LEN,
    _to_doris_add_column,
    _widen_varchar_to_doris_max,
    workflow_passed_handler,
)

pytestmark = pytest.mark.django_db


# ===========================================================================
# 假对象 (跟 tests/test_ddl_sync_doris.py 同构, 故意不 import —— 两边各自独立)
# ===========================================================================
class FakeQS:
    def __init__(self, items):
        self.items = list(items)

    def exists(self):
        return bool(self.items)

    def __iter__(self):
        return iter(self.items)

    def __bool__(self):
        return bool(self.items)

    def values_list(self, field, flat=False):
        return list(self.items)


class FakeTargetInstance:
    """Doris 目标实例。"""

    host = "127.0.0.1"
    port = 9030
    db_type = "doris"

    def get_username_password(self):
        return "u", "p"


class FakeMySqlTargetInstance:
    """MySQL 目标实例 (老路径)。"""

    host = "127.0.0.1"
    port = 3306
    db_type = "mysql"

    def get_username_password(self):
        return "u", "p"


class FakeGroup:
    group_id = 25
    group_name = "fake target group"


class FakePair:
    def __init__(self, target_instance=None, prefix="accard", suffixes="df,di"):
        self.id = 99
        self.name = "fake pair"
        self.source_db = "hly_accesscard"
        self.target_db = "ods"
        self.target_group = FakeGroup()
        self.source_instance = object()
        self.target_instance = (
            target_instance if target_instance is not None else FakeTargetInstance()
        )
        self.target_table_prefix = prefix
        self.target_table_suffixes = suffixes


class FakeAudit:
    current_status = WorkflowStatus.PASSED


class FakeContent:
    def __init__(self, sql):
        self.sql_content = sql


class FakeWorkflow:
    def __init__(self, sql, db_name="hly_accesscard", instance=None):
        self.id = 888
        self.status = "workflow_review_pass"
        self.db_name = db_name
        self.instance = instance if instance is not None else object()
        self.sqlworkflowcontent = FakeContent(sql)
        self.workflow_name = "varchar widen unit wf"

    def get_audit(self):
        return FakeAudit()


class FakeCursor:
    def __init__(self, rows):
        self.rows = rows

    def execute(self, sql, args=None):
        self.sql = sql
        self.args = args

    def fetchall(self):
        return list(self.rows)

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeConn:
    def __init__(self, rows):
        self.rows = rows
        self.closed = False

    def cursor(self):
        return FakeCursor(self.rows)

    def close(self):
        self.closed = True


@pytest.fixture
def table_lists():
    lists = {"whitelist": set(), "blacklist": set(), "override": {}}
    real_filter = DdlSyncTable.objects.filter

    def _filter(*args, **kwargs):
        st = kwargs.get("sync_type")
        tn = kwargs.get("table_name")
        if st in ("whitelist", "blacklist"):
            return FakeQS([tn] if tn in lists[st] else [])
        if "target_table_name" not in kwargs and st is None:
            return FakeQS([lists["override"][tn]] if tn in lists["override"] else [])
        return real_filter(*args, **kwargs)

    with patch.object(DdlSyncTable.objects, "filter", side_effect=_filter):
        yield lists


@pytest.fixture
def doris_pair():
    pair = FakePair()
    with patch.object(DdlSyncPair.objects, "filter", return_value=FakeQS([pair])):
        yield pair


@pytest.fixture
def history_recorder():
    created = []

    def _create(**kwargs):
        created.append(kwargs)
        return kwargs

    with patch.object(DdlSyncHistory.objects, "create", side_effect=_create):
        yield created


# ===========================================================================
# 1. 改写规则
# ===========================================================================
def test_widen_varchar_basic():
    out, note = _widen_varchar_to_doris_max("`c1` varchar(64)")
    assert out == "`c1` VARCHAR(%d)" % _DORIS_VARCHAR_MAX_LEN
    assert "VARCHAR(%d)" % _DORIS_VARCHAR_MAX_LEN in note


def test_widen_char_becomes_varchar():
    """char 一律转成 varchar (MySQL CHAR 是定长补空格语义, Doris CHAR 语义不同)。"""
    out, note = _widen_varchar_to_doris_max("`c1` char(10)")
    assert out == "`c1` VARCHAR(%d)" % _DORIS_VARCHAR_MAX_LEN
    assert "CHAR(10)" in note


def test_widen_is_case_insensitive():
    for src in ("`c1` VARCHAR(64)", "`c1` Char(10)", "`c1` vArChAr(64)"):
        out, _ = _widen_varchar_to_doris_max(src)
        assert out == "`c1` VARCHAR(%d)" % _DORIS_VARCHAR_MAX_LEN, src


def test_widen_allows_spaces_around_length():
    out, _ = _widen_varchar_to_doris_max("`c1` varchar ( 64 )")
    assert out == "`c1` VARCHAR(%d)" % _DORIS_VARCHAR_MAX_LEN


def test_widen_keeps_trailing_attributes():
    """NOT NULL / DEFAULT / COMMENT / AFTER 必须原样保留。"""
    out, _ = _widen_varchar_to_doris_max(
        "`c1` varchar(64) NOT NULL DEFAULT '' COMMENT '备注' AFTER `c0`"
    )
    assert out == (
        "`c1` VARCHAR(%d) NOT NULL DEFAULT '' COMMENT '备注' AFTER `c0`"
        % _DORIS_VARCHAR_MAX_LEN
    )


def test_widen_does_not_touch_comment_content():
    """COMMENT 里的 'varchar(10)' 是数据不是类型 —— 不能被改。"""
    out, _ = _widen_varchar_to_doris_max("`c1` int COMMENT 'varchar(10)'")
    assert out == "`c1` int COMMENT 'varchar(10)'"


def test_widen_does_not_touch_default_content():
    """DEFAULT 里的 'char(1)' 不能被改。"""
    out, _ = _widen_varchar_to_doris_max("`c1` int NOT NULL DEFAULT 'char(1)'")
    assert out == "`c1` int NOT NULL DEFAULT 'char(1)'"


def test_widen_leaves_other_types_alone():
    """非 varchar/char 类型一律不动。"""
    for src in (
        "`c1` INT",
        "`c1` BIGINT(20)",
        "`c1` DECIMAL(10,2)",
        "`c1` TEXT",
        "`c1` LONGTEXT",
        "`c1` DATETIME",
        "`c1` BINARY(16)",
        "`c1` VARBINARY(16)",
        "`c1` ENUM('a','b')",
        "`c1` JSON",
        "`c1` FLOAT",
        "`c1` TINYINT(1)",
    ):
        out, note = _widen_varchar_to_doris_max(src)
        assert out == src, src
        assert note == "", src


def test_widen_ignores_varchar_without_length():
    """varchar 不带长度 (MySQL 本身非法) -> 不动, 不猜。"""
    src = "`c1` varchar"
    out, note = _widen_varchar_to_doris_max(src)
    assert out == src
    assert note == ""


def test_widen_already_max_len_is_idempotent():
    """已经是 varchar(65533) -> 不变 (幂等)。"""
    src = "`c1` VARCHAR(%d)" % _DORIS_VARCHAR_MAX_LEN
    out, _ = _widen_varchar_to_doris_max(src)
    assert out == src


def test_widen_strips_mysql_binary_attribute():
    """CHAR(n) BINARY / VARCHAR(n) BINARY: BINARY 是 MySQL 专有属性, Doris 没有。"""
    out, note = _widen_varchar_to_doris_max("`c1` char(10) BINARY")
    assert out == "`c1` VARCHAR(%d)" % _DORIS_VARCHAR_MAX_LEN
    assert "BINARY" not in out
    assert "BINARY" in note


def test_widen_handles_column_named_like_type():
    """列名就叫 char / varchar -> 不能把列名当类型改掉。"""
    out, _ = _widen_varchar_to_doris_max("`char` varchar(10)")
    assert out == "`char` VARCHAR(%d)" % _DORIS_VARCHAR_MAX_LEN
    out2, _ = _widen_varchar_to_doris_max("`varchar` int")
    assert out2 == "`varchar` int"


def test_widen_unquoted_column_name():
    out, _ = _widen_varchar_to_doris_max("c1 varchar(64)")
    assert out == "c1 VARCHAR(%d)" % _DORIS_VARCHAR_MAX_LEN


def test_widen_only_first_segment_of_multicolumn():
    """多列 ADD COLUMN: 每段各自判定, 只改 varchar 那段。"""
    out, _ = _widen_varchar_to_doris_max("`b` varchar(10)")
    assert out == "`b` VARCHAR(%d)" % _DORIS_VARCHAR_MAX_LEN
    out2, _ = _widen_varchar_to_doris_max("`a` int")
    assert out2 == "`a` int"


# ===========================================================================
# 2. _to_doris_add_column 叠加既有逻辑
# ===========================================================================
def test_to_doris_add_column_widens_varchar():
    sql, note = _to_doris_add_column("`c1` VARCHAR(64) NULL", "ods_x_df")
    assert sql == "ALTER TABLE `ods_x_df` ADD COLUMN `c1` VARCHAR(%d) NULL;" % _DORIS_VARCHAR_MAX_LEN
    assert "65533" in note


def test_to_doris_add_column_widens_char():
    sql, _ = _to_doris_add_column("`c1` CHAR(10) NULL", "ods_x_df")
    assert sql == "ALTER TABLE `ods_x_df` ADD COLUMN `c1` VARCHAR(%d) NULL;" % _DORIS_VARCHAR_MAX_LEN


def test_to_doris_add_column_multicolumn_only_widens_varchar():
    sql, _ = _to_doris_add_column(
        "`a` INT NOT NULL, `b` VARCHAR(64) NULL", "ods_x_df"
    )
    assert "`a` INT NOT NULL" in sql
    assert "`b` VARCHAR(%d) NULL" % _DORIS_VARCHAR_MAX_LEN in sql
    assert "VARCHAR(64)" not in sql


def test_to_doris_add_column_non_char_types_unchanged():
    """既有行为不能被带偏: INT / DECIMAL / TEXT 保持原样。"""
    sql, _ = _to_doris_add_column("`c1` INT NULL", "ods_x_df")
    assert sql == "ALTER TABLE `ods_x_df` ADD COLUMN `c1` INT NULL;"
    sql, _ = _to_doris_add_column("`amt` DECIMAL(10,2) NULL", "ods_x_df")
    assert sql == "ALTER TABLE `ods_x_df` ADD COLUMN `amt` DECIMAL(10,2) NULL;"
    sql, _ = _to_doris_add_column("`txt` TEXT NULL", "ods_x_df")
    assert sql == "ALTER TABLE `ods_x_df` ADD COLUMN `txt` TEXT NULL;"


def test_to_doris_add_column_still_strips_mysql_only_clauses():
    """既有行为: ALGORITHM/LOCK/CHARSET 照剥不误。"""
    sql, note = _to_doris_add_column(
        "`c1` VARCHAR(64) NULL, ALGORITHM=INPLACE, LOCK=NONE", "ods_x_df"
    )
    assert "ALGORITHM" not in sql and "LOCK" not in sql
    assert "`c1` VARCHAR(%d) NULL" % _DORIS_VARCHAR_MAX_LEN in sql
    assert "ALGORITHM" in note


def test_to_doris_add_column_keeps_comment_after_default():
    sql, _ = _to_doris_add_column(
        "`c1` VARCHAR(64) NOT NULL DEFAULT 0 COMMENT '备注' AFTER `c0`", "ods_x_df"
    )
    assert "COMMENT '备注'" in sql
    assert "AFTER `c0`" in sql
    assert "NOT NULL" in sql
    assert "DEFAULT 0" in sql


def test_to_doris_add_column_note_mentions_both_changes():
    """note 要同时说明「剥了什么」和「放大了什么」。"""
    _, note = _to_doris_add_column(
        "`c1` VARCHAR(64) NULL, ALGORITHM=INPLACE", "ods_x_df"
    )
    assert "ALGORITHM" in note
    assert "65533" in note


# ===========================================================================
# 3. handler 端到端
# ===========================================================================
def _run_handler(wf):
    workflow_passed_handler(object, wf, created=False)


def test_handler_doris_varchar_column_widened(
    table_lists, doris_pair, history_recorder
):
    """★ 正题: Doris 目标库对 + varchar 列 -> 镜像工单用 varchar(65533)。"""
    table_lists["whitelist"].add("t1")
    wf = FakeWorkflow("ALTER TABLE `t1` ADD COLUMN `c1` VARCHAR(64) NULL;")

    with patch.object(sync_trigger, "create_target_workflow") as mock_create, \
            patch("pymysql.connect", return_value=FakeConn([("ods_accard_t1_df",)])):
        mock_create.return_value = FakeWorkflow("mirror", db_name="ods")
        _run_handler(wf)

    assert mock_create.call_count == 1
    sql = mock_create.call_args[0][2]
    assert "ALTER TABLE `ods_accard_t1_df` ADD COLUMN `c1` VARCHAR(%d) NULL;" % _DORIS_VARCHAR_MAX_LEN in sql
    assert "VARCHAR(64)" not in sql


def test_handler_doris_char_column_widened(
    table_lists, doris_pair, history_recorder
):
    table_lists["whitelist"].add("t1")
    wf = FakeWorkflow("ALTER TABLE `t1` ADD COLUMN `c1` CHAR(10) NULL;")

    with patch.object(sync_trigger, "create_target_workflow") as mock_create, \
            patch("pymysql.connect", return_value=FakeConn([("ods_accard_t1_df",)])):
        mock_create.return_value = FakeWorkflow("mirror", db_name="ods")
        _run_handler(wf)

    assert mock_create.call_count == 1
    sql = mock_create.call_args[0][2]
    assert "VARCHAR(%d)" % _DORIS_VARCHAR_MAX_LEN in sql
    assert "CHAR(10)" not in sql


def test_handler_mysql_route_zero_regression(
    table_lists, history_recorder
):
    """★ MySQL 目标库对的老行为一点不变: varchar(64) 仍然是 varchar(64)。"""
    mysql_pair = FakePair(FakeMySqlTargetInstance())
    with patch.object(DdlSyncPair.objects, "filter", return_value=FakeQS([mysql_pair])):
        table_lists["whitelist"].add("t1")
        wf = FakeWorkflow("ALTER TABLE `t1` ADD COLUMN `c1` VARCHAR(64) NULL;")

        with patch.object(sync_trigger, "create_target_workflow") as mock_create, \
                patch.object(sync_trigger, "_target_table_exists", return_value=(True, "")):
            mock_create.return_value = FakeWorkflow("mirror", db_name="hly_accesscard")
            _run_handler(wf)

    assert mock_create.call_count == 1, "MySQL 路线照样要生成镜像工单"
    sql = mock_create.call_args[0][2]
    assert "VARCHAR(64)" in sql, "MySQL 路线不许被改成 varchar(65533)"
    assert "65533" not in sql


def test_handler_doris_delete_not_affected(
    table_lists, doris_pair, history_recorder
):
    """DELETE 分支不经过列定义改写 -> 行为不变。"""
    table_lists["whitelist"].add("t1")
    wf = FakeWorkflow("DELETE FROM `t1` WHERE `id` = 5;")

    with patch.object(sync_trigger, "create_target_workflow") as mock_create, \
            patch("pymysql.connect", return_value=FakeConn([("ods_accard_t1_df",)])):
        mock_create.return_value = FakeWorkflow("mirror", db_name="ods")
        _run_handler(wf)

    assert mock_create.call_count == 1
    sql = mock_create.call_args[0][2]
    assert sql == "DELETE FROM `ods_accard_t1_df` WHERE `id` = 5;"
    assert "65533" not in sql
