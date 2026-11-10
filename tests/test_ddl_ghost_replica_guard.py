# -*- coding: utf-8 -*-
"""DBA-bug 54 回归测试: gh-ost 连到只读副本报 "no such host"。

关联: docs/changelogs/2026-11-10_dba-bug-54-ghost-proxy-port-to-replica.md

背景 (110 prod 实战, 11/10):
    wf#5059「联合承运运单表新增索引」task #62 报
    `dial tcp: lookup logisticsdbm on 114.114.114.114:53: no such host`，
    但预检 5 项全 PASS —— 业务方/DBA 完全看不出真因。

    真因 (两层):
      1. db.py:_get_creds() 在「探测到的 @@port != instance 配置端口」时把**连接端口
         换成 @@port**（8/31 引入，为了绕 gh-ost 的 "unexpected database port reported"）。
         在 MySQL 群 (proxy/端口转发) 实例上这是**有害的**：
             172.20.2.20:6446 -> master  logisticsdbm (read_only=0)  ← instance 31 配的
             172.20.2.20:3306 -> replica logisticsdbs  (read_only=1)  ← @@port 指向这里
         换端口 = 从 master 掉到**只读 replica**。
      2. gh-ost 落到副本后要递归找 master → 解析群内部 hostname → DNS no such host。
         DBA-bug 46 的 `--skip-port-validation` 只放宽端口自检，**不改变落点**，治不了。

核心覆盖:
1. _get_creds: 探测到 @@port != 配置端口时**保持配置端口** (★ 不再替换)
2. _get_creds: 探测失败 -> 仍用配置端口 (无退化)
3. _get_creds: 探测值 == 配置端口 -> 不变 (回归)
4. detect_target_identity: 解析 master / 只读副本两种身份
5. check_target_readonly: 只读副本 -> FAIL 且消息直指真因; 可写主库 -> PASS
6. run_all_prechecks: 6 关 + summary 动态化 (原来写死 5/5)
7. build_ghost_command: 端口取配置端口, 且仍带 --skip-port-validation (DBA-bug 46 不能修坏)
8. retry: 预检不通过 -> 409 且**不启动 gh-ost** (拦截对存量 task 真正生效)
"""
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from sql.extensions.ddl_gh_ost.services import db as db_svc
from sql.extensions.ddl_gh_ost.services import precheck as precheck_svc
from sql.extensions.ddl_gh_ost.services import runner as runner_svc

pytestmark = pytest.mark.django_db

# 110 prod 实例 31「物流-好慧运-变更」的真实配置与实测身份
PROD_HOST = "172.20.2.20"
PROD_CONFIG_PORT = 6446          # proxy 读写端口 -> master logisticsdbm
PROD_DETECTED_PORT = 3306        # MySQL 报 @@port -> 直连落到只读 replica logisticsdbs


def _fake_instance(host=PROD_HOST, port=PROD_CONFIG_PORT, user="u", password="p"):
    inst = SimpleNamespace(
        instance_name="物流-好慧运-变更",
        host=host,
        port=port,
        db_name="hly_platform",
    )
    inst.get_username_password = lambda: (user, password)
    return inst


@pytest.fixture
def no_fallback(monkeypatch):
    """禁用 .env 的 CUSTOM_GH_OST_PRECHECK_* 兜底, 让测试确定性。"""
    monkeypatch.setattr(db_svc.settings, "CUSTOM_GH_OST_PRECHECK_HOST", "", raising=False)


# ===========================================================================
# 1~3. 端口决策: 保持 instance 配置端口
# ===========================================================================
def test_get_creds_keeps_configured_port(no_fallback, monkeypatch):
    """★ 核心: 探测到 @@port != 配置端口时, **不能**改端口。"""
    monkeypatch.setattr(
        db_svc, "_detect_actual_mysql_port", lambda *a, **k: PROD_DETECTED_PORT,
    )
    user, password, (host, port) = db_svc._get_creds(_fake_instance())
    assert port == PROD_CONFIG_PORT, (
        "必须保持 instance 配置端口 (%d) —— 它才是指向 master 的正确入口; "
        "换成 @@port(%d) 会落到只读 replica" % (PROD_CONFIG_PORT, PROD_DETECTED_PORT)
    )
    assert host == PROD_HOST
    assert (user, password) == ("u", "p")


def test_get_creds_keeps_port_when_probe_fails(no_fallback, monkeypatch):
    """探测失败 -> 仍用配置端口 (探测本身就用配置端口连, 旧逻辑同样没得换)。"""
    monkeypatch.setattr(db_svc, "_detect_actual_mysql_port", lambda *a, **k: None)
    _u, _p, (_h, port) = db_svc._get_creds(_fake_instance())
    assert port == PROD_CONFIG_PORT


