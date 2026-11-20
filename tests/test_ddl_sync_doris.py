# -*- coding: utf-8 -*-
"""DDL 跨库同步 · Doris 目标库支持 回归测试

关联: docs/designs/2026-11-20_doris-sync-design.md

覆盖五块:
1. `_extract_doris_statements()` —— 语句识别 (ADD COLUMN / DELETE 放行, 其它跳过)
2. `_to_doris_add_column()` / `_to_doris_delete()` —— MySQL → Doris 语法转换
3. `_doris_target_candidates()` —— 源表 → Doris 表名映射 (规则 + 表级覆盖)
4. `_doris_existing_tables()` —— 目标表存在性 (存在 / 不存在 / 查不动)
5. `workflow_passed_handler` 端到端 (Doris 分支) + MySQL 分支零回归

全部用 mock, 不依赖真实 MySQL / Doris。
"""
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from common.utils.const import WorkflowStatus
from sql.extensions.ddl_sync.models import DdlSyncHistory, DdlSyncPair, DdlSyncTable
from sql.extensions.ddl_sync.services import sync_trigger
from sql.extensions.ddl_sync.services.sync_trigger import (
    _doris_existing_tables,
    _doris_target_candidates,
    _extract_doris_statements,
    _is_doris_pair,
    _to_doris_add_column,
    _to_doris_delete,
    workflow_passed_handler,
)
from sql.utils.workflow_audit import AuditException

# create_target_workflow 带 @transaction.atomic -> 需要 DB 连接
pytestmark = pytest.mark.django_db

# ===========================================================================
# 假对象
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
    """Doris 目标实例 (db_type=doris)。"""

    host = "127.0.0.1"
    port = 9030
    db_type = "doris"

    def get_username_password(self):
        return "u", "p"


class FakeMySqlTargetInstance:
    """MySQL 目标实例 (老路径, 没有 db_type 字段的替身也走这条)。"""

    host = "127.0.0.1"
    port = 3306
    db_type = "mysql"

    def get_username_password(self):
        return "u", "p"


class FakeGroup:
    """镜像工单审批组 (D22: 库对必须配, 否则 create_target_workflow 直接抛错)。"""

    group_id = 25
    group_name = "fake target group"


class FakePair:
    def __init__(self, target_instance=None, prefix="accard", suffixes="df,di"):
        self.id = 99
        self.name = "fake doris pair"
        self.source_db = "hly_accesscard"
        self.target_db = "ods"
        self.target_group = FakeGroup()
        self.source_instance = object()
        self.target_instance = target_instance if target_instance is not None else FakeTargetInstance()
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
        self.workflow_name = "doris sync unit wf"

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
    """控制 DdlSyncTable 清单 (白/黑名单 + 表级覆盖)。

    ★ 三种查询形态都要能接住 (跟 bug49 的 fixture 同一个坑):
      - filter(pair=, table_name=, sync_type=)  -> 名单判定
      - filter(pair=, table_name=)               -> 表级覆盖查询
    """
    lists = {"whitelist": set(), "blacklist": set(), "override": {}}
    real_filter = DdlSyncTable.objects.filter

    def _filter(*args, **kwargs):
        st = kwargs.get("sync_type")
        tn = kwargs.get("table_name")
        if st in ("whitelist", "blacklist"):
            return FakeQS([tn] if tn in lists[st] else [])
        if "target_table_name" not in kwargs and st is None:
            # 表级覆盖查询 (没有 sync_type)
            return FakeQS([lists["override"][tn]] if tn in lists["override"] else [])
        return real_filter(*args, **kwargs)

    with patch.object(DdlSyncTable.objects, "filter", side_effect=_filter):
        yield lists


