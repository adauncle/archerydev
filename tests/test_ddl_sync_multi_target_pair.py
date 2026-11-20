# -*- coding: utf-8 -*-
"""DdlSyncPair 唯一键改到「配对名」—— 同一个业务库可挂多条路线

关联: docs/changelogs/2026-11-20_doris-sync-multi-target-pair.md

覆盖两块:
A. 模型层 (真实 DB)
   - 同一个 (业务库实例, 业务库名) 可以挂多个不同目标 —— 这正是两条路线的地基
   - 「配对名」全局唯一
   - 完全重复的一对 (源+目标全同) 被 clean() 挡住 (防止同一条 DDL 执行两遍)
   - 编辑自己时 clean() 不误报
B. handler 层 (mock)
   - 一个源工单 -> 两条路线各产出一个镜像工单
   - 两条路线的语句范围不串味: MySQL 路线收全部 ALTER, Doris 路线只收 ADD COLUMN/DELETE
"""
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from common.utils.const import WorkflowStatus
from sql.extensions.ddl_sync.models import DdlSyncHistory, DdlSyncPair, DdlSyncTable
from sql.extensions.ddl_sync.services import sync_trigger
from sql.extensions.ddl_sync.services.sync_trigger import workflow_passed_handler
from sql.models import Instance, ResourceGroup, Users

pytestmark = pytest.mark.django_db


# ===========================================================================
# A. 模型层
# ===========================================================================
@pytest.fixture
def mysql_inst():
    return Instance.objects.create(
        instance_name="mt_src_mysql", type="master", db_type="mysql",
        host="127.0.0.1", port=3306, user="u", password="p",
    )


@pytest.fixture
def mysql_target_inst():
    return Instance.objects.create(
        instance_name="mt_tgt_mysql", type="master", db_type="mysql",
        host="127.0.0.2", port=3306, user="u", password="p",
    )


@pytest.fixture
def doris_target_inst():
    return Instance.objects.create(
        instance_name="mt_tgt_doris", type="master", db_type="doris",
        host="127.0.0.3", port=9030, user="u", password="p",
    )


@pytest.fixture
def group():
    return ResourceGroup.objects.create(group_name="mt_group")


@pytest.fixture
def user():
    return Users.objects.create(username="mt_user", display="mt")


def _mk_pair(name, src_inst, src_db, tgt_inst, tgt_db, group, user, **kw):
    return DdlSyncPair.objects.create(
        name=name,
        source_instance=src_inst,
        source_db=src_db,
        target_instance=tgt_inst,
        target_db=tgt_db,
        target_group=group,
        created_by=user,
        **kw
    )


def test_same_source_can_have_two_different_targets(
    mysql_inst, mysql_target_inst, doris_target_inst, group, user
):
    """★ 正题: 同一个业务库 + 两个不同目标 -> 两条库对并存。

    老 unique_together=(source_instance, source_db) 下第二条直接 IntegrityError,
    报「含 业务库实例 和 业务库名 的 DDL 跨库同步库对 已经存在」。
    """
    p1 = _mk_pair("hly_accesscard", mysql_inst, "hly_accesscard",
                  mysql_target_inst, "hly_accesscard_history", group, user)
    p2 = _mk_pair("doris_ods_hly_accesscard", mysql_inst, "hly_accesscard",
                  doris_target_inst, "ods", group, user,
                  target_table_prefix="accard", target_table_suffixes="df,di")

    assert p1.id != p2.id
    assert DdlSyncPair.objects.filter(source_instance=mysql_inst).count() == 2
    assert DdlSyncPair.objects.filter(source_db="hly_accesscard").count() == 2


def test_pair_name_is_globally_unique(
    mysql_inst, mysql_target_inst, doris_target_inst, group, user
):
    """配对名唯一 —— 两条路线靠名字区分, 不允许重名。"""
    _mk_pair("doris_ods_hly_accesscard", mysql_inst, "hly_accesscard",
             mysql_target_inst, "hly_accesscard_history", group, user)
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            _mk_pair("doris_ods_hly_accesscard", mysql_inst, "hly_other",
                     doris_target_inst, "ods", group, user)


def test_exact_duplicate_pair_rejected_by_clean(
    mysql_inst, mysql_target_inst, group, user
):
    """★ 完全重复的一对 (源+目标全同) 必须被挡住。

    否则一个源工单会产出两个指向**同一个目标库**的镜像工单 ->
    同一条 DDL 执行两遍 (ADD COLUMN 报列已存在; DELETE 会删两遍)。
    """
    _mk_pair("route_a", mysql_inst, "hly_accesscard",
             mysql_target_inst, "hly_accesscard_history", group, user)
    dup = DdlSyncPair(
        name="route_b",
        source_instance=mysql_inst,
        source_db="hly_accesscard",
        target_instance=mysql_target_inst,
        target_db="hly_accesscard_history",
        target_group=group,
        created_by=user,
    )
    with pytest.raises(ValidationError) as exc:
        dup.full_clean()
    assert "已经存在" in str(exc.value)
    assert "route_a" in str(exc.value), "错误信息要告诉 DBA 已有那条叫什么"