def test_get_creds_same_port_unchanged(no_fallback, monkeypatch):
    """探测值 == 配置端口 -> 不变 (普通实例回归)。"""
    monkeypatch.setattr(db_svc, "_detect_actual_mysql_port", lambda *a, **k: 3306)
    _u, _p, (_h, port) = db_svc._get_creds(_fake_instance(port=3306))
    assert port == 3306


# ===========================================================================
# 4. 落点身份探测
# ===========================================================================
class _FakeCursor:
    def __init__(self, responses):
        self.responses = responses
        self._row = None

    def execute(self, sql, params=None):
        key = " ".join(str(sql).split()).upper()
        self._row = None
        for frag, val in self.responses.items():
            if frag in key:
                self._row = val
                return
        self._row = None

    def fetchone(self):
        return self._row

    def fetchall(self):
        """DBA-bug 57: SHOW REPLICA STATUS 要遍历**所有**通道, 不能只看第一行。"""
        if self._row is None:
            return []
        if isinstance(self._row, list):
            return list(self._row)
        return [self._row]

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _FakeConn:
    def __init__(self, responses):
        self.responses = responses
        self.closed = False

    def cursor(self):
        return _FakeCursor(self.responses)

    def close(self):
        self.closed = True


MASTER_RESP = {
    "SELECT @@HOSTNAME": {"hostname": "logisticsdbm", "server_uuid": "bbeaf0ea", "read_only": 0},
    "SELECT @@SUPER_READ_ONLY": {"super_read_only": 0},
    "SHOW REPLICA STATUS": None,
    "SHOW SLAVE STATUS": None,
}

REPLICA_RESP = {
    "SELECT @@HOSTNAME": {"hostname": "logisticsdbs", "server_uuid": "43402c5b", "read_only": 1},
    "SELECT @@SUPER_READ_ONLY": {"super_read_only": 1},
    "SHOW REPLICA STATUS": {
        "Source_Host": "logisticsdbm",
        "Replica_IO_Running": "Yes",
        "Replica_SQL_Running": "Yes",
    },
    "SHOW SLAVE STATUS": None,
}

# 对应的身份 dict (给 check_target_readonly 用)
MASTER_IDENT = {
    "ok": True, "error": "", "hostname": "logisticsdbm", "server_uuid": "bbeaf0ea",
    "read_only": False, "super_read_only": False, "is_replica": False, "master_host": "",
    "replica_channels": [], "replica_io_running": False, "replica_sql_running": False,
    "replicating": False, "stale_replica_config": False, "replica_probe_error": "",
}
REPLICA_IDENT = {
    "ok": True, "error": "", "hostname": "logisticsdbs", "server_uuid": "43402c5b",
    "read_only": True, "super_read_only": True, "is_replica": True,
    "master_host": "logisticsdbm",
    "replica_channels": [{"channel": "", "io_running": True, "sql_running": True,
                          "source_host": "logisticsdbm"}],
    "replica_io_running": True, "replica_sql_running": True,
    "replicating": True, "stale_replica_config": False, "replica_probe_error": "",
}


def test_detect_target_identity_master(monkeypatch):
    monkeypatch.setattr(db_svc, "_connect_server", lambda inst: _FakeConn(MASTER_RESP))
    ident = db_svc.detect_target_identity(_fake_instance())
    assert ident["ok"] is True
    assert ident["hostname"] == "logisticsdbm"
    assert ident["read_only"] is False
    assert ident["super_read_only"] is False
    assert ident["is_replica"] is False
    assert ident["master_host"] == ""


def test_detect_target_identity_replica(monkeypatch):
    monkeypatch.setattr(db_svc, "_connect_server", lambda inst: _FakeConn(REPLICA_RESP))
    ident = db_svc.detect_target_identity(_fake_instance())
    assert ident["ok"] is True
    assert ident["hostname"] == "logisticsdbs"
    assert ident["read_only"] is True
    assert ident["super_read_only"] is True
    assert ident["is_replica"] is True
    assert ident["master_host"] == "logisticsdbm"


def test_detect_target_identity_connect_error(monkeypatch):
    def _boom(inst):
        raise RuntimeError("connection refused")

    monkeypatch.setattr(db_svc, "_connect_server", _boom)
    ident = db_svc.detect_target_identity(_fake_instance())
    assert ident["ok"] is False
    assert "connection refused" in ident["error"]


