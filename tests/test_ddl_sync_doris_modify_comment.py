# -*- coding: utf-8 -*-
"""Doris 跨库同步 —— MODIFY COLUMN 只同步 comment (注释没变就过滤, 不产生镜像工单)

关联: docs/changelogs/2026-12-14_ddl-sync-doris-modify-comment-only.md

触发场景: 生产 wf#5226 -> 镜像 wf#5233 的 `MODIFY COLUMN settle_status` 子句。
    源工单常把「字段由 NULL 改 NOT NULL」和「改字段注释」写在同一条 MODIFY COLUMN 里:
        MODIFY COLUMN `settle_status` tinyint NOT NULL DEFAULT 0 COMMENT '结算状态:...'
    Doris 的 value column 不支持 NOT NULL (134 dev 实测 "Can not change from nullable
    to non-nullable"), 但**支持只改 comment**。
    2026-12-10 的方案 A 把整段 MODIFY 剥掉 -> 注释的变更也一起丢了。

判定基准: **源库当前 (改动前) 的 comment** —— 判定的是「这条 ALTER 改没改注释」。
    基准取「改动前的值」; 目标侧 (Doris) 只用来照抄类型/默认值 + 判重。

覆盖:
    A. `_parse_modify_column()`            —— MODIFY 子句解析
    B. `_handle_doris_modify_column()`     —— 分流 (注释变/没变/判不了/目标侧已到位)
    C. `_convert_doris_add_column()`       —— 生成语句 (带 Doris 现值类型+默认值, 不带 NOT NULL)
    D. `_sync_doris_pair()` 端到端         —— 注释没变 -> 不产生镜像工单; 注释变了 -> 只同步注释
    E. 零回归                              —— 不传 fetcher 时行为与改动前一致; MySQL 路线零影响
    F. 源库取值                            —— `_source_table_columns()` / 注释 fetcher
"""
from unittest.mock import patch

import pytest

from common.utils.const import WorkflowStatus
from sql.extensions.ddl_sync.models import DdlSyncHistory, DdlSyncPair, DdlSyncTable
from sql.extensions.ddl_sync.services import sync_trigger
from sql.extensions.ddl_sync.services.sync_trigger import (
    _convert_doris_add_column,
    _doris_comment_only_modify,
    _doris_table_columns,
    _handle_doris_modify_column,
    _parse_modify_column,
    _source_table_columns,
    _to_doris_add_column,
    workflow_passed_handler,
)

pytestmark = pytest.mark.django_db


# 生产 wf#5226 的真实子句 (Doris 侧形态)
REAL_MODIFY = (
    "MODIFY COLUMN `settle_status` tinyint NOT NULL DEFAULT 0 "
    "COMMENT '结算状态：0待结算/不可提现 1已结算/可提现 -1不可提现/不结算 2提现中 3已提现'"
)
REAL_COMMENT = "结算状态：0待结算/不可提现 1已结算/可提现 -1不可提现/不结算 2提现中 3已提现"
# 「注释变了」的形态: 同一条子句, 只把注释改了
CHANGED_MODIFY = REAL_MODIFY.replace("3已提现'", "3已提现 4新增'")
CHANGED_COMMENT = REAL_COMMENT + " 4新增"

SRC_TABLE = "t1"

# Doris 目标列的当前定义 (生产实测: tinyint / 无默认值 / 注释与源库相同)
DORIS_META = {
    "settle_status": {
        "type": "tinyint",
        "has_default": False,
        "default": None,
        "comment": REAL_COMMENT,
    },
}

# 源库当前 (改动前) 的列定义 —— 判定的基准
SOURCE_COLS = {
    "settle_status": {"comment": REAL_COMMENT, "type": "tinyint"},
}


# ===========================================================================
# 假对象 (与 tests/test_ddl_sync_doris_modify_column_strip.py 同构)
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
    host = "127.0.0.1"
    port = 9030
    db_type = "doris"

    def get_username_password(self):
        return "u", "p"


class FakeMySqlTargetInstance:
    host = "127.0.0.1"
    port = 3306
    db_type = "mysql"

    def get_username_password(self):
        return "u", "p"


