# -*- coding: utf-8 -*-
"""Doris 跨库同步 —— 翻译层剥掉 Doris 侧不支持的列级子句 (MODIFY/CHANGE/DROP/ALTER + ADD INDEX)

关联: docs/changelogs/2026-12-10_ddl-sync-doris-modify-column-strip.md

触发工单: 生产 wf#5233 (Doris 跨库同步镜像工单), 源工单 wf#5226。

根因:
    源工单一条 ALTER 里既有 ADD COLUMN 又有 MODIFY COLUMN,
    翻译层只剥 MySQL 专有的「表选项」, 不剥「列级子句」,
    MODIFY COLUMN 原样发给 Doris -> Doris 拒 (errCode=2, value column 不支持 NOT NULL)
    -> Doris 的 ALTER 是原子的 -> 同一条 ALTER 里的 5 个 ADD COLUMN 一起回滚。

修法 (产品负责人 2026-12-10 拍板方案 A):
    列级子句整段剥掉不发送, 其余 ADD COLUMN 照发;
    被剥掉的子句单独留一条 skipped 审计, 让 DBA 看得到「这表有一段没同步」。

覆盖:
    A. `_doris_unsupported_part()` —— 子句识别 + 防误伤
    B. `_convert_doris_add_column()` —— #5233 原句形态 + 既有行为零回归
    C. `_sync_doris_pair()` 端到端 —— 镜像工单 SQL + skipped 审计
    D. MySQL 目标库路线零回归

全部用 mock, 不依赖真实 MySQL / Doris。
"""
import json
from unittest.mock import patch

import pytest

from common.utils.const import WorkflowStatus
from sql.extensions.ddl_sync.models import DdlSyncHistory, DdlSyncPair, DdlSyncTable
from sql.extensions.ddl_sync.services import sync_trigger
from sql.extensions.ddl_sync.services.sync_trigger import (
    _DORIS_VARCHAR_MAX_LEN,
    _convert_doris_add_column,
    _doris_unsupported_part,
    _to_doris_add_column,
    workflow_passed_handler,
)

pytestmark = pytest.mark.django_db


# 生产 wf#5226 第 3 条 ALTER 的列定义 (Doris 侧原句形态)
WF5226_COLDEF = (
    "`withdrawable_amount` DECIMAL(16,2) NOT NULL DEFAULT 0.00 COMMENT '可提现金额',\n"
    "MODIFY COLUMN `settle_status` tinyint NOT NULL DEFAULT 0 COMMENT '结算状态：0待结算/不可提现',\n"
    "ADD COLUMN `settle_rule` tinyint NULL DEFAULT 0 COMMENT '结算规则：0：次日结算，1：考核结算',\n"
    "ADD COLUMN commission_type INT NOT NULL DEFAULT 0 COMMENT '结算类型：0发卡结算',\n"
    "ADD COLUMN tier_rule_id BIGINT NULL DEFAULT NULL COMMENT '结算规则表ID',\n"
    "ADD COLUMN assess_rule_id  BIGINT NULL DEFAULT NULL COMMENT '考核规则表ID'"
)

# 该条 ALTER 期望在 Doris 侧落地的 5 个新列
WF5226_NEW_COLS = [
    "withdrawable_amount", "settle_rule", "commission_type",
    "tier_rule_id", "assess_rule_id",
]


# ===========================================================================
# 假对象 (跟 tests/test_ddl_sync_doris_varchar_widen.py 同构, 两边各自独立)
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
        self.workflow_name = "modify column strip unit wf"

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


def _run_handler(wf):
    workflow_passed_handler(object, wf, created=False)


# ===========================================================================
# A. 子句识别
# ===========================================================================
def test_unsupported_part_detects_modify():
    assert _doris_unsupported_part(
        "MODIFY COLUMN `settle_status` tinyint NOT NULL DEFAULT 0 COMMENT 'x'"
    ) == "MODIFY"


def test_unsupported_part_detects_modify_without_column_keyword():
    assert _doris_unsupported_part("MODIFY `settle_status` tinyint NOT NULL") == "MODIFY"


def test_unsupported_part_detects_change():
    assert _doris_unsupported_part("CHANGE COLUMN `a` `b` INT NULL") == "CHANGE"


def test_unsupported_part_detects_drop():
    assert _doris_unsupported_part("DROP COLUMN `c1`") == "DROP"
    assert _doris_unsupported_part("DROP INDEX idx_x") == "DROP"