@pytest.fixture
def doris_pair():
    """patch DdlSyncPair.objects.filter -> 返回单个 Doris 库对"""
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
# 1. 语句识别
# ===========================================================================
def test_extract_add_column_basic():
    stmts = _extract_doris_statements("ALTER TABLE `t1` ADD COLUMN `c1` INT NULL;")
    assert len(stmts) == 1
    s = stmts[0]
    assert s["kind"] == "add_column"
    assert s["supported"] is True
    assert s["table"] == "t1"
    assert s["coldef"] == "`c1` INT NULL"


def test_extract_add_column_with_comment_and_after():
    stmts = _extract_doris_statements(
        "ALTER TABLE t1 ADD COLUMN c2 INT NOT NULL DEFAULT 0 COMMENT '备注' AFTER c1;"
    )
    s = stmts[0]
    assert s["supported"] is True
    assert s["kind"] == "add_column"
    assert "COMMENT" in s["coldef"] and "AFTER" in s["coldef"]


def test_extract_add_column_without_column_keyword():
    """Doris 必须写 ADD COLUMN (不带 COLUMN 关键字是语法错) —— 识别时不能漏。"""
    stmts = _extract_doris_statements("ALTER TABLE t1 ADD c3 INT;")
    assert stmts[0]["supported"] is True
    assert stmts[0]["kind"] == "add_column"


def test_extract_add_index_is_skipped():
    """ADD INDEX -> Doris 建的是 inverted index, 语义不同, 跳过。"""
    stmts = _extract_doris_statements("ALTER TABLE t1 ADD INDEX idx_c1 (c1);")
    s = stmts[0]
    assert s["supported"] is False
    assert "inverted index" in s["reason"]


def test_extract_create_index_is_skipped():
    stmts = _extract_doris_statements("CREATE INDEX idx_c1 ON t1 (c1);")
    assert stmts[0]["supported"] is False
    assert "inverted index" in stmts[0]["reason"]


def test_extract_other_alter_is_skipped():
    stmts = _extract_doris_statements("ALTER TABLE t1 DROP COLUMN c1;")
    assert stmts[0]["supported"] is False
    assert "只同步 ADD COLUMN 与 DELETE" in stmts[0]["reason"]


def test_extract_delete_basic():
    stmts = _extract_doris_statements("DELETE FROM `t1` WHERE `id` = 5;")
    s = stmts[0]
    assert s["kind"] == "delete"
    assert s["supported"] is True
    assert s["table"] == "t1"
    assert "WHERE" in s["rest"]


def test_extract_delete_with_limit_is_supported_for_now():
    """带 LIMIT 的 DELETE 先识别, 转换时才剥离 (记录转换说明)。"""
    stmts = _extract_doris_statements("DELETE FROM t1 WHERE id = 5 LIMIT 1;")
    assert stmts[0]["supported"] is True
    assert "LIMIT" in stmts[0]["rest"]


def test_extract_delete_order_by_is_skipped():
    """Doris 的 DELETE 不支持 ORDER BY —— 删的行没法跟源库对齐, 跳过。"""
    stmts = _extract_doris_statements("DELETE FROM t1 ORDER BY id LIMIT 1;")
    assert stmts[0]["supported"] is False
    assert "ORDER BY" in stmts[0]["reason"]


def test_extract_multi_table_delete_is_skipped():
    stmts = _extract_doris_statements("DELETE t1, t2 FROM t1 JOIN t2 ON t1.id = t2.id;")
    assert stmts[0]["supported"] is False
    assert "多表 DELETE" in stmts[0]["reason"]


def test_extract_delete_using_is_skipped():
    stmts = _extract_doris_statements("DELETE FROM t1 USING t1 JOIN t2 ON t1.id = t2.id;")
    assert stmts[0]["supported"] is False
    assert "多表 DELETE" in stmts[0]["reason"]


def test_extract_update_is_skipped():
    stmts = _extract_doris_statements("UPDATE t1 SET a = 1 WHERE id = 2;")
    assert stmts[0]["supported"] is False