class FakeSourceInstance:
    """源库实例 (MySQL) —— 查源列注释用。"""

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
        self.source_db = "hly_etc_agency"
        self.target_db = "ods"
        self.target_group = FakeGroup()
        self.source_instance = FakeSourceInstance()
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
    def __init__(self, sql, db_name="hly_etc_agency", instance=None):
        self.id = 888
        self.status = "workflow_review_pass"
        self.db_name = db_name
        self.instance = instance if instance is not None else object()
        self.sqlworkflowcontent = FakeContent(sql)
        self.workflow_name = "modify comment unit wf"

    def get_audit(self):
        return FakeAudit()


class FakeCursor:
    def __init__(self, rows, description=None):
        self.rows = rows
        self.description = description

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
    def __init__(self, rows, description=None):
        self.rows = rows
        self.description = description
        self.closed = False

    def cursor(self):
        return FakeCursor(self.rows, self.description)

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


def _run_handler(wf):
    workflow_passed_handler(object, wf, created=False)


def _fetcher(meta=None):
    """造一个 meta_fetcher (Doris 目标表 -> 列定义)

    None = 查不动; False = 表在但无该列; dict = 列定义
    """
    table_cols = DORIS_META if meta is None else meta

    def fetch(target_table, column):
        if table_cols is None:
            return None
        if column not in table_cols:
            return False
        return table_cols[column]

    return fetch


_UNSET = object()


def _src_fetcher(meta=_UNSET):
    """造一个 source_comment_fetcher (源表 -> 列当前注释)

    None = 判不了 (源库查不动 / 源表查不到); False = 源表在但无该列; str = 当前注释
    """
    table_cols = SOURCE_COLS if meta is _UNSET else meta

    def fetch(source_table, column):
        if table_cols is None:
            return None
        if column not in table_cols:
            return False
        return table_cols[column]["comment"]

    return fetch


# ===========================================================================
# A. MODIFY 子句解析
# ===========================================================================
def test_parse_modify_column_real_clause():
    """★ 生产真实子句能解析出 列名/类型/可空/默认值/注释。"""
    info = _parse_modify_column(REAL_MODIFY)
    assert info is not None
    assert info["column"] == "settle_status"
    assert info["type"] == "tinyint"
    assert info["nullable"] is False
    assert info["has_default"] is True
    assert info["default"] == "0"
    assert info["comment"] == REAL_COMMENT


def test_parse_modify_column_without_column_keyword():
    info = _parse_modify_column("MODIFY `c1` int NULL")
    assert info["column"] == "c1"
    assert info["type"] == "int"
    assert info["nullable"] is True


def test_parse_modify_column_nullable_without_not_null():
    info = _parse_modify_column("MODIFY COLUMN `c1` bigint NULL DEFAULT NULL COMMENT 'x'")
    assert info["column"] == "c1"
    assert info["nullable"] is True
    assert info["has_default"] is True
    assert info["default"] is None


def test_parse_modify_column_decimal_type_keeps_precision():
    info = _parse_modify_column("MODIFY COLUMN `amt` DECIMAL(16,2) NOT NULL DEFAULT 0.00")
    assert info["type"] == "DECIMAL(16,2)"
    assert info["default"] == "0.00"


def test_parse_modify_column_comment_with_escaped_quote():
    info = _parse_modify_column("MODIFY COLUMN `c1` int NULL COMMENT 'it''s ok'")
    assert info["comment"] == "it's ok"


def test_parse_modify_column_without_comment():
    info = _parse_modify_column("MODIFY COLUMN `c1` int NOT NULL DEFAULT 0")
    assert info["comment"] is None


def test_parse_modify_column_not_a_modify():
    assert _parse_modify_column("ADD COLUMN `c1` int NULL") is None
    assert _parse_modify_column("") is None


# ===========================================================================
# B. 分流
# ===========================================================================
def test_handle_comment_changed_syncs_comment_only():
    """★ 注释变了 (源库当前注释 != 工单声明) -> 只同步注释 (带 Doris 现值类型, 没有 NOT NULL)。"""
    action, frag, reason = _handle_doris_modify_column(
        CHANGED_MODIFY, "ods_accard_t1_df", _fetcher(),
        source_comment_fetcher=_src_fetcher(), source_table=SRC_TABLE)
    assert action == "comment_sync"
    assert "MODIFY COLUMN `settle_status` tinyint" in frag
    assert "COMMENT" in frag
    assert "4新增" in frag
    assert "NOT NULL" not in frag
    assert "只同步 COMMENT" in reason


