"""DBA-bug 49 回归测试: DDL 跨库同步白名单范围 + 目标库表存在性预检

## 关联: docs/changelogs/2026-10-27_dba-bug-49-ddl-sync-whitelist-and-target-precheck.md

覆盖三块:
1. `_should_sync()` 新语义 (黑名单优先 -> 必须在白名单)
2. `_target_table_exists()` 预检 (有表 / 无表 / 查不动)
3. `workflow_passed_handler` 端到端流程
   ★ 第 3 块是重点: 初版预检代码写成 `kept_alters, target_missing = [], []`
     先清空 kept 再遍历, 导致 kept 恒为空 -> **一个镜像工单都不会生成**。
     这个 bug 只看 `_should_sync` 的单测发现不了, 必须测到 handler 内部流程。

全部用 mock, 不依赖真实 MySQL。
"""
from unittest.mock import patch

import pytest

from common.utils.const import WorkflowStatus
from sql.extensions.ddl_sync.models import DdlSyncHistory, DdlSyncPair, DdlSyncTable
from sql.extensions.ddl_sync.services import sync_trigger
from sql.extensions.ddl_sync.services.sync_trigger import (
    _should_sync,
    _target_table_exists,
    workflow_passed_handler,
)


# ===== 假对象 =====

class FakeQS:
    def __init__(self, items):
        self.items = list(items)

    def exists(self):
        return bool(self.items)

    def __iter__(self):
        return iter(self.items)

    def __bool__(self):
        return bool(self.items)


class FakeTargetInstance:
    host = "127.0.0.1"
    port = 3306

    def get_username_password(self):
        return "u", "p"


class FakePair:
    id = 6
    source_db = "src_db"
    target_db = "tgt_db"
    target_group = None
    source_instance = object()
    target_instance = FakeTargetInstance()


class FakeAudit:
    current_status = WorkflowStatus.PASSED


class FakeContent:
    def __init__(self, sql):
        self.sql_content = sql


class FakeWorkflow:
    def __init__(self, sql, db_name="src_db", instance=None):
        self.id = 999
        self.status = "workflow_review_pass"
        self.db_name = db_name
        self.instance = instance if instance is not None else object()
        self.sqlworkflowcontent = FakeContent(sql)
        self.workflow_name = "unit wf"

    def get_audit(self):
        return FakeAudit()


class FakeCursor:
    def __init__(self):
        self.row = None
        self.sql = None

    def execute(self, sql, args=None):
        self.sql = sql
        self.args = args

    def fetchone(self):
        return self.row

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeConn:
    def __init__(self, row):
        self._row = row
        self.closed = False

    def cursor(self):
        c = FakeCursor()
        c.row = self._row
        return c

    def close(self):
        self.closed = True


@pytest.fixture
def table_lists():
    """控制 DdlSyncTable 清单, 并 patch DdlSyncTable.objects.filter.

    清单集合: {"whitelist": set(), "blacklist": set()}
    ★ patch 跟 fixture 绑在一起 —— 只要测试请求了这个 fixture, patch 就一定生效。
      (踩坑: 早期版本把 patch 拆成独立 fixture, 测试函数忘了请求它,
       结果 patch 从未生效, 真实 ORM 拿假对象当主键查 → TypeError, 误以为是代码问题)
    """
    lists = {"whitelist": set(), "blacklist": set()}
    real_filter = DdlSyncTable.objects.filter

    def _filter(*args, **kwargs):
        st = kwargs.get("sync_type")
        tn = kwargs.get("table_name")
        if st in lists:
            return FakeQS([tn] if tn in lists[st] else [])
        return real_filter(*args, **kwargs)

    with patch.object(DdlSyncTable.objects, "filter", side_effect=_filter):
        yield lists


@pytest.fixture
def fake_pair_filter():
    """patch DdlSyncPair.objects.filter -> 返回单个假库对"""
    pair = FakePair()
    with patch.object(DdlSyncPair.objects, "filter", return_value=FakeQS([pair])):
        yield pair