def test_extract_skips_comments_and_use():
    """清洗规则跟 _extract_all_alters 一致 (use / -- / ## / 空行)。"""
    sql = (
        "use hly_accesscard;\n"
        "-- 这是注释\n"
        "## 这也是注释\n"
        "\n"
        "ALTER TABLE t1 ADD COLUMN c1 INT NULL;"
    )
    stmts = _extract_doris_statements(sql)
    assert len(stmts) == 1
    assert stmts[0]["kind"] == "add_column"


def test_extract_multiple_statements():
    stmts = _extract_doris_statements(
        "ALTER TABLE t1 ADD COLUMN c1 INT;\nDELETE FROM t2 WHERE id = 1;"
    )
    kinds = [s["kind"] for s in stmts]
    assert kinds == ["add_column", "delete"]


# ===========================================================================
# 2. 语法转换
# ===========================================================================
def test_to_doris_add_column_basic():
    sql, note = _to_doris_add_column("`c1` INT NULL", "ods_accard_t1_df")
    assert sql == "ALTER TABLE `ods_accard_t1_df` ADD COLUMN `c1` INT NULL;"
    assert note == ""


def test_to_doris_add_column_strips_algorithm_and_lock():
    """ALGORITHM / LOCK 是 MySQL 专有, Doris 语法错 -> 剥掉。"""
    sql, note = _to_doris_add_column(
        "`c1` INT NULL, ALGORITHM=INPLACE, LOCK=NONE", "ods_x_df"
    )
    assert "ALGORITHM" not in sql and "LOCK" not in sql
    assert sql == "ALTER TABLE `ods_x_df` ADD COLUMN `c1` INT NULL;"
    assert "ALGORITHM" in note


def test_to_doris_add_column_strips_engine_and_row_format():
    sql, _ = _to_doris_add_column(
        "`c1` INT NULL, ENGINE=InnoDB, ROW_FORMAT=DYNAMIC", "ods_x_df"
    )
    assert "ENGINE" not in sql and "ROW_FORMAT" not in sql


def test_to_doris_add_column_strips_charset():
    sql, _ = _to_doris_add_column("`c1` INT NULL, DEFAULT CHARSET=utf8mb4", "ods_x_df")
    assert "CHARSET" not in sql and "utf8mb4" not in sql


def test_to_doris_add_column_strips_first():
    """Doris 不支持加到第一列 (Can't add value column as First column) -> 剥掉。"""
    sql, note = _to_doris_add_column("`c1` INT NULL FIRST", "ods_x_df")
    assert "FIRST" not in sql
    assert sql == "ALTER TABLE `ods_x_df` ADD COLUMN `c1` INT NULL;"
    assert "FIRST" in note


def test_to_doris_add_column_keeps_comment_after_default():
    """COMMENT / AFTER / NOT NULL / DEFAULT 必须保留。"""
    sql, _ = _to_doris_add_column(
        "`c1` INT NOT NULL DEFAULT 0 COMMENT '备注' AFTER `c0`", "ods_x_df"
    )
    assert "COMMENT '备注'" in sql
    assert "AFTER `c0`" in sql
    assert "NOT NULL" in sql
    assert "DEFAULT 0" in sql


def test_to_doris_add_column_keeps_decimal_comma():
    """DECIMAL(10,2) 里的逗号不能被当成顶层分隔符。"""
    sql, _ = _to_doris_add_column("`amt` DECIMAL(10,2) NULL", "ods_x_df")
    assert "DECIMAL(10,2)" in sql


def test_to_doris_add_column_all_mysql_only_fails():
    sql, note = _to_doris_add_column("ENGINE=InnoDB", "ods_x_df")
    assert sql == ""
    assert note


def test_to_doris_delete_basic():
    sql, note = _to_doris_delete("WHERE `id` = 5", "ods_accard_t1_df")
    assert sql == "DELETE FROM `ods_accard_t1_df` WHERE `id` = 5;"
    assert note == ""


