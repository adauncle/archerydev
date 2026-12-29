# -*- coding: utf-8 -*-
"""上线批次 —— 作废成员（人工终止的工单）语义的单测。

## CUSTOM-MODIFIED: 2026-12-29 新增 @ mavis
## 关联变更: docs/changelogs/2026-12-29_release-batch-void-member.md

背景：工单被**人工终止**（``workflow_abort``）后，用户会**重提**一张新单。
作废的旧单还留在批次里，被当成了"活着的成员"⇒ 移除被拒、批次显示「有异常」、
进度收不了口、卡点永久挡住后面的工单、「下一个该执行」会推到作废单上。

本文件逐条钉住修正后的语义，并守住「执行异常仍要挡」这条边界。
"""

import pytest
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType

from sql.extensions.release_batch.models import (
    ReleaseBatch,
    ReleaseBatchItem,
    ReleaseBatchLog,
)
from sql.extensions.release_batch.services import gate as gate_service
from sql.extensions.release_batch.services import reorder as reorder_service
from sql.models import Instance, ResourceGroup, SqlWorkflow, SqlWorkflowContent, Users

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _rb_env(settings):
    settings.CUSTOM_RELEASE_BATCH_ENABLED = True
    settings.ROOT_URLCONF = "sql.extensions.release_batch.urls_for_tests"


@pytest.fixture
def env():
    inst = Instance.objects.create(
        instance_name="rb_void_mysql", type="master", db_type="mysql",
        host="127.0.0.1", port=3306, user="u", password="p",
    )
    grp = ResourceGroup.objects.create(group_name="rb_void_grp")
    su = Users.objects.create(username="rb_void_su", display="超管", is_superuser=True)
    return dict(inst=inst, grp=grp, su=su)


def _grant(user, codename):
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
        instance=env["inst"], db_name="rb_void_db",
    )
    SqlWorkflowContent.objects.create(
        workflow=wf, sql_content="select 1;", review_content="[]"
    )
    return wf


def _mk_batch(env, name="rb_void 批次", created_by=None):
    return ReleaseBatch.objects.create(
        name=name,
        group_id=env["grp"].group_id,
        created_by=created_by or env["su"].username,
        created_by_display="创建人",
    )


def _mk_item(batch, wf, seq):
    return ReleaseBatchItem.objects.create(batch=batch, workflow=wf, seq=seq)


# ==============================================================================
# 1. 可移出批次（原症状 1）
# ==============================================================================


def test_void_member_can_be_removed(env):
    """★ 作废（人工终止）的成员可以移出批次，工单本身还在。"""
    batch = _mk_batch(env)
    void_wf = _mk_wf(env, "作废的单", status="workflow_abort")
    item = _mk_item(batch, void_wf, 1)

    reorder_service.remove_member(batch.id, item.id, "rb_void_su")

    assert not ReleaseBatchItem.objects.filter(pk=item.id).exists()
    assert SqlWorkflow.objects.filter(pk=void_wf.id).exists()


def test_void_member_not_movable(env):
    """★ 作废的成员**不可调序**（它不需要位置），但可移出 —— 两个判定要分开。"""
    batch = _mk_batch(env)
    void_wf = _mk_wf(env, "作废的单", status="workflow_abort")
    item = _mk_item(batch, void_wf, 1)

    assert reorder_service.is_movable(item) is False
    assert reorder_service.is_removable(item) is True


def test_running_member_still_not_removable(env):
    """★ 正在跑的成员仍然不能移出（边界不能松）。"""
    batch = _mk_batch(env)
    wf = _mk_wf(env, "在跑的单", status="workflow_executing")
    item = _mk_item(batch, wf, 1)

    assert reorder_service.is_movable(item) is False
    assert reorder_service.is_removable(item) is False
    with pytest.raises(reorder_service.BatchOperationError):
        reorder_service.remove_member(batch.id, item.id, "rb_void_su")


def test_remove_refuse_message_is_accurate(env):
    """★ 移除被拒的文案要按状态说准，不能一律说"已经开始执行"。"""
    batch = _mk_batch(env)
    exc_wf = _mk_wf(env, "异常的单", status="workflow_exception")
    item = _mk_item(batch, exc_wf, 1)

    msg = reorder_service.remove_refuse_message(item)
    assert "执行异常" in msg
    assert "已经开始执行" not in msg