@pytest.fixture
def history_recorder():
    """记录 DdlSyncHistory.objects.create 调用"""
    created = []

    def _create(**kwargs):
        created.append(kwargs)
        return kwargs

    with patch.object(DdlSyncHistory.objects, "create", side_effect=_create):
        yield created


# ===== 1) _should_sync 新语义 =====

def test_whitelist_member_should_sync(table_lists, fake_pair_filter):
    table_lists["whitelist"].add("t_in_wl")
    assert _should_sync(fake_pair_filter, "t_in_wl") is True


def test_table_outside_any_list_should_not_sync(table_lists, fake_pair_filter):
    """白名单是同步范围: 清单外的表一律不同步 (老逻辑这里会返回 True)"""
    assert _should_sync(fake_pair_filter, "t_not_in_wl") is False


def test_blacklist_should_not_sync(table_lists, fake_pair_filter):
    table_lists["blacklist"].add("t_in_bl")
    assert _should_sync(fake_pair_filter, "t_in_bl") is False


def test_blacklist_wins_over_whitelist(table_lists, fake_pair_filter):
    table_lists["whitelist"].add("t_both")
    table_lists["blacklist"].add("t_both")
    assert _should_sync(fake_pair_filter, "t_both") is False


def test_empty_table_name_should_not_sync(table_lists, fake_pair_filter):
    assert _should_sync(fake_pair_filter, "") is False


# ===== 2) _target_table_exists 预检 =====

def test_target_table_exists_when_present(fake_pair_filter):
    with patch("pymysql.connect", return_value=FakeConn(row=("t_in_wl",))):
        exists, reason = _target_table_exists(fake_pair_filter, "t_in_wl")
    assert exists is True
    assert reason == ""


def test_target_table_exists_when_missing(fake_pair_filter):
    with patch("pymysql.connect", return_value=FakeConn(row=None)):
        exists, reason = _target_table_exists(fake_pair_filter, "t_no_tgt")
    assert exists is False
    assert "无此表" in reason


def test_target_table_exists_when_query_fails(fake_pair_filter):
    """查不动 -> 保守跳过 (不能确认就不生成)"""
    with patch("pymysql.connect", side_effect=OSError("boom")):
        exists, reason = _target_table_exists(fake_pair_filter, "t_in_wl")
    assert exists is False
    assert "失败" in reason


def test_target_table_exists_empty_name(fake_pair_filter):
    exists, reason = _target_table_exists(fake_pair_filter, "")
    assert exists is False
    assert "表名为空" in reason


# ===== 3) workflow_passed_handler 端到端流程 =====

def _run_handler(wf):
    workflow_passed_handler(object, wf, created=False)


def test_handler_creates_mirror_workflow_for_whitelisted_table(
    table_lists, fake_pair_filter, history_recorder
):
    """★ 回归点: 白名单内 + 目标库有表 -> 必须生成镜像工单.

    初版预检代码自毁 kept 列表, 导致这里 create_target_workflow 一次都不被调用,
    且连 history 都不写 (100% 静默失效)。
    """
    table_lists["whitelist"].add("t_in_wl")
    wf = FakeWorkflow("ALTER TABLE `t_in_wl` ADD COLUMN `c_new` INT NULL;")

    with patch.object(sync_trigger, "create_target_workflow") as mock_create, \
            patch("pymysql.connect", return_value=FakeConn(row=("t_in_wl",))):
        mock_create.return_value = FakeWorkflow("mirror", db_name="tgt_db")
        _run_handler(wf)

    assert mock_create.call_count == 1, "白名单内 + 目标库有表, 必须生成镜像工单"
    statuses = [h["sync_status"] for h in history_recorder]
    assert "syncing" in statuses