# ===========================================================================
# 5. 第 6 关: 只读副本拦截
# ===========================================================================
def test_check_target_readonly_fails_on_replica(monkeypatch):
    monkeypatch.setattr(
        db_svc, "detect_target_identity",
        lambda inst: dict(REPLICA_IDENT, ok=True),
    )
    res = precheck_svc.check_target_readonly(_fake_instance(), "hly_platform")
    assert res["passed"] is False
    assert res["name"] == "target_readonly"
    # 消息必须直指真因, 不能只说 DNS
    assert "只读副本" in res["message"]
    assert "logisticsdbs" in res["message"]
    assert "master" in res["message"]
    assert "no such host" not in res["message"]


def test_check_target_readonly_fails_on_readonly_without_replication(monkeypatch):
    """被设成 read_only 的主库也要拦 (DDL 打不上去)。"""
    ident = dict(MASTER_IDENT, ok=True, read_only=True)
    monkeypatch.setattr(db_svc, "detect_target_identity", lambda inst: ident)
    res = precheck_svc.check_target_readonly(_fake_instance(), "hly_platform")
    assert res["passed"] is False
    assert "只读" in res["message"]


def test_check_target_readonly_passes_on_master(monkeypatch):
    monkeypatch.setattr(
        db_svc, "detect_target_identity",
        lambda inst: dict(MASTER_IDENT, ok=True),
    )
    res = precheck_svc.check_target_readonly(_fake_instance(), "hly_platform")
    assert res["passed"] is True
    assert res["name"] == "target_readonly"
    assert "logisticsdbm" in res["message"]


def test_check_target_readonly_fails_when_probe_fails(monkeypatch):
    monkeypatch.setattr(
        db_svc, "detect_target_identity",
        lambda inst: {"ok": False, "error": "timed out"},
    )
    res = precheck_svc.check_target_readonly(_fake_instance(), "hly_platform")
    assert res["passed"] is False
    assert "timed out" in res["message"]


# ===========================================================================
# 6. 编排: 6 关 + summary 动态化
# ===========================================================================
class _FakeSizeCursor:
    def execute(self, sql, params=None):
        pass

    def fetchone(self):
        return {"size_bytes": 1048576}

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@contextmanager
def _fake_cursor_ctx(instance, database=None):
    yield _FakeSizeCursor()


def _patch_all_checks(monkeypatch, failed_name=None):
    """把 6 个 check 全替换成假实现; failed_name 用**不带 check_ 前缀**的关卡名。"""

    def _make(name):
        def _chk(*a, **k):
            passed = failed_name != name
            return {"name": name, "passed": passed, "message": "m", "evidence": {}}
        return _chk

    for fn_name in [
        "check_binlog_format", "check_disk_space", "check_replication_privileges",
        "check_alter_sql", "check_table_type", "check_target_readonly",
    ]:
        # 关卡名 = 函数名去掉 check_ 前缀 (与真实实现返回的 name 字段一致)
        check_name = fn_name[len("check_"):]
        monkeypatch.setattr(precheck_svc, fn_name, _make(check_name))


def test_run_all_prechecks_has_six_checks(monkeypatch):
    monkeypatch.setattr(precheck_svc, "instance_cursor", _fake_cursor_ctx)
    _patch_all_checks(monkeypatch)
    report = precheck_svc.run_all_prechecks(
        workflow=None, instance=_fake_instance(),
        db_name="hly_platform", table_name="waybill_union_carrier",
        alter_sql="ALTER TABLE waybill_union_carrier ADD INDEX idx_project_id (project_id)",
    )
    assert len(report["checks"]) == 6, "必须有第 6 关 target_readonly"
    assert report["passed"] is True
    assert report["summary"].startswith("6/6 通过")


def test_run_all_prechecks_summary_dynamic_on_failure(monkeypatch):
    """summary 不能写死 5/5 (老代码 6 关时会显示错)。"""
    monkeypatch.setattr(precheck_svc, "instance_cursor", _fake_cursor_ctx)
    _patch_all_checks(monkeypatch, failed_name="target_readonly")
    report = precheck_svc.run_all_prechecks(
        workflow=None, instance=_fake_instance(),
        db_name="hly_platform", table_name="waybill_union_carrier",
        alter_sql="ALTER TABLE waybill_union_carrier ADD INDEX idx_project_id (project_id)",
    )
    assert report["passed"] is False
    assert "target_readonly" in report["summary"]
    assert "1/6 失败" in report["summary"]