# ==============================================================================
# 2. 不挡卡点（原症状 5 —— 最严重的一条）
# ==============================================================================


def test_void_member_does_not_block_gate(env):
    """★ strict 下，作废的前置成员**不挡**后面的工单。"""
    batch = _mk_batch(env)
    void_wf = _mk_wf(env, "作废的单", status="workflow_abort")
    _mk_item(batch, void_wf, 1)
    next_wf = _mk_wf(env, "下一张", status="workflow_review_pass")
    _mk_item(batch, next_wf, 2)

    result = gate_service.check_gate(next_wf)

    assert result.status == gate_service.GATE_PASS, result.reason
    assert not result.blocking


def test_exception_member_still_blocks_gate(env):
    """★ 边界：执行异常的前置成员**仍然挡**（它要人处理，不是作废）。"""
    batch = _mk_batch(env)
    exc_wf = _mk_wf(env, "异常的单", status="workflow_exception")
    _mk_item(batch, exc_wf, 1)
    next_wf = _mk_wf(env, "下一张", status="workflow_review_pass")
    _mk_item(batch, next_wf, 2)

    result = gate_service.check_gate(next_wf)

    assert result.status == gate_service.GATE_BLOCK
    assert [m.workflow_id for m in result.blocking] == [exc_wf.id]


def test_pending_member_still_blocks_gate(env):
    """★ 边界：审批中的前置成员仍然挡（Phase 6 的语义不变）。"""
    batch = _mk_batch(env)
    wait_wf = _mk_wf(env, "审批中的", status="workflow_manreviewing")
    _mk_item(batch, wait_wf, 1)
    next_wf = _mk_wf(env, "下一张", status="workflow_review_pass")
    _mk_item(batch, next_wf, 2)

    result = gate_service.check_gate(next_wf)

    assert result.status == gate_service.GATE_BLOCK


# ==============================================================================
# 3. 批次状态 / 进度（原症状 2、3）
# ==============================================================================


def test_void_member_does_not_make_batch_exception(env):
    """★ 批次里有作废成员时，状态**不是**「有异常」。"""
    batch = _mk_batch(env)
    _mk_item(batch, _mk_wf(env, "审批中的", status="workflow_manreviewing"), 1)
    _mk_item(batch, _mk_wf(env, "作废的单", status="workflow_abort"), 2)
    _mk_item(batch, _mk_wf(env, "重提的单", status="workflow_manreviewing"), 3)

    assert batch.derive_status() == "pending"


def test_exception_member_still_makes_batch_exception(env):
    """★ 边界：执行异常仍然让批次显示「有异常」。"""
    batch = _mk_batch(env)
    _mk_item(batch, _mk_wf(env, "异常的单", status="workflow_exception"), 1)

    assert batch.derive_status() == "exception"


def test_void_member_excluded_from_progress(env):
    """★ 进度分母不含作废成员（否则永远凑不齐）。"""
    batch = _mk_batch(env)
    _mk_item(batch, _mk_wf(env, "审批中的", status="workflow_manreviewing"), 1)
    _mk_item(batch, _mk_wf(env, "作废的单", status="workflow_abort"), 2)
    _mk_item(batch, _mk_wf(env, "重提的单", status="workflow_manreviewing"), 3)

    counts = batch.item_status_counts()
    assert counts["total"] == 3
    assert counts["void"] == 1
    assert counts["effective"] == 2
    assert batch.progress() == (0, 2)


def test_finished_batch_with_void_member_is_finished(env):
    """★ 边界：有效的都完成了 ⇒ 批次「已完成」（作废的不进分母）。"""
    batch = _mk_batch(env)
    _mk_item(batch, _mk_wf(env, "跑完的", status="workflow_finish"), 1)
    _mk_item(batch, _mk_wf(env, "作废的单", status="workflow_abort"), 2)

    assert batch.derive_status() == "finished"
    assert batch.progress() == (1, 1)


# ==============================================================================
# 4. 「下一个该执行」（原症状 4）
# ==============================================================================


def test_next_item_skips_void_member(env):
    """★ 作废的成员不会被推成「下一个该执行」。"""
    batch = _mk_batch(env)
    _mk_item(batch, _mk_wf(env, "跑完的", status="workflow_finish"), 1)
    _mk_item(batch, _mk_wf(env, "作废的单", status="workflow_abort"), 2)
    next_wf = _mk_wf(env, "重提的单", status="workflow_review_pass")
    _mk_item(batch, next_wf, 3)

    nxt = batch.next_item()
    assert nxt is not None
    assert nxt.workflow_id == next_wf.id


