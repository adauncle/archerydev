# -*- coding: utf-8 -*-
"""上线批次 Phase 6 —— 成员资格放宽到「审批中」的工单。

## CUSTOM-MODIFIED: 2026-12-29 新增 @ mavis
## 关联变更: docs/changelogs/2026-12-29_workflow-exec-order-phase6.md
## 关联设计: docs/designs/2026-12-18_workflow-exec-order-design.md §4 / §5.5

覆盖：

* 成员资格：``workflow_manreviewing``（审批中）**可以**进批次；排队 / 定时 / 执行中 /
  已完成 / 已异常 / 已终止 **仍然拒绝**（两条加入路径口径一致）；
* 卡点语义**不变**：strict 下审批中的前置成员照样挡住后面的（但话术要说清"得先等审批"）；
  permissive 不挡；warn 只提示；
* 看板 / 列表页：审批中的成员不给「去执行」按钮，「当前应执行」写明它还在审批中。
"""

import pytest
from django.contrib.auth.models import Permission

from sql.extensions.release_batch.models import ReleaseBatch, ReleaseBatchItem
from sql.extensions.release_batch.services import board as board_service
from sql.extensions.release_batch.services import reorder as reorder_service
from sql.extensions.release_batch.services.gate import (
    GATE_BLOCK,
    GATE_PASS,
    GATE_PASS_NOTE,
    _status_text,
    check_gate,
)
from sql.models import Instance, ResourceGroup, SqlWorkflow, SqlWorkflowContent, Users

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _rb_env(settings):
    """单测环境：打开功能总开关 + 挂上 release_batch 路由（见 urls_for_tests.py）。"""
    settings.CUSTOM_RELEASE_BATCH_ENABLED = True
    settings.ROOT_URLCONF = "sql.extensions.release_batch.urls_for_tests"


@pytest.fixture
def env():
    inst = Instance.objects.create(
        instance_name="rb_p6_mysql", type="master", db_type="mysql",
        host="127.0.0.1", port=3306, user="u", password="p",
    )
    grp = ResourceGroup.objects.create(group_name="rb_p6_grp")
    su = Users.objects.create(username="rb_p6_su", display="超管", is_superuser=True)
    return dict(inst=inst, grp=grp, su=su)


def _grant(user, codename):
    from django.contrib.contenttypes.models import ContentType

    ct, _ = ContentType.objects.get_or_create(app_label="sql", model="permission")
    perm, _ = Permission.objects.get_or_create(
        codename=codename, content_type=ct, defaults={"name": codename}
    )
    user.user_permissions.add(perm)
    return Users.objects.get(pk=user.pk)


def _mk_wf(env, name, status="workflow_review_pass"):
    wf = SqlWorkflow.objects.create(
        workflow_name=name,
        group_id=env["grp"].group_id, group_name=env["grp"].group_name,
        engineer=env["su"].username, engineer_display="rb",
        audit_auth_groups="", status=status,
        syntax_type=2, is_backup=0,
        instance=env["inst"], db_name="rb_p6_db",
    )
    SqlWorkflowContent.objects.create(
        workflow=wf, sql_content="select 1;", review_content="[]"
    )
    return wf


def _mk_batch(env, name="rb_p6 批次", **kw):
    base = dict(
        name=name,
        group_id=env["grp"].group_id,
        created_by=env["su"].username,
        created_by_display=env["su"].display,
    )
    base.update(kw)
    return ReleaseBatch.objects.create(**base)


# ==============================================================================
# 成员资格
# ==============================================================================


def test_add_member_accepts_manreviewing(env):
    """★ 审批中的工单**可以**进批次（先把上线顺序排好，等它过审再执行）。"""
    batch = _mk_batch(env)
    wf = _mk_wf(env, "审批中的工单", status="workflow_manreviewing")

    result = reorder_service.add_member(batch.id, wf.id, "rb", "rb")

    assert result["seq"] == 1
    assert ReleaseBatchItem.objects.filter(batch=batch, workflow=wf).count() == 1