def test_to_doris_delete_strips_limit():
    """LIMIT 必须剥: 两边都是「任意 N 行」, 命中的行可能不同。"""
    sql, note = _to_doris_delete("WHERE `id` >= 2 LIMIT 1", "ods_x_df")
    assert "LIMIT" not in sql
    assert sql == "DELETE FROM `ods_x_df` WHERE `id` >= 2;"
    assert "LIMIT" in note


def test_to_doris_delete_without_where():
    sql, _ = _to_doris_delete("", "ods_x_df")
    assert sql == "DELETE FROM `ods_x_df`;"


# ===========================================================================
# 3. 表名映射
# ===========================================================================
def test_is_doris_pair():
    assert _is_doris_pair(FakePair()) is True
    assert _is_doris_pair(FakePair(FakeMySqlTargetInstance())) is False

    class NoDbType:
        host = "h"
        port = 3306

    assert _is_doris_pair(FakePair(NoDbType())) is False


def test_target_candidates_by_rule():
    cands, reason = _doris_target_candidates(FakePair(), "accesscard_account")
    assert cands == [
        "ods_accard_accesscard_account_df",
        "ods_accard_accesscard_account_di",
    ]
    assert reason == ""


def test_target_candidates_custom_suffixes():
    cands, _ = _doris_target_candidates(
        FakePair(suffixes="df"), "accesscard_account"
    )
    assert cands == ["ods_accard_accesscard_account_df"]


def test_target_candidates_table_override_wins(table_lists):
    """表级覆盖优先于规则。"""
    table_lists["override"]["accesscard_account"] = "ods_custom_manual_name"
    cands, _ = _doris_target_candidates(FakePair(), "accesscard_account")
    assert cands == ["ods_custom_manual_name"]


def test_target_candidates_without_prefix():
    cands, reason = _doris_target_candidates(FakePair(prefix=""), "t1")
    assert cands == []
    assert "简称" in reason


def test_existing_tables_filters_existing():
    with patch("pymysql.connect", return_value=FakeConn([("ods_accard_t1_df",)])):
        found, reason = _doris_existing_tables(
            FakePair(), ["ods_accard_t1_df", "ods_accard_t1_di"]
        )
    assert found == ["ods_accard_t1_df"]
    assert reason == ""


def test_existing_tables_none_found():
    """目标表不存在是常态 (源表覆盖率只有 20%) -> 返回空, 不是报错。"""
    with patch("pymysql.connect", return_value=FakeConn([])):
        found, reason = _doris_existing_tables(FakePair(), ["ods_accard_t1_df"])
    assert found == []
    assert reason == ""


def test_existing_tables_query_failed():
    with patch("pymysql.connect", side_effect=OSError("boom")):
        found, reason = _doris_existing_tables(FakePair(), ["ods_accard_t1_df"])
    assert found == []
    assert "失败" in reason


# ===========================================================================
# 4. handler 端到端 (Doris 分支)
# ===========================================================================
def _run_handler(wf):
    workflow_passed_handler(object, wf, created=False)


def test_handler_doris_add_column_creates_mirror(
    table_lists, doris_pair, history_recorder
):
    """★ 正题: ADD COLUMN 白名单内 + Doris 有对应表 -> 生成镜像工单, SQL 用 Doris 表名。"""
    table_lists["whitelist"].add("t1")
    wf = FakeWorkflow("ALTER TABLE `t1` ADD COLUMN `c1` INT NULL;")

    with patch.object(sync_trigger, "create_target_workflow") as mock_create, \
            patch("pymysql.connect", return_value=FakeConn([("ods_accard_t1_df",)])):
        mock_create.return_value = FakeWorkflow("mirror", db_name="ods")
        _run_handler(wf)

    assert mock_create.call_count == 1, "Doris 目标必须生成镜像工单"
    sql = mock_create.call_args[0][2]
    assert "ods_accard_t1_df" in sql, "镜像 SQL 必须用 Doris 表名"
    assert "ALTER TABLE `ods_accard_t1_df` ADD COLUMN `c1` INT NULL;" in sql
    statuses = [h["sync_status"] for h in history_recorder]
    assert "syncing" in statuses


