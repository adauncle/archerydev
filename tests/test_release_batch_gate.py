# -*- coding: utf-8 -*-
"""上线批次 Phase 1 —— 顺序卡点判定 + 两个拦截点的单测。

## CUSTOM-MODIFIED: 2026-12-25 新增 @ mavis
## 关联设计: docs/designs/2026-12-18_workflow-exec-order-design.md §4
## 关联规划: docs/designs/2026-12-18_workflow-exec-order-dev-plan.md §3（验收用例 A / B / D / E）
## 关联变更: docs/changelogs/2026-12-25_workflow-exec-order-phase1.md

覆盖：

* 卡点判定：不在批次 / 前置已完成 / strict 拦截 / bypass 放行 / permissive 只拦"执行中" /
  warn 只提示 / 开关旁路 / 批次已中止 / 前置已失败的附加提示；
* 拦截点 ①（``sql/sql_workflow.py::execute``）：被拦时**工单状态不变**，
  且 ``mode=manual``（线下手工执行）**同样被拦**（不能变成 ``workflow_finish``）；
* 拦截点 ②（``sql/utils/execute_sql.py::execute``）：被卡时**不 raise**，
  状态 → ``workflow_exception``、执行结果写明应先执行谁、工单日志有记录。
"""

import json
from unittest import mock

import pytest
from django.contrib.auth.models import Permission
from django.test import override_settings

from sql.extensions.release_batch.models import ReleaseBatch, ReleaseBatchItem
from sql.extensions.release_batch.services.gate import (
    GATE_BLOCK,
    GATE_PASS,
    GATE_PASS_NOTE,
    check_gate,
)
from sql.models import (
    Instance,
    ResourceGroup,
    SqlWorkflow,
    SqlWorkflowContent,
    Users,
    WorkflowAudit,
)
from common.utils.const import WorkflowStatus, WorkflowType

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _rb_env(settings):
    """单测环境：打开功能总开关 + 挂上 release_batch 路由。

    路由表是**导入期**建好的（``archery/urls.py`` 里的 include 受开关控制），
    单测改设置来不及 ⇒ 用测试专用 URLConf（见 ``urls_for_tests.py`` 的说明）。
    """
    settings.CUSTOM_RELEASE_BATCH_ENABLED = True
    settings.ROOT_URLCONF = "sql.extensions.release_batch.urls_for_tests"


# ---------------------------------------------------------------- 夹具


@pytest.fixture
def env():
    """一套最小可用的对象图：实例 / 组 / 超管 / 执行人。"""
    inst = Instance.objects.create(
        instance_name="rb_p1_mysql", type="master", db_type="mysql",
        host="127.0.0.1", port=3306, user="u", password="p",
    )
    grp = ResourceGroup.objects.create(group_name="rb_p1_grp")
    su = Users.objects.create(username="rb_p1_su", display="超管", is_superuser=True)
    executor = Users.objects.create(username="rb_p1_exec", display="执行人")
    return dict(inst=inst, grp=grp, su=su, executor=executor)


def _mk_wf(env, name, status="workflow_review_pass", engineer=None):
    """造一个工单（带内容行）。"""
    who = engineer or env["su"].username
    wf = SqlWorkflow.objects.create(
        workflow_name=name,
        group_id=env["grp"].group_id, group_name=env["grp"].group_name,
        engineer=who, engineer_display="rb",
        audit_auth_groups="", status=status,
        syntax_type=2, is_backup=0,
        instance=env["inst"], db_name="rb_p1_db",
    )
    SqlWorkflowContent.objects.create(
        workflow=wf, sql_content="alter table t add index idx_a (a);", review_content="[]"
    )
    return wf