def test_add_members_batch_accepts_manreviewing(env):
    """★ 批量加入：审批中的工单进 **added**，不是 skipped。"""
    batch = _mk_batch(env)
    wf = _mk_wf(env, "审批中的工单", status="workflow_manreviewing")

    result = reorder_service.add_members_batch(batch.id, [wf.id], "rb", "rb")

    assert [a["workflow_id"] for a in result["added"]] == [wf.id]
    assert result["skipped"] == []
    assert batch.items.count() == 1


@pytest.mark.parametrize(
    "status",
    [
        "workflow_queuing",
        "workflow_timingtask",
        "workflow_executing",
        "workflow_finish",
        "workflow_exception",
        "workflow_abort",
    ],
)
def test_add_member_still_rejects_started_or_done_statuses(env, status):
    """★ 放宽的只是「审批中」—— 已排队 / 执行中 / 已完成 / 已异常 / 已终止仍然拒绝。"""
    batch = _mk_batch(env)
    wf = _mk_wf(env, "不该加的工单", status=status)

    with pytest.raises(reorder_service.BatchOperationError) as exc:
        reorder_service.add_member(batch.id, wf.id, "rb", "rb")

    assert "审批中" in str(exc.value)
    assert "已审批通过" in str(exc.value)
    assert batch.items.count() == 0


def test_add_members_batch_skips_done_status_with_new_reason(env):
    """批量加入跳过「已完成」时，原因文案是新口径（提到「审批中」）。"""
    batch = _mk_batch(env)
    done = _mk_wf(env, "已完成的工单", status="workflow_finish")

    result = reorder_service.add_members_batch(batch.id, [done.id], "rb", "rb")

    assert result["added"] == []
    assert len(result["skipped"]) == 1
    reason = result["skipped"][0]["reason"]
    assert "审批中" in reason
    assert "已审批通过" in reason


def test_add_members_batch_mixed_partial_success(env):
    """★ 混合：审批中的进、已完成的跳过 —— 部分成功（不整体回滚）。"""
    batch = _mk_batch(env)
    waiting = _mk_wf(env, "审批中的工单", status="workflow_manreviewing")
    done = _mk_wf(env, "已完成的工单", status="workflow_finish")

    result = reorder_service.add_members_batch(batch.id, [waiting.id, done.id], "rb", "rb")

    assert [a["workflow_id"] for a in result["added"]] == [waiting.id]
    assert [s["workflow_id"] for s in result["skipped"]] == [done.id]
    assert batch.items.count() == 1


# ==============================================================================
# 卡点语义：不变，但话术说清"得先等审批"
# ==============================================================================


def test_status_text_knows_manreviewing():
    """★ 审批中的工单在话术里要显示「审批中」，不能露出英文常量。"""
    assert _status_text("workflow_manreviewing") == "审批中"


def test_strict_still_blocks_on_manreviewing_predecessor(env):
    """★ strict 下审批中的前置成员**照样挡住**后面的工单（顺序语义不变）。"""
    batch = _mk_batch(env, policy="strict")
    first = _mk_wf(env, "第一个", status="workflow_manreviewing")
    second = _mk_wf(env, "第二个")
    ReleaseBatchItem.objects.create(batch=batch, workflow=first, seq=1)
    ReleaseBatchItem.objects.create(batch=batch, workflow=second, seq=2)

    result = check_gate(second)

    assert result.status == GATE_BLOCK
    assert "还在审批中" in result.reason
    assert ("wf#%s" % first.id) in result.reason


def test_permissive_does_not_block_on_manreviewing_predecessor(env):
    """permissive 只拦「正在执行中」的前置 ⇒ 审批中的不挡。"""
    batch = _mk_batch(env, policy="permissive")
    first = _mk_wf(env, "第一个", status="workflow_manreviewing")
    second = _mk_wf(env, "第二个")
    ReleaseBatchItem.objects.create(batch=batch, workflow=first, seq=1)
    ReleaseBatchItem.objects.create(batch=batch, workflow=second, seq=2)

    result = check_gate(second)

    assert result.status == GATE_PASS