def test_unsupported_part_detects_alter_column():
    assert _doris_unsupported_part("ALTER COLUMN `b` SET DEFAULT 1") == "ALTER"


def test_unsupported_part_detects_add_index():
    assert _doris_unsupported_part(
        "ADD INDEX idx_settle_config_create (`settle_config_id`, `create_time`)"
    ) == "ADD INDEX"
    assert _doris_unsupported_part("ADD UNIQUE KEY uk_x (a)") == "ADD UNIQUE"
    assert _doris_unsupported_part("ADD PRIMARY KEY (id)") == "ADD PRIMARY"
    assert _doris_unsupported_part("ADD CONSTRAINT fk_x FOREIGN KEY (a) REFERENCES b (c)") \
        == "ADD CONSTRAINT"


def test_unsupported_part_keeps_add_column():
    assert _doris_unsupported_part("ADD COLUMN `settle_rule` tinyint NULL DEFAULT 0") == ""


def test_unsupported_part_keeps_plain_column_def():
    assert _doris_unsupported_part(
        "`withdrawable_amount` DECIMAL(16,2) NOT NULL DEFAULT 0.00 COMMENT '可提现金额'"
    ) == ""


def test_unsupported_part_does_not_misjudge_column_named_like_keyword():
    """★ 防误伤: 列名恰好叫 modify/drop/change/key 的列定义不能被当成子句删掉。"""
    assert _doris_unsupported_part("`modify` INT NOT NULL DEFAULT 0") == ""
    assert _doris_unsupported_part("`drop` INT NULL") == ""
    assert _doris_unsupported_part("`change` VARCHAR(10) NULL") == ""
    assert _doris_unsupported_part("`key` INT NULL") == ""
    assert _doris_unsupported_part("`index` INT NULL") == ""


# ===========================================================================
# B. 转换结果
# ===========================================================================
def test_convert_strips_modify_and_keeps_new_columns():
    """★ 正题: #5233 原句形态 -> MODIFY 被剥, 5 个新列全部保留。"""
    result = _convert_doris_add_column(WF5226_COLDEF, "ods_agcy_agency_commission_detail_new_df")
    sql = result["sql"]

    assert "MODIFY" not in sql, "MODIFY COLUMN 绝不能发给 Doris"
    assert "settle_status" not in sql, "被改的那一列不该出现在 ADD COLUMN 里"
    for col in WF5226_NEW_COLS:
        assert col in sql, "新列 %s 必须保留" % col
    assert result["dropped_parts"], "被剥掉的子句要报出来"
    assert result["dropped_parts"][0][1], "被剥掉的子句要带原因"


def test_convert_strips_non_first_add_index():
    """★ 同源缺陷: 多子句 ALTER 里非首段的 ADD INDEX 也要剥 (Doris 建的是 inverted index)。"""
    coldef = (
        "`withdrawable_amount` DECIMAL(16,2) NOT NULL DEFAULT 0.00,\n"
        "ADD COLUMN `settle_rule` tinyint NULL DEFAULT 0,\n"
        "ADD INDEX idx_settle_config_create (`settle_config_id`, `create_time`)"
    )
    result = _convert_doris_add_column(coldef, "ods_x_df")
    sql = result["sql"]

    assert "ADD INDEX" not in sql
    assert "idx_settle_config_create" not in sql
    assert "withdrawable_amount" in sql and "settle_rule" in sql
    assert "inverted index" in result["dropped_parts"][0][1], "原因要说明 inverted index 语义差异"


def test_convert_note_mentions_dropped_parts():
    _r = _convert_doris_add_column(WF5226_COLDEF, "ods_x_df")
    assert "MODIFY" in _r["note"]


def test_convert_keeps_mysql_only_stripping():
    """既有行为零回归: ALGORITHM/LOCK/ENGINE/CHARSET 照剥。"""
    sql, note = _to_doris_add_column(
        "`c1` INT NULL, ALGORITHM=INPLACE, LOCK=NONE", "ods_x_df"
    )
    assert "ALGORITHM" not in sql and "LOCK" not in sql
    assert sql == "ALTER TABLE `ods_x_df` ADD COLUMN `c1` INT NULL;"
    assert "ALGORITHM" in note