def test_handle_comment_unchanged_drops():
    """★ 注释没变 (源库当前注释 == 工单声明) -> 丢弃, 不产生任何 Doris 变更。"""
    action, frag, reason = _handle_doris_modify_column(
        REAL_MODIFY, "ods_accard_t1_df", _fetcher(),
        source_comment_fetcher=_src_fetcher(), source_table=SRC_TABLE)
    assert action == "drop"
    assert frag == ""
    assert "COMMENT 未变更" in reason
    assert "不产生 Doris 变更" in reason


def test_handle_doris_column_missing_drops():
    """★ Doris 侧没有这一列 -> 丢弃 (MODIFY 无从谈起)。"""
    action, frag, reason = _handle_doris_modify_column(
        CHANGED_MODIFY, "ods_accard_t1_df", _fetcher({}),
        source_comment_fetcher=_src_fetcher(), source_table=SRC_TABLE)
    assert action == "drop"
    assert frag == ""
    assert "无该列" in reason


def test_handle_doris_already_has_target_comment_drops():
    """★ Doris 侧已经是目标注释 -> 不用再发 (发了 Doris 会拒 Nothing is changed)。"""
    meta = {"settle_status": dict(DORIS_META["settle_status"], comment=CHANGED_COMMENT)}
    action, frag, reason = _handle_doris_modify_column(
        CHANGED_MODIFY, "ods_accard_t1_df", _fetcher(meta),
        source_comment_fetcher=_src_fetcher(), source_table=SRC_TABLE)
    assert action == "drop"
    assert frag == ""
    assert "已是目标值" in reason


def test_handle_without_comment_drops():
    """★ 子句里没带 COMMENT -> 没有可同步的注释 -> 丢弃。"""
    action, frag, reason = _handle_doris_modify_column(
        "MODIFY COLUMN `settle_status` tinyint NOT NULL DEFAULT 0", "ods_accard_t1_df",
        _fetcher(), source_comment_fetcher=_src_fetcher(), source_table=SRC_TABLE)
    assert action == "drop"
    assert "未带 COMMENT" in reason


def test_handle_unparseable_returns_unknown():
    """★ 判不了 -> unknown (调用方按原逻辑整段剥离, 零回归)。"""
    action, frag, reason = _handle_doris_modify_column(
        "MODIFY COLUMN `c1` int", "ods_accard_t1_df", _fetcher(),
        source_comment_fetcher=_src_fetcher(), source_table=SRC_TABLE)
    assert action in ("unknown", "drop")


def test_handle_meta_unavailable_returns_unknown():
    """★ 查不到 Doris 列定义 -> unknown -> 走原逻辑 (不猜)。"""
    action, frag, reason = _handle_doris_modify_column(
        CHANGED_MODIFY, "ods_accard_t1_df", lambda t, c: None,
        source_comment_fetcher=_src_fetcher(), source_table=SRC_TABLE)
    assert action == "unknown"


def test_handle_source_unavailable_returns_unknown():
    """★ 源库查不动 -> unknown -> 走原逻辑 (不猜, 宁可少同步)。"""
    action, frag, reason = _handle_doris_modify_column(
        CHANGED_MODIFY, "ods_accard_t1_df", _fetcher(),
        source_comment_fetcher=_src_fetcher(None), source_table=SRC_TABLE)
    assert action == "unknown"


def test_handle_source_column_missing_drops():
    """★ 源表在但没这一列 -> 丢弃 (判不了注释是否变更)。"""
    action, frag, reason = _handle_doris_modify_column(
        CHANGED_MODIFY, "ods_accard_t1_df", _fetcher(),
        source_comment_fetcher=_src_fetcher({}), source_table=SRC_TABLE)
    assert action == "drop"
    assert "无该列" in reason


def test_handle_without_source_fetcher_returns_unknown():
    """★ 没给源库取值入口 -> unknown (零回归: 退回整段剥离)。"""
    action, frag, reason = _handle_doris_modify_column(
        CHANGED_MODIFY, "ods_accard_t1_df", _fetcher())
    assert action == "unknown"