def test_warn_note_mentions_waiting_review(env):
    """warn 只提示，但提示里也要说清哪个还在审批中。"""
    batch = _mk_batch(env, policy="warn")
    first = _mk_wf(env, "第一个", status="workflow_manreviewing")
    second = _mk_wf(env, "第二个")
    ReleaseBatchItem.objects.create(batch=batch, workflow=first, seq=1)
    ReleaseBatchItem.objects.create(batch=batch, workflow=second, seq=2)

    result = check_gate(second)

    assert result.status == GATE_PASS_NOTE
    assert "还在审批中" in result.reason


def test_manreviewing_member_is_movable(env):
    """审批中的成员**还没开始** ⇒ 顺序仍可调（与"已开始就锁定"的规则不冲突）。"""
    batch = _mk_batch(env)
    wf = _mk_wf(env, "审批中的工单", status="workflow_manreviewing")
    item = ReleaseBatchItem.objects.create(batch=batch, workflow=wf, seq=1)

    assert reorder_service.is_movable(item) is True


# ==============================================================================
# 看板 / 列表页
# ==============================================================================


def test_member_view_marks_waiting_review(env):
    """看板成员行：审批中的成员标 waiting_review，且**不算已锁定**（还能调序）。"""
    batch = _mk_batch(env)
    wf = _mk_wf(env, "审批中的工单", status="workflow_manreviewing")
    item = ReleaseBatchItem.objects.create(batch=batch, workflow=wf, seq=1)

    row = board_service.member_view(item, env["su"])

    assert row["waiting_review"] is True
    assert row["locked"] is False
    assert row["status_text"] == "审批中"


def test_member_view_review_pass_is_not_waiting_review(env):
    """已审批通过的成员不算 waiting_review（照旧给「去执行」）。"""
    batch = _mk_batch(env)
    wf = _mk_wf(env, "已过审的工单")
    item = ReleaseBatchItem.objects.create(batch=batch, workflow=wf, seq=1)

    row = board_service.member_view(item, env["su"])

    assert row["waiting_review"] is False
    assert row["locked"] is False


def test_detail_page_shows_approval_instead_of_execute_button(client, env):
    """★ 看板页：审批中的成员显示「审批中」，不给「去执行」按钮。"""
    user = _grant(env["su"], "view_releasebatch")
    client.force_login(user)
    batch = _mk_batch(env, name="审批中的批次")
    wf = _mk_wf(env, "审批中的工单", status="workflow_manreviewing")
    ReleaseBatchItem.objects.create(batch=batch, workflow=wf, seq=1)

    resp = client.get("/release_batch/detail/%s/" % batch.id)

    assert resp.status_code == 200
    body = resp.content.decode()
    assert "审批中" in body
    # 这个工单没有「去执行」链接（它还没到能执行的时候）
    assert ('href="/detail/%s/"' % wf.id) not in body
    # 「当前应执行」区要说清它还在审批中
    assert "审批通过并执行完成后才轮到下一个" in body


def test_list_page_marks_next_member_waiting_review(client, env):
    """★ 批次列表页「下一个该执行」列标出（审批中）。"""
    user = _grant(env["su"], "view_releasebatch")
    client.force_login(user)
    batch = _mk_batch(env, name="审批中的批次2")
    wf = _mk_wf(env, "审批中的工单", status="workflow_manreviewing")
    ReleaseBatchItem.objects.create(batch=batch, workflow=wf, seq=1)

    body = client.get("/release_batch/list/").content.decode()

    assert "（审批中）" in body


def test_next_item_is_the_manreviewing_member(env):
    """下一个该执行 = 批次内第一个未完成成员（审批中的也算未完成）。"""
    batch = _mk_batch(env)
    wf = _mk_wf(env, "审批中的工单", status="workflow_manreviewing")
    ReleaseBatchItem.objects.create(batch=batch, workflow=wf, seq=1)

    nxt = batch.next_item()

    assert nxt is not None
    assert nxt.workflow_id == wf.id