def _mk_audit(wf, grp, user="rb_p1_su"):
    """造一条审批主表（``Audit.detail_by_workflow_id`` 要用）。"""
    return WorkflowAudit.objects.create(
        group_id=grp.group_id, group_name=grp.group_name,
        workflow_id=wf.id, workflow_type=WorkflowType.SQL_REVIEW,
        workflow_title=wf.workflow_name, workflow_remark="",
        audit_auth_groups="1", current_audit="1", next_audit="1",
        current_status=WorkflowStatus.PASSED,
        create_user=user, create_user_display=user,
    )


def _mk_batch(env, name="rb_p1 批次", **kw):
    base = dict(
        name=name,
        demand_url="http://demand/1",
        group_id=env["grp"].group_id,
        created_by=env["su"].username,
        created_by_display=env["su"].display,
    )
    base.update(kw)
    return ReleaseBatch.objects.create(**base)


def _mk_item(batch, wf, seq, **kw):
    base = dict(batch=batch, workflow=wf, seq=seq)
    base.update(kw)
    return ReleaseBatchItem.objects.create(**base)


def _grant(user, codename):
    """给用户授一个业务权限码（``sql`` app 的权限码挂在 ``sql|permission`` 上）。

    用 ``get_or_create`` 而不是 ``get``：``--reuse-db`` 复用测试库时不会重跑
    ``post_migrate``，权限行可能还没建 ⇒ 这里保证它存在。
    """
    from django.contrib.contenttypes.models import ContentType

    ct, _ = ContentType.objects.get_or_create(app_label="sql", model="permission")
    perm, _ = Permission.objects.get_or_create(
        codename=codename, content_type=ct, defaults={"name": codename}
    )
    user.user_permissions.add(perm)
    user = Users.objects.get(pk=user.pk)  # 清掉权限缓存
    return user


# ---------------------------------------------------------------- 卡点判定


def test_not_in_batch_passes(env):
    """不在批次 ⇒ PASS（零侵入：行为与改动前完全一致）。"""
    wf = _mk_wf(env, "wf_1")
    result = check_gate(wf)
    assert result.status == GATE_PASS
    assert result.passed is True
    assert result.is_block is False


def test_predecessors_all_finished_passes(env):
    """前置成员全部 workflow_finish ⇒ PASS。"""
    batch = _mk_batch(env)
    _mk_item(batch, _mk_wf(env, "wf_1", status="workflow_finish"), 1)
    wf3 = _mk_wf(env, "wf_3")
    _mk_item(batch, wf3, 3)
    result = check_gate(wf3)
    assert result.status == GATE_PASS


def test_strict_blocks_when_predecessor_unfinished(env):
    """strict：前置未完成 ⇒ BLOCK，话术必须给出「该先执行谁」。"""
    batch = _mk_batch(env)
    wf1 = _mk_wf(env, "wf_1")
    _mk_item(batch, wf1, 1)
    wf2 = _mk_wf(env, "wf_2")
    _mk_item(batch, wf2, 2)

    result = check_gate(wf2)
    assert result.status == GATE_BLOCK
    assert result.is_block is True
    assert "wf#%s" % wf1.id in result.reason
    assert "顺序 1" in result.reason
    assert "当前顺序 2/2" in result.reason
    assert len(result.blocking) == 1


def test_strict_block_message_shape(env):
    """拦截话术的骨架（设计稿 §4.2）。"""
    batch = _mk_batch(env, name="会员中心 v2 上线")
    wf1 = _mk_wf(env, "wf_1")
    _mk_item(batch, wf1, 1)
    wf2 = _mk_wf(env, "wf_2")
    _mk_item(batch, wf2, 2)
    wf3 = _mk_wf(env, "wf_3")
    _mk_item(batch, wf3, 3)

    result = check_gate(wf3)
    assert "会员中心 v2 上线" in result.reason
    assert "前面还有 2 个工单未完成" in result.reason
    assert "wf#%s（顺序 1）" % wf1.id in result.reason
    assert "wf#%s（顺序 2）" % wf2.id in result.reason
    assert "批次看板" in result.reason
    assert len(result.blocking) == 2