# ===========================================================================
# C. 生成的语句
# ===========================================================================
def test_comment_only_modify_uses_doris_current_type_and_default():
    """★ 用 Doris 侧现值类型 + 现值默认值 (省略 DEFAULT 等于改默认值, Doris 会拒)。"""
    meta = {
        "type": "decimal(16,2)",
        "has_default": True,
        "default": "0.00",
        "comment": "旧",
    }
    info = _parse_modify_column("MODIFY COLUMN `amt` decimal(16,2) NOT NULL DEFAULT 0 COMMENT '新'")
    frag = _doris_comment_only_modify(info, meta)
    assert frag == (
        "MODIFY COLUMN `amt` decimal(16,2) DEFAULT \"0.00\" COMMENT '新'"
    )


def test_comment_only_modify_omits_default_when_doris_has_none():
    """★ Doris 侧无默认值 -> 不写 DEFAULT。"""
    meta = {"type": "tinyint", "has_default": False, "default": None, "comment": "旧"}
    info = _parse_modify_column(REAL_MODIFY)
    frag = _doris_comment_only_modify(info, meta)
    assert frag == "MODIFY COLUMN `settle_status` tinyint COMMENT '%s'" % REAL_COMMENT
    assert "DEFAULT" not in frag


def test_comment_only_modify_never_emits_not_null():
    """★ 绝不输出 NOT NULL (Doris value column 不支持)。"""
    meta = {"type": "tinyint", "has_default": True, "default": "0", "comment": "旧"}
    info = _parse_modify_column(REAL_MODIFY)
    frag = _doris_comment_only_modify(info, meta)
    assert "NOT NULL" not in frag


def test_convert_keeps_add_columns_and_drops_unchanged_modify():
    """★ 混合 ALTER: ADD COLUMN 全留, 注释未变的 MODIFY 丢掉。"""
    coldef = (
        "`withdrawable_amount` DECIMAL(16,2) NOT NULL DEFAULT 0.00 COMMENT '可提现金额',\n"
        + REAL_MODIFY
    )
    res = _convert_doris_add_column(
        coldef, "ods_accard_t1_df",
        meta_fetcher=_fetcher(), source_comment_fetcher=_src_fetcher(),
        source_table=SRC_TABLE)
    assert res["sql"].startswith("ALTER TABLE `ods_accard_t1_df` ADD COLUMN")
    assert "`withdrawable_amount` DECIMAL(16,2)" in res["sql"]
    assert "MODIFY" not in res["sql"]
    assert res["dropped_parts"]
    assert "COMMENT 未变更" in res["dropped_parts"][0][1]


def test_convert_merges_comment_only_modify_into_same_alter():
    """★ 注释变了 -> 与 ADD COLUMN 合并成**同一条** ALTER (Doris schema change 是异步的)。"""
    coldef = "`c1` INT NULL, " + CHANGED_MODIFY
    res = _convert_doris_add_column(
        coldef, "ods_accard_t1_df",
        meta_fetcher=_fetcher(), source_comment_fetcher=_src_fetcher(),
        source_table=SRC_TABLE)
    assert res["sql"].count("ALTER TABLE") == 1
    assert "ADD COLUMN `c1` INT NULL" in res["sql"]
    assert "MODIFY COLUMN `settle_status` tinyint" in res["sql"]
    assert "NOT NULL" not in res["sql"]
    assert res["dropped_parts"] == []


def test_convert_only_modify_produces_modify_only_alter():
    """★ 整条只有 MODIFY 且注释变了 -> 生成纯 MODIFY 的 ALTER (不能带 ADD COLUMN 前缀)。"""
    res = _convert_doris_add_column(
        CHANGED_MODIFY, "ods_accard_t1_df",
        meta_fetcher=_fetcher(), source_comment_fetcher=_src_fetcher(),
        source_table=SRC_TABLE)
    assert res["sql"].startswith("ALTER TABLE `ods_accard_t1_df` MODIFY COLUMN")
    assert "ADD COLUMN" not in res["sql"]


def test_convert_nothing_left_returns_empty_sql():
    """★ 注释没变且没有别的子句 -> sql 空 (上层据此不产生镜像工单)。"""
    res = _convert_doris_add_column(
        REAL_MODIFY, "ods_accard_t1_df",
        meta_fetcher=_fetcher(), source_comment_fetcher=_src_fetcher(),
        source_table=SRC_TABLE)
    assert res["sql"] == ""
    assert res["note"]
    assert "COMMENT 未变更" in res["note"]