# ===========================================================================
# 7. gh-ost 命令行: 端口取配置端口 + 仍带 --skip-port-validation
# ===========================================================================
def test_build_ghost_command_uses_configured_port(no_fallback, monkeypatch):
    monkeypatch.setattr(
        db_svc, "_detect_actual_mysql_port", lambda *a, **k: PROD_DETECTED_PORT,
    )
    task = SimpleNamespace(
        id=62, task_type="ghost", workflow_id=None, workflow=None,
        db_name="hly_platform", table_name="waybill_union_carrier",
        max_load_threads_running=100,
        alter_statement="ALTER TABLE waybill_union_carrier ADD INDEX idx_project_id (project_id)",
    )
    cmd = runner_svc.build_ghost_command(task, instance=_fake_instance())
    assert "--host=%s" % PROD_HOST in cmd
    assert "--port=%d" % PROD_CONFIG_PORT in cmd, "gh-ost 必须连 instance 配置的 proxy 端口"
    assert "--port=%d" % PROD_DETECTED_PORT not in cmd, "不能连 @@port (会落到只读 replica)"
    # DBA-bug 46 的 skip-port-validation 必须保留 (否则 gh-ost 端口自检 FATAL)
    assert "--skip-port-validation" in cmd


# ===========================================================================
# 8. retry: 重跑预检, 不通过则不启动 gh-ost
# ===========================================================================
@pytest.fixture
def ghost_scene(db, monkeypatch):
    """造一个「已 failed 的存量 task」现场。"""
    from sql.models import Instance, ResourceGroup, SqlWorkflow, SqlWorkflowContent, Users
    from sql.extensions.ddl_gh_ost.models import DdlGhostTask

    inst, _ = Instance.objects.get_or_create(
        instance_name="b54 ghost instance",
        defaults=dict(type="master", db_type="mysql", host="127.0.0.1",
                      port=3306, user="root", password=""),
    )
    grp, _ = ResourceGroup.objects.get_or_create(
        group_name="b54 test group", defaults=dict(group_parent_id=0),
    )
    su = Users.objects.create_superuser(
        username="b54_admin", password="b54_admin_pwd", email="b54@test.local",
    )
    wf = SqlWorkflow.objects.create(
        workflow_name="b54 test wf", group_id=grp.group_id, group_name=grp.group_name,
        instance=inst, db_name="hly_platform", syntax_type=1, engineer=su.username,
        audit_auth_groups="1", status="workflow_exception",
        enable_gh_ost=True, gh_ost_mode="smart",
    )
    SqlWorkflowContent.objects.create(
        workflow=wf,
        sql_content="ALTER TABLE waybill_union_carrier ADD INDEX idx_project_id (project_id);",
        review_content="[]", execute_result="",
    )
    task = DdlGhostTask.objects.create(
        workflow=wf, task_type="ghost", statement_index=0,
        db_name="hly_platform", table_name="waybill_union_carrier",
        alter_statement="ALTER TABLE waybill_union_carrier ADD INDEX idx_project_id (project_id)",
        precheck_passed=True, status="failed",
        error_message="dial tcp: lookup logisticsdbm on 114.114.114.114:53: no such host",
    )
    return {"inst": inst, "wf": wf, "task": task, "su": su, "grp": grp}


def test_retry_reruns_precheck_and_blocks_ghost_start(ghost_scene, monkeypatch):
    """★ 存量 task 的预检是旧代码查 replica 得来的 -> retry 必须重跑, 不通过就别启动 gh-ost。"""
    from sql.extensions.ddl_gh_ost import views as ghost_views

    called = {"start": 0}

    def _fake_start(task, instance=None):
        called["start"] += 1
        return 12345

    monkeypatch.setattr(ghost_views, "start_ghost_process", _fake_start)
    monkeypatch.setattr(ghost_views, "_require_change_perm", lambda request, action: None)
    monkeypatch.setattr(
        ghost_views, "run_all_prechecks",
        lambda **kw: {
            "passed": False,
            "checks": [{"name": "target_readonly", "passed": False,
                        "message": "目标实例落点是只读副本", "evidence": {}}],
            "summary": "未通过：target_readonly（1/6 失败）",
            "table_size_bytes": 0,
        },
    )

    from django.test import RequestFactory

    rf = RequestFactory()
    req = rf.post("/gh_ost/retry/%s/" % ghost_scene["wf"].id)
    req.user = ghost_scene["su"]
    resp = ghost_views.retry(req, ghost_scene["wf"].id)

    assert resp.status_code == 409
    assert called["start"] == 0, "预检不通过时绝不能启动 gh-ost"
    ghost_scene["task"].refresh_from_db()
    assert ghost_scene["task"].status == "precheck_failed"
    assert "target_readonly" in (ghost_scene["task"].error_message or "")
    assert ghost_scene["task"].precheck_passed is False