def test_bypass_passes_with_note(env):
    """插队豁免 ⇒ PASS_NOTE（放行 + 标注）。"""
    batch = _mk_batch(env)
    _mk_item(batch, _mk_wf(env, "wf_1"), 1)
    wf3 = _mk_wf(env, "wf_3")
    _mk_item(batch, wf3, 3, bypass=True, bypass_reason="紧急上线")

    result = check_gate(wf3)
    assert result.status == GATE_PASS_NOTE
    assert result.passed is True
    assert "插队" in result.reason


def test_permissive_only_blocks_running_predecessor(env):
    """permissive：前置"审批通过但还没跑"不拦；前置"正在执行"才拦。"""
    batch = _mk_batch(env, policy="permissive")
    _mk_item(batch, _mk_wf(env, "wf_1"), 1)  # workflow_review_pass
    wf2 = _mk_wf(env, "wf_2")
    _mk_item(batch, wf2, 2)
    assert check_gate(wf2).status == GATE_PASS

    running = _mk_wf(env, "wf_3", status="workflow_executing")
    _mk_item(batch, running, 3)
    wf4 = _mk_wf(env, "wf_4")
    _mk_item(batch, wf4, 4)
    result = check_gate(wf4)
    assert result.status == GATE_BLOCK
    assert "正在执行" in result.reason


def test_permissive_skips_failed_predecessor(env):
    """permissive：前置已失败 / 已终止 ⇒ 允许跳过。"""
    batch = _mk_batch(env, policy="permissive")
    _mk_item(batch, _mk_wf(env, "wf_1", status="workflow_exception"), 1)
    wf2 = _mk_wf(env, "wf_2")
    _mk_item(batch, wf2, 2)
    assert check_gate(wf2).status == GATE_PASS


def test_warn_never_blocks(env):
    """warn：只提示不拦截。"""
    batch = _mk_batch(env, policy="warn")
    _mk_item(batch, _mk_wf(env, "wf_1"), 1)
    wf2 = _mk_wf(env, "wf_2")
    _mk_item(batch, wf2, 2)
    result = check_gate(wf2)
    assert result.status == GATE_PASS_NOTE
    assert result.passed is True
    assert "warn" in result.reason


def test_failed_predecessor_adds_hint(env):
    """strict 下前置已失败 ⇒ 追加「怎么解开」的提示。"""
    batch = _mk_batch(env)
    wf1 = _mk_wf(env, "wf_1", status="workflow_exception")
    _mk_item(batch, wf1, 1)
    wf2 = _mk_wf(env, "wf_2")
    _mk_item(batch, wf2, 2)
    result = check_gate(wf2)
    assert result.status == GATE_BLOCK
    assert any("permissive" in h for h in result.hints)


def test_aborted_batch_passes(env):
    """批次已人工中止 ⇒ 顺序约束解除（否则该批次永远卡死）。"""
    batch = _mk_batch(env, is_aborted=True, abort_reason="上线取消")
    _mk_item(batch, _mk_wf(env, "wf_1"), 1)
    wf2 = _mk_wf(env, "wf_2")
    _mk_item(batch, wf2, 2)
    result = check_gate(wf2)
    assert result.status == GATE_PASS_NOTE
    assert result.passed is True


@override_settings(CUSTOM_RELEASE_BATCH_GATE_ENABLED=False)
def test_gate_switch_bypasses(env):
    """卡点旁路开关（救火通道）⇒ 一律 PASS。"""
    batch = _mk_batch(env)
    _mk_item(batch, _mk_wf(env, "wf_1"), 1)
    wf2 = _mk_wf(env, "wf_2")
    _mk_item(batch, wf2, 2)
    assert check_gate(wf2).status == GATE_PASS


@override_settings(CUSTOM_RELEASE_BATCH_ENABLED=False)
def test_feature_switch_bypasses(env):
    """功能总开关关掉 ⇒ 一律 PASS（110 prod 保持现状）。"""
    batch = _mk_batch(env)
    _mk_item(batch, _mk_wf(env, "wf_1"), 1)
    wf2 = _mk_wf(env, "wf_2")
    _mk_item(batch, wf2, 2)
    assert check_gate(wf2).status == GATE_PASS