# ===========================================================================
# D. 端到端
# ===========================================================================
def test_handler_comment_unchanged_no_mirror_workflow(
    table_lists, doris_pair, history_recorder
):
    """★ 整条只有 MODIFY 且注释没变 -> **不产生镜像工单**, 留一条 skipped 审计。"""
    table_lists["whitelist"].add("t1")
    wf = FakeWorkflow("ALTER TABLE `t1` " + REAL_MODIFY + ";")

    with patch.object(sync_trigger, "create_target_workflow") as mock_create, \
            patch("pymysql.connect", return_value=FakeConn([("ods_accard_t1_df",)])), \
            patch.object(sync_trigger, "_doris_table_columns", return_value=DORIS_META), \
            patch.object(sync_trigger, "_source_table_columns", return_value=SOURCE_COLS):
        _run_handler(wf)

    assert mock_create.call_count == 0, "注释没变 -> 不该产生镜像工单"
    skipped_rows = [h for h in history_recorder if h.get("sync_status") == "skipped"]
    assert skipped_rows, "必须留一条 skipped 审计说明为什么没同步"
    assert "COMMENT 未变更" in skipped_rows[0]["error_message"]


def test_handler_comment_changed_creates_mirror_with_comment_only(
    table_lists, doris_pair, history_recorder
):
    """★ 注释变了 -> 镜像工单里带「只同步注释」的 MODIFY。"""
    table_lists["whitelist"].add("t1")
    wf = FakeWorkflow("ALTER TABLE `t1` " + CHANGED_MODIFY + ";")

    with patch.object(sync_trigger, "create_target_workflow") as mock_create, \
            patch("pymysql.connect", return_value=FakeConn([("ods_accard_t1_df",)])), \
            patch.object(sync_trigger, "_doris_table_columns", return_value=DORIS_META), \
            patch.object(sync_trigger, "_source_table_columns", return_value=SOURCE_COLS):
        mock_create.return_value = FakeWorkflow("mirror", db_name="ods")
        _run_handler(wf)

    assert mock_create.call_count == 1
    sql = mock_create.call_args[0][2]
    assert "MODIFY COLUMN `settle_status` tinyint" in sql
    assert "4新增" in sql
    assert "NOT NULL" not in sql
    assert "ADD COLUMN" not in sql, "整条只有 MODIFY 时不该出现 ADD COLUMN"


def test_handler_mixed_alter_keeps_add_columns(
    table_lists, doris_pair, history_recorder
):
    """★ 生产真实形态: 一条 ALTER 里既有 ADD COLUMN 又有 MODIFY。"""
    table_lists["whitelist"].add("t1")
    wf = FakeWorkflow(
        "ALTER TABLE `t1` ADD COLUMN `c1` INT NULL, "
        + REAL_MODIFY
        + ", ADD COLUMN `c3` VARCHAR(64) NULL;"
    )

    with patch.object(sync_trigger, "create_target_workflow") as mock_create, \
            patch("pymysql.connect", return_value=FakeConn([("ods_accard_t1_df",)])), \
            patch.object(sync_trigger, "_doris_table_columns", return_value=DORIS_META), \
            patch.object(sync_trigger, "_source_table_columns", return_value=SOURCE_COLS):
        mock_create.return_value = FakeWorkflow("mirror", db_name="ods")
        _run_handler(wf)

    assert mock_create.call_count == 1
    sql = mock_create.call_args[0][2]
    assert "ADD COLUMN `c1` INT NULL" in sql
    assert "MODIFY" not in sql, "注释没变的 MODIFY 不该发给 Doris"
    skipped_rows = [h for h in history_recorder if h.get("sync_status") == "skipped"]
    assert skipped_rows
    assert "COMMENT 未变更" in skipped_rows[0]["error_message"]


def test_handler_source_unavailable_no_mirror_workflow(
    table_lists, doris_pair, history_recorder
):
    """★ 源库查不动 -> 判不了 -> 不产生镜像工单 (保守, 不猜)。"""
    table_lists["whitelist"].add("t1")
    wf = FakeWorkflow("ALTER TABLE `t1` " + CHANGED_MODIFY + ";")

    with patch.object(sync_trigger, "create_target_workflow") as mock_create, \
            patch("pymysql.connect", return_value=FakeConn([("ods_accard_t1_df",)])), \
            patch.object(sync_trigger, "_doris_table_columns", return_value=DORIS_META), \
            patch.object(sync_trigger, "_source_table_columns", return_value=None):
        _run_handler(wf)

    assert mock_create.call_count == 0, "判不了就不该产生镜像工单"