def test_handler_skips_table_outside_whitelist(
    table_lists, fake_pair_filter, history_recorder
):
    """白名单外 -> 不生成工单, 记 skipped"""
    wf = FakeWorkflow("ALTER TABLE `t_not_in_wl` ADD COLUMN `c_new` INT NULL;")

    with patch.object(sync_trigger, "create_target_workflow") as mock_create, \
            patch("pymysql.connect", return_value=FakeConn(row=("t_not_in_wl",))):
        _run_handler(wf)

    assert mock_create.call_count == 0
    assert len(history_recorder) == 1
    assert history_recorder[0]["sync_status"] == "skipped"


def test_handler_skips_when_target_table_missing(
    table_lists, fake_pair_filter, history_recorder
):
    """★ 回归点: 白名单内但目标库无表 -> 预检拦下, 不生成工单, 记 skipped + 原因"""
    table_lists["whitelist"].add("t_no_tgt")
    wf = FakeWorkflow("ALTER TABLE `t_no_tgt` ADD COLUMN `c_new` INT NULL;")

    with patch.object(sync_trigger, "create_target_workflow") as mock_create, \
            patch("pymysql.connect", return_value=FakeConn(row=None)):
        _run_handler(wf)

    assert mock_create.call_count == 0, "目标库无表时不能生成镜像工单"
    assert len(history_recorder) == 1
    assert history_recorder[0]["sync_status"] == "skipped"
    assert "无此表" in history_recorder[0]["error_message"]


def test_handler_skips_when_target_unreachable(
    table_lists, fake_pair_filter, history_recorder
):
    """目标库查不动 -> 保守跳过, 记 skipped + 原因"""
    table_lists["whitelist"].add("t_in_wl")
    wf = FakeWorkflow("ALTER TABLE `t_in_wl` ADD COLUMN `c_new` INT NULL;")

    with patch.object(sync_trigger, "create_target_workflow") as mock_create, \
            patch("pymysql.connect", side_effect=OSError("boom")):
        _run_handler(wf)

    assert mock_create.call_count == 0
    assert history_recorder[0]["sync_status"] == "skipped"
    assert "失败" in history_recorder[0]["error_message"]


def test_handler_ignores_created_true(
    table_lists, fake_pair_filter, history_recorder
):
    """created=True 不触发 (避免新建时误同步)"""
    table_lists["whitelist"].add("t_in_wl")
    wf = FakeWorkflow("ALTER TABLE `t_in_wl` ADD COLUMN `c_new` INT NULL;")

    with patch.object(sync_trigger, "create_target_workflow") as mock_create:
        workflow_passed_handler(object, wf, created=True)

    assert mock_create.call_count == 0
    assert history_recorder == []


def test_handler_ignores_non_passed_status(
    table_lists, fake_pair_filter, history_recorder
):
    """status 不是 workflow_review_pass 不触发"""
    table_lists["whitelist"].add("t_in_wl")
    wf = FakeWorkflow("ALTER TABLE `t_in_wl` ADD COLUMN `c_new` INT NULL;")
    wf.status = "workflow_manreviewing"

    with patch.object(sync_trigger, "create_target_workflow") as mock_create:
        _run_handler(wf)

    assert mock_create.call_count == 0
    assert history_recorder == []


def test_handler_keeps_only_passed_alters_in_mirror_sql(
    table_lists, fake_pair_filter, history_recorder
):
    """多 ALTER 工单: 只把通过判定的 ALTER 拼进镜像工单 SQL"""
    table_lists["whitelist"].add("t_ok")
    table_lists["blacklist"].add("t_no")
    wf = FakeWorkflow(
        "ALTER TABLE `t_ok` ADD COLUMN `c1` INT NULL;\n"
        "ALTER TABLE `t_no` ADD COLUMN `c2` INT NULL;"
    )

    with patch.object(sync_trigger, "create_target_workflow") as mock_create, \
            patch("pymysql.connect", return_value=FakeConn(row=("t_ok",))):
        mock_create.return_value = FakeWorkflow("mirror", db_name="tgt_db")
        _run_handler(wf)

    assert mock_create.call_count == 1
    sql = mock_create.call_args[0][2]
    assert "t_ok" in sql
    assert "t_no" not in sql