def test_handler_doris_delete_creates_mirror(
    table_lists, doris_pair, history_recorder
):
    """★ DELETE 工单: 老代码完全不认识 DELETE (只认 ALTER) -> 这里必须能生成镜像工单。"""
    table_lists["whitelist"].add("t1")
    wf = FakeWorkflow("DELETE FROM `t1` WHERE `id` = 5;")

    with patch.object(sync_trigger, "create_target_workflow") as mock_create, \
            patch("pymysql.connect", return_value=FakeConn([("ods_accard_t1_df",)])):
        mock_create.return_value = FakeWorkflow("mirror", db_name="ods")
        _run_handler(wf)

    assert mock_create.call_count == 1, "DELETE 工单必须能同步到 Doris"
    sql = mock_create.call_args[0][2]
    assert "DELETE FROM `ods_accard_t1_df` WHERE `id` = 5;" in sql
    assert "syncing" in [h["sync_status"] for h in history_recorder]


def test_handler_doris_skips_table_outside_whitelist(
    table_lists, doris_pair, history_recorder
):
    table_lists["whitelist"].add("t_ok")
    wf = FakeWorkflow("ALTER TABLE `t_other` ADD COLUMN `c1` INT NULL;")

    with patch.object(sync_trigger, "create_target_workflow") as mock_create, \
            patch("pymysql.connect", return_value=FakeConn([("ods_accard_t_other_df",)])):
        _run_handler(wf)

    assert mock_create.call_count == 0
    assert len(history_recorder) == 1
    assert history_recorder[0]["sync_status"] == "skipped"


def test_handler_doris_skips_when_doris_has_no_such_table(
    table_lists, doris_pair, history_recorder
):
    """★ Doris 无对应表 -> skipped + 明确原因 (不是报错, 这是常态)。"""
    table_lists["whitelist"].add("t1")
    wf = FakeWorkflow("ALTER TABLE `t1` ADD COLUMN `c1` INT NULL;")

    with patch.object(sync_trigger, "create_target_workflow") as mock_create, \
            patch("pymysql.connect", return_value=FakeConn([])):
        _run_handler(wf)

    assert mock_create.call_count == 0
    assert history_recorder[0]["sync_status"] == "skipped"
    assert "无对应表" in history_recorder[0]["error_message"]


def test_handler_doris_skips_unsupported_statement(
    table_lists, doris_pair, history_recorder
):
    """CREATE INDEX -> skipped, 原因写明 inverted index 语义不同。"""
    table_lists["whitelist"].add("t1")
    wf = FakeWorkflow("CREATE INDEX idx_c1 ON `t1` (`c1`);")

    with patch.object(sync_trigger, "create_target_workflow") as mock_create, \
            patch("pymysql.connect", return_value=FakeConn([("ods_accard_t1_df",)])):
        _run_handler(wf)

    assert mock_create.call_count == 0
    assert history_recorder[0]["sync_status"] == "skipped"
    assert "inverted index" in history_recorder[0]["error_message"]


def test_handler_doris_converts_mysql_only_clauses(
    table_lists, doris_pair, history_recorder
):
    """源工单带 ALGORITHM/LOCK -> 转换后剥掉, Doris 才吃得下。"""
    table_lists["whitelist"].add("t1")
    wf = FakeWorkflow(
        "ALTER TABLE `t1` ADD COLUMN `c1` INT NULL, ALGORITHM=INPLACE, LOCK=NONE;"
    )

    with patch.object(sync_trigger, "create_target_workflow") as mock_create, \
            patch("pymysql.connect", return_value=FakeConn([("ods_accard_t1_df",)])):
        mock_create.return_value = FakeWorkflow("mirror", db_name="ods")
        _run_handler(wf)

    assert mock_create.call_count == 1
    sql = mock_create.call_args[0][2]
    assert "ALGORITHM" not in sql and "LOCK" not in sql
    assert "ALTER TABLE `ods_accard_t1_df` ADD COLUMN `c1` INT NULL;" in sql