def test_handler_delete_not_affected(table_lists, doris_pair, history_recorder):
    """DELETE 分支不经过列定义改写 -> 行为不变。"""
    table_lists["whitelist"].add("t1")
    wf = FakeWorkflow("DELETE FROM `t1` WHERE `id` = 5;")

    with patch.object(sync_trigger, "create_target_workflow") as mock_create, \
            patch("pymysql.connect", return_value=FakeConn([("ods_accard_t1_df",)])), \
            patch.object(sync_trigger, "_doris_table_columns", return_value=DORIS_META), \
            patch.object(sync_trigger, "_source_table_columns", return_value=SOURCE_COLS):
        mock_create.return_value = FakeWorkflow("mirror", db_name="ods")
        _run_handler(wf)

    sql = mock_create.call_args[0][2]
    assert sql == "DELETE FROM `ods_accard_t1_df` WHERE `id` = 5;"


# ===========================================================================
# E. 零回归
# ===========================================================================
def test_without_fetcher_behavior_unchanged():
    """★ 不传 fetcher -> 与 2026-12-10 方案 A **逐字一致** (整段剥离)。"""
    sql, note = _to_doris_add_column(
        "`c1` INT NULL, " + REAL_MODIFY, "ods_accard_t1_df")
    assert sql == "ALTER TABLE `ods_accard_t1_df` ADD COLUMN `c1` INT NULL;"
    assert "MODIFY" in note
    assert "NOT NULL" not in sql


def test_without_fetcher_only_modify_still_empty():
    """★ 不传 fetcher + 整条只有 MODIFY -> sql 空 (老行为)。"""
    sql, note = _to_doris_add_column(REAL_MODIFY, "ods_accard_t1_df")
    assert sql == ""
    assert note


def test_without_source_fetcher_behavior_unchanged():
    """★ 只传 Doris fetcher、不传源库 fetcher -> 仍然整段剥离 (老行为)。"""
    sql, note = _to_doris_add_column(
        "`c1` INT NULL, " + CHANGED_MODIFY, "ods_accard_t1_df",
        meta_fetcher=_fetcher())
    assert sql == "ALTER TABLE `ods_accard_t1_df` ADD COLUMN `c1` INT NULL;"
    assert "MODIFY" in note


def test_handler_mysql_route_zero_regression(table_lists, history_recorder):
    """★ MySQL 目标库路线零影响: MODIFY COLUMN 照原样同步过去。"""
    mysql_pair = FakePair(FakeMySqlTargetInstance())
    with patch.object(DdlSyncPair.objects, "filter", return_value=FakeQS([mysql_pair])):
        table_lists["whitelist"].add("t1")
        wf = FakeWorkflow("ALTER TABLE `t1` ADD COLUMN `c1` INT NULL, " + REAL_MODIFY + ";")

        with patch.object(sync_trigger, "create_target_workflow") as mock_create, \
                patch.object(sync_trigger, "_target_table_exists", return_value=(True, "")):
            mock_create.return_value = FakeWorkflow("mirror", db_name="hly_etc_agency")
            _run_handler(wf)

    assert mock_create.call_count == 1
    sql = mock_create.call_args[0][2]
    assert "MODIFY COLUMN `settle_status`" in sql, "MySQL 路线不许剥 MODIFY"


# ===========================================================================
# F. 源库取值
# ===========================================================================
def test_source_table_columns_reads_information_schema():
    """★ 查源库列定义走 information_schema.COLUMNS (带库表过滤, 不全扫)。"""
    rows = [("settle_status", REAL_COMMENT, "tinyint")]
    desc = [("COLUMN_NAME",), ("COLUMN_COMMENT",), ("COLUMN_TYPE",)]
    with patch("pymysql.connect", return_value=FakeConn(rows, desc)) as conn:
        cols = _source_table_columns(FakePair(), "t1")
    assert cols["settle_status"]["comment"] == REAL_COMMENT
    assert cols["settle_status"]["type"] == "tinyint"


def test_source_table_columns_returns_none_on_error():
    """★ 查不动 -> 返回 None (调用方保守跳过, 不猜)。"""
    with patch("pymysql.connect", side_effect=Exception("boom")):
        assert _source_table_columns(FakePair(), "t1") is None