def test_convert_keeps_first_stripping():
    """既有行为零回归: FIRST 照剥。"""
    sql, note = _to_doris_add_column("`c1` INT NULL FIRST", "ods_x_df")
    assert "FIRST" not in sql
    assert sql == "ALTER TABLE `ods_x_df` ADD COLUMN `c1` INT NULL;"


def test_convert_keeps_varchar_widening():
    """既有行为零回归: varchar(64) 仍放大成 varchar(65533)。"""
    sql, note = _to_doris_add_column("`c1` VARCHAR(64) NULL", "ods_x_df")
    assert "VARCHAR(65533)" in sql
    assert "65533" in note


def test_convert_keeps_comment_after_default():
    """既有行为零回归: COMMENT / AFTER / NOT NULL / DEFAULT 必须保留。"""
    sql, _ = _to_doris_add_column(
        "`c1` INT NOT NULL DEFAULT 0 COMMENT '备注' AFTER `c0`", "ods_x_df"
    )
    assert "COMMENT '备注'" in sql
    assert "AFTER `c0`" in sql
    assert "NOT NULL" in sql
    assert "DEFAULT 0" in sql


def test_convert_plain_add_column_unchanged():
    sql, note = _to_doris_add_column("`c1` INT NULL", "ods_x_df")
    assert sql == "ALTER TABLE `ods_x_df` ADD COLUMN `c1` INT NULL;"
    assert note == ""


def test_convert_all_mysql_only_fails():
    sql, note = _to_doris_add_column("ENGINE=InnoDB", "ods_x_df")
    assert sql == ""
    assert note


def test_convert_statement_level_only_modify_now_routed_to_column_level():
    """★ 2026-12-14 行为变更: 整条只有 MODIFY COLUMN 的 ALTER 不再在语句级一刀切跳过,
    而是进到**列级分流** —— 注释变了就只同步注释, 没变就整条丢弃 (不产生 Doris 变更)。

    关联: docs/changelogs/2026-12-14_ddl-sync-doris-modify-comment-only.md
    (2026-12-10 的方案 A 把它当「不支持的语句」整条跳过 -> 注释的变更一起丢了)
    """
    stmts = sync_trigger._extract_doris_statements(
        "ALTER TABLE `t1` MODIFY COLUMN `c1` INT NOT NULL;"
    )
    assert len(stmts) == 1
    assert stmts[0]["supported"] is True, "现在要进到列级分流, 由分流决定"
    assert stmts[0]["kind"] == "add_column"
    assert stmts[0]["table"] == "t1"
    assert "MODIFY COLUMN `c1` INT NOT NULL" in stmts[0]["coldef"]


# ===========================================================================
# C. _sync_doris_pair 端到端
# ===========================================================================
def test_handler_doris_modify_column_stripped(
    table_lists, doris_pair, history_recorder
):
    """★ 正题: Doris 目标库对 + 带 MODIFY 的 ALTER -> 镜像工单 SQL 里没有 MODIFY。"""
    table_lists["whitelist"].add("t1")
    wf = FakeWorkflow(
        "ALTER TABLE `t1` ADD COLUMN `c1` INT NULL, "
        "MODIFY COLUMN `c2` tinyint NOT NULL DEFAULT 0 COMMENT 'x', "
        "ADD COLUMN `c3` VARCHAR(64) NULL;"
    )

    with patch.object(sync_trigger, "create_target_workflow") as mock_create, \
            patch("pymysql.connect", return_value=FakeConn([("ods_accard_t1_df",)])):
        mock_create.return_value = FakeWorkflow("mirror", db_name="ods")
        _run_handler(wf)

    assert mock_create.call_count == 1
    sql = mock_create.call_args[0][2]
    assert "MODIFY" not in sql, "MODIFY 不能发给 Doris"
    assert "`c1` INT NULL" in sql
    assert "ADD COLUMN `c3`" in sql, "MODIFY 后面的 ADD COLUMN 段要保留"
    # CUSTOM-MODIFIED: 2026-12-15 @ mavis
    # 关联: docs/changelogs/2026-12-15_ddl-sync-doris-add-column-duplicated.md
    # 原断言是 "`c3` VARCHAR(64) NULL" —— 那时多子句 ALTER 里第 2 段起的
    # "ADD COLUMN" 前缀重复, 导致 varchar 放大规则 (2026-11-27) 匹配不上
    # (放大正则要求段首是列名, 那时段首是 "ADD"), 属于当时已知的**既有边界**。
    # 2026-12-15 片段归一化后, 段首统一是列名 -> 放大规则照常生效,
    # 与 2026-11-27 「源工单新增的 varchar 列统一落 varchar(65533)」的决策一致
    # (Doris 的 VARCHAR 长度是字节数, MySQL 是字符数, 不放大有截断风险)。
    assert "`c3` VARCHAR(%d) NULL" % _DORIS_VARCHAR_MAX_LEN in sql
    assert "VARCHAR(64)" not in sql