def test_clean_allows_same_source_different_target(
    mysql_inst, mysql_target_inst, doris_target_inst, group, user
):
    """同源不同目标 -> clean() 必须放行 (这是两条路线的合法性基础)。"""
    _mk_pair("route_a", mysql_inst, "hly_accesscard",
             mysql_target_inst, "hly_accesscard_history", group, user)
    other = DdlSyncPair(
        name="route_b",
        source_instance=mysql_inst,
        source_db="hly_accesscard",
        target_instance=doris_target_inst,
        target_db="ods",
        target_group=group,
        created_by=user,
    )
    other.full_clean()  # 不抛异常即通过


def test_clean_does_not_false_positive_when_editing_itself(
    mysql_inst, mysql_target_inst, group, user
):
    """编辑已有库对 (不改源+目标) -> clean() 不能把自己当成重复。"""
    p = _mk_pair("route_a", mysql_inst, "hly_accesscard",
                 mysql_target_inst, "hly_accesscard_history", group, user)
    p.name = "route_a_renamed"
    p.full_clean()  # 不抛异常即通过


# ===========================================================================
# B. handler 层 —— 一个源工单, 两条路线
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
    def __init__(self, db_type="mysql"):
        self.db_type = db_type
        self.host = "127.0.0.1"
        self.port = 3306 if db_type == "mysql" else 9030

    def get_username_password(self):
        return "u", "p"


class FakeGroup:
    group_id = 25
    group_name = "fake target group"


class FakePair:
    def __init__(self, pid, name, target_instance, target_db):
        self.id = pid
        self.name = name
        self.source_db = "hly_accesscard"
        self.target_db = target_db
        self.target_group = FakeGroup()
        self.source_instance = object()
        self.target_instance = target_instance
        self.target_table_prefix = "accard"
        self.target_table_suffixes = "df,di"


class FakeAudit:
    current_status = WorkflowStatus.PASSED


class FakeContent:
    def __init__(self, sql):
        self.sql_content = sql


class FakeWorkflow:
    def __init__(self, sql):
        self.id = 888
        self.status = "workflow_review_pass"
        self.db_name = "hly_accesscard"
        self.instance = object()
        self.sqlworkflowcontent = FakeContent(sql)
        self.workflow_name = "multi route wf"

    def get_audit(self):
        return FakeAudit()


class RoutingCursor:
    """按 SQL 形态返回不同的行。

    MySQL 路线: SELECT TABLE_NAME ... AND TABLE_NAME=%s        -> fetchone()
    Doris 路线: SELECT TABLE_NAME ... AND TABLE_NAME IN (%s)    -> fetchall()
    """

    def __init__(self, conn):
        self.conn = conn
        self.rows = []

    def execute(self, sql, args=None):
        s = " ".join(sql.split())
        if "IN (" in s:
            self.rows = [(t,) for t in self.conn.doris_tables]
        else:
            self.rows = [(t,) for t in self.conn.mysql_tables]

    def fetchall(self):
        return list(self.rows)

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class RoutingConn:
    def __init__(self, mysql_tables, doris_tables):
        self.mysql_tables = set(mysql_tables)
        self.doris_tables = set(doris_tables)
        self.closed = False

    def cursor(self):
        return RoutingCursor(self)

    def close(self):
        self.closed = True


@pytest.fixture
def two_route_pairs():
    """同一个源库挂两条路线: MySQL 历史库 + Doris ODS。"""
    mysql_pair = FakePair(1, "hly_accesscard", FakeTargetInstance("mysql"),
                          "hly_accesscard_history")
    doris_pair = FakePair(2, "doris_ods_hly_accesscard",
                          FakeTargetInstance("doris"), "ods")
    with patch.object(DdlSyncPair.objects, "filter",
                      return_value=FakeQS([mysql_pair, doris_pair])):
        yield mysql_pair, doris_pair


@pytest.fixture
def whitelist():
    """两条路线共用同一份源表白名单 (源表名一样, 目标不同)。"""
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
def history_recorder():
    created = []

    def _create(**kwargs):
        created.append(kwargs)
        return kwargs

    with patch.object(DdlSyncHistory.objects, "create", side_effect=_create):
        yield created


def _run_handler(wf):
    workflow_passed_handler(object, wf, created=False)


def test_one_source_workflow_produces_two_mirror_workflows(
    two_route_pairs, whitelist, history_recorder
):
    """★ 正题: 一个源工单 -> 两条路线各一个镜像工单。"""
    mysql_pair, doris_pair = two_route_pairs
    whitelist["whitelist"].add("t1")
    wf = FakeWorkflow("ALTER TABLE `t1` ADD COLUMN `c1` INT NULL;")

    calls = []

    def _fake_create(instance, pair, sql):
        calls.append((pair, sql))
        return FakeWorkflow("mirror")

    with patch.object(sync_trigger, "create_target_workflow",
                      side_effect=_fake_create), \
            patch("pymysql.connect",
                  return_value=RoutingConn({"t1"}, {"ods_accard_t1_df"})):
        _run_handler(wf)

    assert len(calls) == 2, "两条路线必须各产出一个镜像工单"
    by_pair = {p.id: sql for p, sql in calls}
    assert set(by_pair) == {mysql_pair.id, doris_pair.id}

    # MySQL 路线: 老行为, 表名不变
    assert "ALTER TABLE `t1` ADD COLUMN `c1` INT NULL;" in by_pair[mysql_pair.id]
    assert "ods_accard" not in by_pair[mysql_pair.id], "MySQL 路线不能出现 Doris 表名"

    # Doris 路线: 映射到 Doris 表
    assert "ods_accard_t1_df" in by_pair[doris_pair.id]
    assert "ods_accard" not in by_pair[mysql_pair.id]