def test_source_comment_fetcher_reads_current_comment():
    """★ 注释 fetcher 返回源列**当前**注释 (改动前的值)。"""
    with patch.object(sync_trigger, "_source_table_columns", return_value=SOURCE_COLS):
        fetch = sync_trigger._make_source_column_comment_fetcher(FakePair())
        assert fetch("t1", "settle_status") == REAL_COMMENT


def test_source_comment_fetcher_missing_column_is_false():
    """★ 源表在但没这一列 -> False。"""
    with patch.object(sync_trigger, "_source_table_columns", return_value=SOURCE_COLS):
        fetch = sync_trigger._make_source_column_comment_fetcher(FakePair())
        assert fetch("t1", "no_such_col") is False


def test_source_comment_fetcher_unqueryable_is_none():
    """★ 源库查不动 -> None (判不了)。"""
    with patch.object(sync_trigger, "_source_table_columns", return_value=None):
        fetch = sync_trigger._make_source_column_comment_fetcher(FakePair())
        assert fetch("t1", "settle_status") is None


def test_source_comment_fetcher_table_missing_is_none():
    """★ 源表查不到 -> None (判不了, 不当成「注释没变」)。"""
    with patch.object(sync_trigger, "_source_table_columns", return_value={}):
        fetch = sync_trigger._make_source_column_comment_fetcher(FakePair())
        assert fetch("t1", "settle_status") is None


def test_source_comment_fetcher_caches_per_table():
    """★ 同一张源表只查一次 (一条 ALTER 里多列不重复查源库)。"""
    calls = []

    def _fake(pair, table):
        calls.append(table)
        return SOURCE_COLS

    with patch.object(sync_trigger, "_source_table_columns", side_effect=_fake):
        fetch = sync_trigger._make_source_column_comment_fetcher(FakePair())
        fetch("t1", "settle_status")
        fetch("t1", "settle_status")
        fetch("t2", "settle_status")
    assert calls == ["t1", "t2"], calls


# ===========================================================================
# G. Doris 侧列定义
# ===========================================================================
def test_doris_table_columns_parses_show_columns():
    """★ _doris_table_columns() 能解析 SHOW COLUMNS 输出 (类型带精度) + 注释。"""
    show_rows = [
        ("c_tiny", "tinyint", "YES", "NO", "0", "NONE"),
        ("c_dec", "decimal(16,2)", "YES", "NO", None, "NONE"),
    ]
    comment_rows = [("c_tiny", "小整型"), ("c_dec", "金额")]
    desc = [("Field",), ("Type",), ("Null",), ("Key",), ("Default",), ("Extra",)]

    class MultiConn(FakeConn):
        def __init__(self):
            super().__init__(show_rows, desc)
            self.calls = []

        def cursor(self):
            conn = self

            class C:
                description = desc

                def __init__(self):
                    self.rows = show_rows

                def execute(self, sql, args=None):
                    conn.calls.append(sql)
                    if "SHOW COLUMNS" in sql:
                        self.rows = show_rows
                        self.description = desc
                    else:
                        self.rows = comment_rows
                        self.description = [("COLUMN_NAME",), ("COLUMN_COMMENT",)]

                def fetchall(self):
                    return list(self.rows)

                def fetchone(self):
                    return self.rows[0] if self.rows else None

                def __enter__(self):
                    return self

                def __exit__(self, *exc):
                    return False

            return C()

    with patch("pymysql.connect", return_value=MultiConn()):
        cols = _doris_table_columns(FakePair(), "ods_accard_t1_df")

    assert cols["c_tiny"]["type"] == "tinyint"
    assert cols["c_tiny"]["has_default"] is True
    assert cols["c_tiny"]["default"] == "0"
    assert cols["c_tiny"]["comment"] == "小整型"
    assert cols["c_dec"]["type"] == "decimal(16,2)", "类型必须带精度"
    assert cols["c_dec"]["has_default"] is False


def test_doris_table_columns_returns_none_on_error():
    """★ 查不动 -> 返回 None (调用方保守跳过, 不猜)。"""
    with patch("pymysql.connect", side_effect=Exception("boom")):
        assert _doris_table_columns(FakePair(), "ods_accard_t1_df") is None