# ==============================================================================
# 5. 页面显示（原症状 6、7）
# ==============================================================================


def _mk_plain_user(env, username):
    """非超管用户（超管对所有权限短路 ⇒ 权限显隐用例必须用非超管）。"""
    return Users.objects.create(username=username, display=username)


def test_board_shows_terminated_not_executed(client, env):
    """★ 看板执行列对作废成员显示「已终止」，不是「已执行」。

    这里用**超管**：要看到成员行（不被跨组打码）必须有工单查看权，
    而这个用例验的是**显示**，不是权限显隐。
    """
    client.force_login(env["su"])
    batch = _mk_batch(env)
    void_wf = _mk_wf(env, "作废的单", status="workflow_abort")
    _mk_item(batch, void_wf, 1)

    resp = client.get("/release_batch/detail/%s/" % batch.id, HTTP_HOST="127.0.0.1")
    content = resp.content.decode("utf-8")

    assert resp.status_code == 200
    assert "已终止" in content
    # 这一行的执行列不能是「已执行」
    import re

    rows = re.findall(r"<tr[^>]*>(.*?)</tr>", content, re.S)
    void_row = [tr for tr in rows if "wf#%s" % void_wf.id in tr]
    assert void_row, "没找到作废成员那一行"
    assert "已终止" in void_row[0]
    assert "已执行" not in void_row[0]


def test_board_void_member_has_no_bypass_control(client, env):
    """★ 作废成员不给插队控件（给一张作废的单插队毫无意义）。"""
    client.force_login(env["su"])
    batch = _mk_batch(env)
    void_wf = _mk_wf(env, "作废的单", status="workflow_abort")
    _mk_item(batch, void_wf, 1)
    alive_wf = _mk_wf(env, "正常的单", status="workflow_review_pass")
    _mk_item(batch, alive_wf, 2)

    resp = client.get("/release_batch/detail/%s/" % batch.id, HTTP_HOST="127.0.0.1")
    content = resp.content.decode("utf-8")

    assert "不可插队" in content
    # 正常的成员仍然有插队控件
    assert "插队原因（必填）" in content


def test_board_warns_about_void_members(client, env):
    """★ 看板给出作废成员提示，说明它们不计入进度。"""
    user = _mk_plain_user(env, "rb_void_viewer3")
    user = _grant(user, "view_releasebatch")
    client.force_login(user)
    batch = _mk_batch(env, created_by=user.username)
    _mk_item(batch, _mk_wf(env, "作废的单", status="workflow_abort"), 1)

    resp = client.get("/release_batch/detail/%s/" % batch.id, HTTP_HOST="127.0.0.1")
    content = resp.content.decode("utf-8")

    assert "人工终止" in content
    assert "不计入进度" in content


def test_list_page_progress_excludes_void(client, env):
    """★ 列表页进度分母不含作废成员。"""
    user = _mk_plain_user(env, "rb_void_viewer4")
    user = _grant(user, "view_releasebatch")
    client.force_login(user)
    batch = _mk_batch(env, created_by=user.username)
    _mk_item(batch, _mk_wf(env, "审批中的", status="workflow_manreviewing"), 1)
    _mk_item(batch, _mk_wf(env, "作废的单", status="workflow_abort"), 2)

    resp = client.get("/release_batch/list/", HTTP_HOST="127.0.0.1")
    content = resp.content.decode("utf-8")

    assert resp.status_code == 200
    assert "0/1 已完成" in content
    assert "1 个已终止" in content


# ==============================================================================
# 6. 留痕
# ==============================================================================


def test_remove_void_member_writes_log(env):
    """移出作废成员照常写留痕（remove_item）。"""
    batch = _mk_batch(env)
    void_wf = _mk_wf(env, "作废的单", status="workflow_abort")
    item = _mk_item(batch, void_wf, 1)

    reorder_service.remove_member(batch.id, item.id, "rb_void_su", "超管", "作废清理")

    logs = ReleaseBatchLog.objects.filter(batch=batch, operation_type="remove_item")
    assert logs.count() == 1
    assert str(void_wf.id) in logs.first().operation_info