def test_duplicate_seq_detected(env):
    """批次内出现重复顺序号（并发调序写乱）⇒ 检测出来。"""
    from sql.extensions.release_batch.services.gate import detect_duplicate_seq

    batch = _mk_batch(env)
    _mk_item(batch, _mk_wf(env, "wf_1"), 1)
    _mk_item(batch, _mk_wf(env, "wf_2"), 1)
    members = list(batch.items.select_related("workflow").order_by("seq", "id"))
    assert detect_duplicate_seq(members) == [1]


def test_cycle_detection_returns_empty_on_healthy_data(env):
    """顺序全序时不存在互相等待（环检测是防御性的）。"""
    from sql.extensions.release_batch.services.gate import detect_cycle

    batch = _mk_batch(env)
    _mk_item(batch, _mk_wf(env, "wf_1"), 1)
    _mk_item(batch, _mk_wf(env, "wf_2"), 2)
    members = list(batch.items.select_related("workflow").order_by("seq", "id"))
    assert detect_cycle(members) == []


# ---------------------------------------------------------------- 拦截点 ①


def _login_executor(client, env):
    """登录一个对工单有执行权限的普通用户（提交人 + sql.sql_execute）。"""
    user = _grant(env["executor"], "sql_execute")
    client.force_login(user)
    return user


def test_execute_blocked_keeps_status(client, env):
    """拦截点 ①：错序执行被拦，**工单状态不变**。"""
    batch = _mk_batch(env)
    wf1 = _mk_wf(env, "wf_1", engineer=env["executor"].username)
    _mk_item(batch, wf1, 1)
    wf2 = _mk_wf(env, "wf_2", engineer=env["executor"].username)
    _mk_item(batch, wf2, 2)
    _login_executor(client, env)

    resp = client.post("/execute/", {"workflow_id": wf2.id, "mode": "auto"})

    assert resp.status_code == 200
    body = resp.content.decode()
    assert "上线批次" in body
    assert "前面还有 1 个工单未完成" in body
    assert ("wf#%s" % wf1.id) in body
    # 状态没变
    wf2.refresh_from_db()
    assert wf2.status == "workflow_review_pass"
    assert wf2.finish_time is None


def test_execute_manual_also_blocked(client, env):
    """拦截点 ①：``mode=manual``（线下手工执行）**同样被拦**，且状态不变。

    manual 会把工单直接置 ``workflow_finish`` —— 不拦它等于给卡点开了后门。
    """
    batch = _mk_batch(env)
    _mk_item(batch, _mk_wf(env, "wf_1", engineer=env["executor"].username), 1)
    wf3 = _mk_wf(env, "wf_3", engineer=env["executor"].username)
    _mk_item(batch, wf3, 3)
    _login_executor(client, env)

    resp = client.post("/execute/", {"workflow_id": wf3.id, "mode": "manual"})

    assert resp.status_code == 200
    body = resp.content.decode()
    assert "前面还有 1 个工单未完成" in body
    wf3.refresh_from_db()
    assert wf3.status == "workflow_review_pass"  # 绝不能变成 workflow_finish
    assert wf3.finish_time is None


def test_execute_passes_when_order_ok(client, env):
    """顺序满足 ⇒ 放行（走原有路径）。"""
    batch = _mk_batch(env)
    _mk_item(batch, _mk_wf(env, "wf_1", status="workflow_finish"), 1)
    wf3 = _mk_wf(env, "wf_3", engineer=env["executor"].username)
    _mk_item(batch, wf3, 3)
    _mk_audit(wf3, env["grp"])
    _login_executor(client, env)

    with mock.patch("sql.sql_workflow.async_task") as m_task, mock.patch(
        "sql.sql_workflow.del_schedule"
    ):
        resp = client.post("/execute/", {"workflow_id": wf3.id, "mode": "auto"})

    assert resp.status_code == 302
    assert m_task.called
    wf3.refresh_from_db()
    assert wf3.status == "workflow_queuing"