def test_handler_doris_delete_strips_limit(
    table_lists, doris_pair, history_recorder
):
    table_lists["whitelist"].add("t1")
    wf = FakeWorkflow("DELETE FROM `t1` WHERE `id` >= 2 LIMIT 1;")

    with patch.object(sync_trigger, "create_target_workflow") as mock_create, \
            patch("pymysql.connect", return_value=FakeConn([("ods_accard_t1_df",)])):
        mock_create.return_value = FakeWorkflow("mirror", db_name="ods")
        _run_handler(wf)

    assert mock_create.call_count == 1
    sql = mock_create.call_args[0][2]
    assert "LIMIT" not in sql


def test_handler_doris_no_prefix_configured(
    table_lists, doris_pair, history_recorder
):
    """库对没配库简称 -> 推不出 Doris 表名 -> skipped + 明确原因。"""
    doris_pair.target_table_prefix = ""
    table_lists["whitelist"].add("t1")
    wf = FakeWorkflow("ALTER TABLE `t1` ADD COLUMN `c1` INT NULL;")

    with patch.object(sync_trigger, "create_target_workflow") as mock_create, \
            patch("pymysql.connect", return_value=FakeConn([("ods_accard_t1_df",)])):
        _run_handler(wf)

    assert mock_create.call_count == 0
    assert history_recorder[0]["sync_status"] == "skipped"
    assert "简称" in history_recorder[0]["error_message"]


# ===========================================================================
# 5. 镜像工单: Doris 目标强制禁用 gh-ost
# ===========================================================================
def _make_source_workflow(enable_gh_ost=True):
    wf = FakeWorkflow("ALTER TABLE t1 ADD COLUMN c1 INT;")
    wf.enable_gh_ost = enable_gh_ost
    wf.gh_ost_mode = "smart"
    wf.syntax_type = 1
    wf.is_backup = False
    wf.engineer = "rd"
    wf.engineer_display = "RD"
    return wf


def _run_create_target_workflow(src_wf, pair):
    """跑 create_target_workflow, 返回传给 SqlWorkflow.objects.create 的 kwargs。"""
    created = {}

    def _create(**kwargs):
        created.update(kwargs)
        return SimpleNamespace(id=777, **kwargs)

    with patch.object(sync_trigger.SqlWorkflow, "objects") as mock_objs, \
            patch.object(sync_trigger.SqlWorkflowContent, "objects") as mock_content, \
            patch.object(sync_trigger, "get_auditor") as mock_auditor:
        mock_objs.create.side_effect = _create
        mock_content.create.side_effect = lambda **kw: SimpleNamespace(**kw)
        mock_auditor.return_value.create_audit.side_effect = AuditException("no setting")
        sync_trigger.create_target_workflow(
            src_wf, pair, "ALTER TABLE `x` ADD COLUMN c INT;"
        )
    return created


def test_create_target_workflow_disables_ghost_for_doris():
    """★ gh-ost 是 MySQL 专用, Doris 上跑必炸 -> 镜像工单一律 enable_gh_ost=False。"""
    created = _run_create_target_workflow(_make_source_workflow(True), FakePair())
    assert created["enable_gh_ost"] is False, "Doris 目标必须禁用 gh-ost"
    assert created["db_name"] == "ods"


def test_create_target_workflow_keeps_ghost_for_mysql():
    """MySQL 目标的老行为不变: 镜像工单继承源工单 enable_gh_ost。"""
    created = _run_create_target_workflow(
        _make_source_workflow(True), FakePair(FakeMySqlTargetInstance())
    )
    assert created["enable_gh_ost"] is True, "MySQL 目标的老行为不能变"