def test_handler_records_skipped_audit_for_dropped_parts(
    table_lists, doris_pair, history_recorder
):
    """★ 被剥掉的子句要单独留一条 skipped 审计 (DBA 得看得到「这表有一段没同步」)。"""
    table_lists["whitelist"].add("t1")
    wf = FakeWorkflow(
        "ALTER TABLE `t1` ADD COLUMN `c1` INT NULL, "
        "MODIFY COLUMN `c2` tinyint NOT NULL DEFAULT 0 COMMENT 'x';"
    )

    with patch.object(sync_trigger, "create_target_workflow") as mock_create, \
            patch("pymysql.connect", return_value=FakeConn([("ods_accard_t1_df",)])):
        mock_create.return_value = FakeWorkflow("mirror", db_name="ods")
        _run_handler(wf)

    skipped_rows = [h for h in history_recorder if h.get("sync_status") == "skipped"]
    assert skipped_rows, "被剥掉的子句必须留一条 skipped 审计"
    reason = skipped_rows[0]["error_message"]
    assert "未同步到 Doris" in reason
    assert "MODIFY" in reason
    assert "其余子句已同步" in reason


def test_handler_no_skipped_audit_when_nothing_dropped(
    table_lists, doris_pair, history_recorder
):
    """没有子句被剥时, 不许多写 skipped 审计 (别造噪音)。"""
    table_lists["whitelist"].add("t1")
    wf = FakeWorkflow("ALTER TABLE `t1` ADD COLUMN `c1` INT NULL;")

    with patch.object(sync_trigger, "create_target_workflow") as mock_create, \
            patch("pymysql.connect", return_value=FakeConn([("ods_accard_t1_df",)])):
        mock_create.return_value = FakeWorkflow("mirror", db_name="ods")
        _run_handler(wf)

    skipped_rows = [h for h in history_recorder if h.get("sync_status") == "skipped"]
    assert not skipped_rows, "没剥东西就不该写 skipped 审计"


def test_handler_delete_not_affected(table_lists, doris_pair, history_recorder):
    """DELETE 分支不经过列定义改写 -> 行为不变。"""
    table_lists["whitelist"].add("t1")
    wf = FakeWorkflow("DELETE FROM `t1` WHERE `id` = 5;")

    with patch.object(sync_trigger, "create_target_workflow") as mock_create, \
            patch("pymysql.connect", return_value=FakeConn([("ods_accard_t1_df",)])):
        mock_create.return_value = FakeWorkflow("mirror", db_name="ods")
        _run_handler(wf)

    sql = mock_create.call_args[0][2]
    assert sql == "DELETE FROM `ods_accard_t1_df` WHERE `id` = 5;"


# ===========================================================================
# D. MySQL 目标库路线零回归
# ===========================================================================
def test_handler_mysql_route_zero_regression(table_lists, history_recorder):
    """★ MySQL 目标库对的老行为一点不变: MODIFY COLUMN 照原样同步过去。"""
    mysql_pair = FakePair(FakeMySqlTargetInstance())
    with patch.object(DdlSyncPair.objects, "filter", return_value=FakeQS([mysql_pair])):
        table_lists["whitelist"].add("t1")
        wf = FakeWorkflow(
            "ALTER TABLE `t1` ADD COLUMN `c1` INT NULL, "
            "MODIFY COLUMN `c2` tinyint NOT NULL DEFAULT 0 COMMENT 'x';"
        )

        with patch.object(sync_trigger, "create_target_workflow") as mock_create, \
                patch.object(sync_trigger, "_target_table_exists", return_value=(True, "")):
            mock_create.return_value = FakeWorkflow("mirror", db_name="hly_accesscard")
            _run_handler(wf)

    assert mock_create.call_count == 1, "MySQL 路线照样要生成镜像工单"
    sql = mock_create.call_args[0][2]
    assert "MODIFY COLUMN `c2`" in sql, "MySQL 路线不许剥 MODIFY"
    assert "ADD COLUMN `c1`" in sql
