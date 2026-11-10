# -*- coding: utf-8 -*-
"""gh-ost 重试后的工单状态同步 + 成功态进度快照（DBA-bug 55 / DBA-bug 56）。

DBA-bug 55 —— retry() 只重置 task, 没把工单从 workflow_exception 拉回 workflow_executing,
             于是 poller 终态同步撞上状态守卫直接 return: DDL 真跑成功了, 工单永远停在「执行异常」。

DBA-bug 56 —— _finalize_task() 只写 status/finished_at/error_message, 从不刷新 progress_*,
             于是成功任务的进度页/详情页还显示最后一次心跳的快照 (86% / copying)。

跑法: pytest tests/test_ddl_ghost_retry_state_sync.py
"""
import pytest
from django.utils import timezone


@pytest.fixture
def ghost_scene(db, monkeypatch):
    """造一个「上次失败过、待重试」的现场。"""
    from sql.models import Instance, ResourceGroup, SqlWorkflow, SqlWorkflowContent, Users
    from sql.extensions.ddl_gh_ost.models import DdlGhostTask

    inst, _ = Instance.objects.get_or_create(
        instance_name="b55 ghost instance",
        defaults=dict(type="master", db_type="mysql", host="127.0.0.1",
                      port=3306, user="root", password=""),
    )
    grp, _ = ResourceGroup.objects.get_or_create(
        group_name="b55 test group", defaults=dict(group_parent_id=0),
    )
    su = Users.objects.create_superuser(
        username="b55_admin", password="b55_admin_pwd", email="b55@test.local",
    )
    wf = SqlWorkflow.objects.create(
        workflow_name="b55 test wf", group_id=grp.group_id, group_name=grp.group_name,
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
    # 上次失败的 finish_time 也留在工单上
    wf.finish_time = timezone.now()
    wf.save(update_fields=["finish_time"])

    # 静音副作用: 钉钉通知 / 自动起下一个 task
    from sql.extensions.ddl_gh_ost.services import poller as poller_svc
    from sql.extensions.ddl_gh_ost import views as ghost_views
    monkeypatch.setattr(poller_svc, "notify_terminal", lambda task: None)
    monkeypatch.setattr(ghost_views, "_start_next_ghost_task", lambda wf: None)
    # 静音 poller 线程 (否则会起真线程去读 log / 改 task 状态, 跟断言抢时序)
    monkeypatch.setattr(ghost_views, "start_poller", lambda task_id: True)

    return {"inst": inst, "wf": wf, "task": task, "su": su, "grp": grp}


def _passing_precheck(monkeypatch, ghost_views):
    monkeypatch.setattr(
        ghost_views, "run_all_prechecks",
        lambda **kw: {
            "passed": True,
            "checks": [{"name": "target_readonly", "passed": True,
                        "message": "落点是 master", "evidence": {}}],
            "summary": "6/6 通过（表大小 134 MB）",
            "table_size_bytes": 134 * 1024 * 1024,
        },
    )


# ===========================================================================
# DBA-bug 55: retry() 必须把工单拉回 workflow_executing
# ===========================================================================
def test_retry_resets_workflow_from_exception_to_executing(ghost_scene, monkeypatch):
    """★ 工单卡在 workflow_exception 时 retry, 必须拉回 workflow_executing。"""
    from sql.extensions.ddl_gh_ost import views as ghost_views

    _passing_precheck(monkeypatch, ghost_views)
    monkeypatch.setattr(ghost_views, "start_ghost_process", lambda task, instance=None: 999999)
    monkeypatch.setattr(ghost_views, "_require_change_perm", lambda request, action: None)

    from django.test import RequestFactory

    rf = RequestFactory()
    req = rf.post("/gh_ost/retry/%s/" % ghost_scene["wf"].id)
    req.user = ghost_scene["su"]
    resp = ghost_views.retry(req, ghost_scene["wf"].id)

    assert resp.status_code == 200, resp.content
    ghost_scene["wf"].refresh_from_db()
    assert ghost_scene["wf"].status == "workflow_executing", \
        "重试后工单必须在执行态, 否则 poller 的状态守卫会跳过同步"
    assert ghost_scene["wf"].finish_time is None, "上次失败的 finish_time 要清掉"


def test_retry_start_failure_restores_workflow_exception(ghost_scene, monkeypatch):
    """gh-ost 启动失败 -> 工单拉回 workflow_exception, 不能停在 executing 永远不动。"""
    from sql.extensions.ddl_gh_ost import views as ghost_views

    _passing_precheck(monkeypatch, ghost_views)

    def _boom(task, instance=None):
        raise RuntimeError("gh-ost 起不来")

    monkeypatch.setattr(ghost_views, "start_ghost_process", _boom)
    monkeypatch.setattr(ghost_views, "_require_change_perm", lambda request, action: None)

    from django.test import RequestFactory

    rf = RequestFactory()
    req = rf.post("/gh_ost/retry/%s/" % ghost_scene["wf"].id)
    req.user = ghost_scene["su"]
    resp = ghost_views.retry(req, ghost_scene["wf"].id)

    assert resp.status_code == 500
    ghost_scene["wf"].refresh_from_db()
    assert ghost_scene["wf"].status == "workflow_exception"


def test_retry_keeps_review_pass_workflow_untouched(ghost_scene, monkeypatch):
    """工单本来就在 workflow_review_pass -> 不动它 (守卫本来就认这个状态)。"""
    from sql.extensions.ddl_gh_ost import views as ghost_views

    ghost_scene["wf"].status = "workflow_review_pass"
    ghost_scene["wf"].save(update_fields=["status"])

    _passing_precheck(monkeypatch, ghost_views)
    monkeypatch.setattr(ghost_views, "start_ghost_process", lambda task, instance=None: 999999)
    monkeypatch.setattr(ghost_views, "_require_change_perm", lambda request, action: None)

    from django.test import RequestFactory

    rf = RequestFactory()
    req = rf.post("/gh_ost/retry/%s/" % ghost_scene["wf"].id)
    req.user = ghost_scene["su"]
    resp = ghost_views.retry(req, ghost_scene["wf"].id)

    assert resp.status_code == 200
    ghost_scene["wf"].refresh_from_db()
    assert ghost_scene["wf"].status == "workflow_review_pass"


def test_sync_workflow_status_reaches_finish_after_retry(ghost_scene, monkeypatch):
    """★ 端到端: retry -> task 成功 -> 工单真的变成 workflow_finish。

    这条是 DBA-bug 55 的回归护栏: 没有 retry 时的状态重置, poller 的状态守卫
    会直接 return, 工单永远停在 workflow_exception。
    """
    from sql.extensions.ddl_gh_ost import views as ghost_views
    from sql.extensions.ddl_gh_ost.services import poller as poller_svc

    _passing_precheck(monkeypatch, ghost_views)
    monkeypatch.setattr(ghost_views, "start_ghost_process", lambda task, instance=None: 999999)
    monkeypatch.setattr(ghost_views, "_require_change_perm", lambda request, action: None)

    from django.test import RequestFactory

    rf = RequestFactory()
    req = rf.post("/gh_ost/retry/%s/" % ghost_scene["wf"].id)
    req.user = ghost_scene["su"]
    assert ghost_views.retry(req, ghost_scene["wf"].id).status_code == 200

    # 模拟 gh-ost 跑成功 -> poller 终态
    task = ghost_scene["task"]
    task.refresh_from_db()
    task.status = "running"
    # _finalize_task 会对 ghost_pid 发 SIGTERM, 这里置空避免误杀测试机上真实进程
    task.ghost_pid = None
    task.save(update_fields=["status", "ghost_pid"])
    poller_svc._finalize_task(task, "success", "")

    ghost_scene["wf"].refresh_from_db()
    assert ghost_scene["wf"].status == "workflow_finish", \
        "重试成功后工单必须同步成 workflow_finish"
    assert ghost_scene["wf"].finish_time is not None


# ===========================================================================
# DBA-bug 56: 成功终态必须刷新进度快照
# ===========================================================================
def test_finalize_success_refreshes_progress_snapshot(ghost_scene):
    """★ 成功终态: 进度刷成 100% / done, 已复制行数补齐。"""
    from sql.extensions.ddl_gh_ost.services import poller as poller_svc

    task = ghost_scene["task"]
    task.progress_pct = 86
    task.current_stage = "copying"
    task.progress_rows_copied = 177000
    task.progress_rows_total = 205233
    task.progress_eta_seconds = 42
    task.progress_message = "Copy: 177000/205233 86.0%"
    task.save()

    poller_svc._finalize_task(task, "success", "")

    task.refresh_from_db()
    assert task.status == "success"
    assert task.progress_pct == 100, "成功任务的进度百分比必须是 100"
    assert task.current_stage == "done", "成功任务的阶段必须是 done, 不能停在 copying"
    assert task.progress_rows_copied == 205233, "已复制行数应补齐到总行数"
    assert task.progress_eta_seconds == 0


def test_finalize_failed_keeps_progress_snapshot(ghost_scene):
    """失败终态不能伪装成 100% —— 失败就保持失败现场。"""
    from sql.extensions.ddl_gh_ost.services import poller as poller_svc

    task = ghost_scene["task"]
    task.progress_pct = 86
    task.current_stage = "copying"
    task.progress_rows_copied = 177000
    task.progress_rows_total = 205233
    task.save()

    poller_svc._finalize_task(task, "failed", "boom")

    task.refresh_from_db()
    assert task.status == "failed"
    assert task.progress_pct == 86, "失败任务不能显示 100%"
    assert task.current_stage == "copying"
    assert "boom" in (task.error_message or "")