def test_execute_outside_batch_unchanged(client, env):
    """零侵入：不建批次的工单，执行路径与改动前完全一致。"""
    wf = _mk_wf(env, "wf_free", engineer=env["executor"].username)
    _mk_audit(wf, env["grp"])
    _login_executor(client, env)

    with mock.patch("sql.sql_workflow.async_task") as m_task, mock.patch(
        "sql.sql_workflow.del_schedule"
    ):
        resp = client.post("/execute/", {"workflow_id": wf.id, "mode": "auto"})

    assert resp.status_code == 302
    assert m_task.called
    wf.refresh_from_db()
    assert wf.status == "workflow_queuing"


# ---------------------------------------------------------------- 拦截点 ②


def test_execute_sql_blocked_marks_exception(env):
    """拦截点 ②：定时到点被卡 ⇒ 不 raise、状态 → workflow_exception、结果与日志写明原因。"""
    from sql.utils import execute_sql

    batch = _mk_batch(env)
    _mk_item(batch, _mk_wf(env, "wf_1"), 1)
    wf3 = _mk_wf(env, "wf_3", status="workflow_timingtask")
    _mk_item(batch, wf3, 3)
    audit = _mk_audit(wf3, env["grp"])

    # 不 raise —— 抛了就说明实现错了
    result = execute_sql.execute(wf3.id)
    assert result is None

    wf3.refresh_from_db()
    assert wf3.status == "workflow_exception"
    assert wf3.finish_time is not None

    content = SqlWorkflowContent.objects.get(workflow=wf3)
    payload = json.loads(content.execute_result)  # ReviewSet.json() 返回的是行数组
    assert payload, "执行结果里应有内容"
    assert "顺序" in payload[0]["errormessage"]
    assert "上线批次" in payload[0]["errormessage"]
    assert payload[0]["stagestatus"] == "顺序未满足，未执行"

    # 工单日志有记录
    from sql.models import WorkflowLog

    logs = WorkflowLog.objects.filter(audit_id=audit.audit_id)
    assert logs.exists()
    assert any("顺序未满足" in (lg.operation_info or "") for lg in logs)


def test_execute_sql_proceeds_when_order_ok(env):
    """顺序满足 ⇒ 正常进入执行（状态 → workflow_executing）。"""
    from sql.utils import execute_sql

    batch = _mk_batch(env)
    _mk_item(batch, _mk_wf(env, "wf_1", status="workflow_finish"), 1)
    wf3 = _mk_wf(env, "wf_3", status="workflow_timingtask")
    _mk_item(batch, wf3, 3)
    _mk_audit(wf3, env["grp"])

    class _FakeEngine(object):
        def execute_workflow(self, workflow=None):
            from sql.engines.models import ReviewSet

            return ReviewSet(full_sql="")

    with mock.patch("sql.utils.execute_sql.get_engine", return_value=_FakeEngine()):
        execute_sql.execute(wf3.id)

    wf3.refresh_from_db()
    assert wf3.status == "workflow_executing"


def test_execute_sql_gate_failure_is_fail_open(env, monkeypatch):
    """卡点判定自身出错 ⇒ **放行**（不挡正常工单），只记日志。"""
    from sql.utils import execute_sql

    wf = _mk_wf(env, "wf_free", status="workflow_timingtask")
    _mk_audit(wf, env["grp"])

    def _boom(workflow_detail):
        raise RuntimeError("模拟卡点判定崩溃")

    with mock.patch("sql.extensions.release_batch.services.gate.check_gate", _boom):
        with mock.patch("sql.utils.execute_sql.get_engine") as m_engine:
            m_engine.return_value.execute_workflow.return_value = None
            execute_sql.execute(wf.id)

    wf.refresh_from_db()
    assert wf.status == "workflow_executing"