def test_two_routes_statement_scope_does_not_leak(
    two_route_pairs, whitelist, history_recorder
):
    """★ 边界: 同一条源工单, 两条路线的语句范围不同, 不能串味。

    源工单含 ADD COLUMN + DROP COLUMN:
      - MySQL 历史库路线: 两个都收 (老行为, 一条不改)
      - Doris ODS 路线: 只收 ADD COLUMN, DROP COLUMN -> skipped
    """
    mysql_pair, doris_pair = two_route_pairs
    whitelist["whitelist"].add("t1")
    wf = FakeWorkflow(
        "ALTER TABLE `t1` ADD COLUMN `c1` INT NULL;\n"
        "ALTER TABLE `t1` DROP COLUMN `c2`;\n"
    )

    calls = []

    def _fake_create(instance, pair, sql):
        calls.append((pair, sql))
        return FakeWorkflow("mirror")

    with patch.object(sync_trigger, "create_target_workflow",
                      side_effect=_fake_create), \
            patch("pymysql.connect",
                  return_value=RoutingConn({"t1"}, {"ods_accard_t1_df"})):
        _run_handler(wf)

    assert len(calls) == 2
    by_pair = {p.id: sql for p, sql in calls}

    mysql_sql = by_pair[mysql_pair.id]
    assert "ADD COLUMN `c1`" in mysql_sql, "MySQL 路线要收 ADD COLUMN"
    assert "DROP COLUMN `c2`" in mysql_sql, "MySQL 路线要收 DROP COLUMN (老行为不变)"

    doris_sql = by_pair[doris_pair.id]
    assert "ADD COLUMN `c1`" in doris_sql, "Doris 路线要收 ADD COLUMN"
    assert "DROP COLUMN" not in doris_sql, "Doris 路线不能收 DROP COLUMN"
    assert "ods_accard_t1_df" in doris_sql

    # DROP COLUMN 在 Doris 侧必须是 skipped 且写明原因
    skipped = [h for h in history_recorder if h["sync_status"] == "skipped"]
    assert len(skipped) == 1
    assert skipped[0]["table_name"] == "t1"
    assert "Doris" in skipped[0]["error_message"]


def test_mysql_route_only_still_produces_one_mirror(
    two_route_pairs, whitelist, history_recorder
):
    """只有 MySQL 路线时 (未开 Doris 路线) -> 行为与老代码完全一致, 只 1 个镜像工单。"""
    mysql_pair, _doris_pair = two_route_pairs
    whitelist["whitelist"].add("t1")
    wf = FakeWorkflow("ALTER TABLE `t1` ADD COLUMN `c1` INT NULL;")

    calls = []

    def _fake_create(instance, pair, sql):
        calls.append((pair, sql))
        return FakeWorkflow("mirror")

    with patch.object(sync_trigger, "create_target_workflow",
                      side_effect=_fake_create), \
            patch.object(DdlSyncPair.objects, "filter",
                         return_value=FakeQS([mysql_pair])), \
            patch("pymysql.connect",
                  return_value=RoutingConn({"t1"}, set())):
        _run_handler(wf)

    assert len(calls) == 1
    assert calls[0][0].id == mysql_pair.id


def test_doris_route_only_delete_does_not_reach_mysql_route(
    two_route_pairs, whitelist, history_recorder
):
    """DELETE 只在 Doris 路线同步, MySQL 路线的老路径只认 ALTER (老行为不变)。"""
    mysql_pair, doris_pair = two_route_pairs
    whitelist["whitelist"].add("t1")
    wf = FakeWorkflow("DELETE FROM `t1` WHERE `id` = 5;")

    calls = []

    def _fake_create(instance, pair, sql):
        calls.append((pair, sql))
        return FakeWorkflow("mirror")

    with patch.object(sync_trigger, "create_target_workflow",
                      side_effect=_fake_create), \
            patch("pymysql.connect",
                  return_value=RoutingConn({"t1"}, {"ods_accard_t1_df"})):
        _run_handler(wf)

    by_pair = {p.id: sql for p, sql in calls}
    # MySQL 路线: DELETE 不是 ALTER -> 不生成镜像 (老路径行为)
    assert mysql_pair.id not in by_pair
    # Doris 路线: DELETE 同步
    assert "DELETE FROM `ods_accard_t1_df` WHERE `id` = 5;" in by_pair[doris_pair.id]
