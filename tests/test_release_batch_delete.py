# -*- coding: utf-8 -*-
"""上线批次 Phase 7 —— 删除批次的单测。

## CUSTOM-MODIFIED: 2026-12-29 新增 @ mavis
## 关联设计: docs/designs/2026-12-18_workflow-exec-order-design.md §5.6
## 关联变更: docs/changelogs/2026-12-29_release-batch-delete.md

覆盖：

* 删除语义：删批次 + 级联删成员，**工单本身不删**；
* 护栏：原因必填 / 有成员正在跑则拒绝删；
* 留痕存活：批次删了留痕还在（``batch_id`` 置空、``batch_name`` 快照保留）；
* 权限：独立的 ``delete_releasebatch``，与 ``change_releasebatch`` 分开；
* 视图：端点、跳转、错误提示；
* 页面：列表页行内按钮 / 看板工具栏按钮，按权限显隐；
* 通知：批次被删除 ⇒ 通知工单提交人。
"""

from unittest.mock import patch

import pytest
from django.contrib.auth.models import Permission
from django.core.exceptions import PermissionDenied

from sql.extensions.release_batch.models import (
    ReleaseBatch,
    ReleaseBatchItem,
    ReleaseBatchLog,
)
from sql.extensions.release_batch.services import notify as notify_service
from sql.extensions.release_batch.services import reorder as reorder_service
from sql.models import Instance, ResourceGroup, SqlWorkflow, SqlWorkflowContent, Users

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _rb_env(settings):
    """单测环境：打开功能总开关 + 挂上 release_batch 路由（同其它 Phase）。"""
    settings.CUSTOM_RELEASE_BATCH_ENABLED = True
    settings.ROOT_URLCONF = "sql.extensions.release_batch.urls_for_tests"


@pytest.fixture
def env():
    inst = Instance.objects.create(
        instance_name="rb_p7_mysql", type="master", db_type="mysql",
        host="127.0.0.1", port=3306, user="u", password="p",
    )
    grp = ResourceGroup.objects.create(group_name="rb_p7_grp")
    su = Users.objects.create(username="rb_p7_su", display="超管", is_superuser=True)
    other = Users.objects.create(username="rb_p7_other", display="别人")
    return dict(inst=inst, grp=grp, su=su, other=other)


def _grant(user, codename):
    """授一个业务权限码。"""
    from django.contrib.contenttypes.models import ContentType

    ct, _ = ContentType.objects.get_or_create(app_label="sql", model="permission")
    perm, _ = Permission.objects.get_or_create(
        codename=codename, content_type=ct, defaults={"name": codename}
    )
    user.user_permissions.add(perm)
    return Users.objects.get(pk=user.pk)


def _mk_wf(env, name, status="workflow_review_pass", engineer=None):
    who = engineer or env["su"].username
    wf = SqlWorkflow.objects.create(
        workflow_name=name,
        group_id=env["grp"].group_id, group_name=env["grp"].group_name,
        engineer=who, engineer_display="rb",
        audit_auth_groups="", status=status,
        syntax_type=2, is_backup=0,
        instance=env["inst"], db_name="rb_p7_db",
    )
    SqlWorkflowContent.objects.create(
        workflow=wf, sql_content="select 1;", review_content="[]"
    )
    return wf


def _mk_plain_user(env, username):
    """非超管用户。

    ★ 超管对所有权限短路（``has_perm`` 直接返回 True）⇒
      **权限显隐的用例必须用非超管**，否则测的是超管而不是权限。
    """
    return Users.objects.create(username=username, display=username)


def _mk_batch(env, name="rb_p7 批次", created_by=None, **kw):
    base = dict(
        name=name,
        group_id=env["grp"].group_id,
        created_by=created_by or env["su"].username,
        created_by_display="创建人",
    )
    base.update(kw)
    return ReleaseBatch.objects.create(**base)


def _add_raw(env, batch, workflow):
    """直接建一个成员（绕过 add_member 的状态校验）。"""
    last = (
        ReleaseBatchItem.objects.filter(batch_id=batch.id)
        .order_by("-seq")
        .first()
    )
    seq = (last.seq + 1) if last else 1
    return ReleaseBatchItem.objects.create(
        batch=batch, workflow=workflow, seq=seq
    )


# ==============================================================================
# 删除语义
# ==============================================================================


def test_delete_batch_removes_batch_and_items(env):
    """删除批次 ⇒ 批次行与成员行都没了。"""
    batch = _mk_batch(env)
    wf = _mk_wf(env, "wf1")
    _add_raw(env, batch, wf)

    result = reorder_service.delete_batch(batch.id, "建错了", "u", "U")

    assert result["member_count"] == 1
    assert result["workflow_ids"] == [wf.id]
    assert not ReleaseBatch.objects.filter(pk=batch.id).exists()
    assert not ReleaseBatchItem.objects.filter(batch_id=batch.id).exists()


def test_delete_batch_keeps_workflow(env):
    """★ 工单本身**不删** —— 删批次只是取消编排，工单与执行历史原样保留。"""
    batch = _mk_batch(env)
    wf = _mk_wf(env, "wf1")
    _add_raw(env, batch, wf)

    reorder_service.delete_batch(batch.id, "建错了", "u", "U")

    assert SqlWorkflow.objects.filter(pk=wf.id).exists()
    assert SqlWorkflowContent.objects.filter(workflow_id=wf.id).exists()


def test_delete_empty_batch(env):
    """空批次也能删。"""
    batch = _mk_batch(env)

    result = reorder_service.delete_batch(batch.id, "空的", "u", "U")

    assert result["member_count"] == 0
    assert not ReleaseBatch.objects.filter(pk=batch.id).exists()


# ==============================================================================
# 护栏
# ==============================================================================


def test_delete_requires_reason(env):
    """删除原因必填 —— 空原因 ⇒ 拒绝，批次还在。"""
    batch = _mk_batch(env)

    with pytest.raises(reorder_service.BatchOperationError) as exc:
        reorder_service.delete_batch(batch.id, "   ", "u", "U")

    assert "原因" in str(exc.value)
    assert ReleaseBatch.objects.filter(pk=batch.id).exists()


@pytest.mark.parametrize(
    "status",
    ["workflow_queuing", "workflow_timingtask", "workflow_executing"],
)
def test_delete_rejects_running_member(env, status):
    """★ 有成员正在排队 / 定时 / 执行中 ⇒ 拒绝删批次。"""
    batch = _mk_batch(env)
    wf = _mk_wf(env, "wf1", status=status)
    _add_raw(env, batch, wf)

    with pytest.raises(reorder_service.BatchOperationError) as exc:
        reorder_service.delete_batch(batch.id, "清理", "u", "U")

    assert "正在执行" in str(exc.value)
    assert "wf#%s" % wf.id in str(exc.value)
    assert ReleaseBatch.objects.filter(pk=batch.id).exists()
    assert ReleaseBatchItem.objects.filter(batch_id=batch.id).exists()


@pytest.mark.parametrize(
    "status",
    [
        "workflow_review_pass",
        "workflow_manreviewing",
        "workflow_finish",
        "workflow_exception",
        "workflow_abort",
    ],
)
def test_delete_allows_finished_or_pending_member(env, status):
    """已结束 / 未开始的成员**不挡**删除（只有正在跑的挡）。"""
    batch = _mk_batch(env)
    wf = _mk_wf(env, "wf1", status=status)
    _add_raw(env, batch, wf)

    reorder_service.delete_batch(batch.id, "清理", "u", "U")

    assert not ReleaseBatch.objects.filter(pk=batch.id).exists()


# ==============================================================================
# 留痕存活
# ==============================================================================


def test_delete_log_survives_batch_deletion(env):
    """★ 留痕在批次被删后**活下来**（batch_id 置空 + 批次名快照）。"""
    batch = _mk_batch(env, name="要删的批次")
    wf = _mk_wf(env, "wf1")
    _add_raw(env, batch, wf)

    reorder_service.delete_batch(batch.id, "名字写错了", "rb_p7_su", "超管")

    log = ReleaseBatchLog.objects.filter(operation_type="delete").first()
    assert log is not None
    assert log.batch_id is None
    assert log.batch_name == "要删的批次"
    assert "名字写错了" in log.operation_info
    assert "wf#%s" % wf.id in log.operation_info
    assert log.operator == "rb_p7_su"


def test_existing_logs_not_lost_by_delete(env):
    """删批次**不影响**其它批次的留痕。"""
    batch1 = _mk_batch(env, name="批次一")
    batch2 = _mk_batch(env, name="批次二")
    # 走真实服务加成员 ⇒ 才会写一条 add_item 留痕
    reorder_service.add_member(
        batch1.id, _mk_wf(env, "wf1").id, "u", "U", ""
    )

    before = ReleaseBatchLog.objects.count()
    reorder_service.delete_batch(batch2.id, "清理", "u", "U")

    assert ReleaseBatchLog.objects.count() == before + 1
    assert ReleaseBatchLog.objects.filter(batch_id=batch1.id).exists()


def test_log_batch_name_snapshot_written(env):
    """普通留痕也带批次名快照（不只删除留痕）。"""
    batch = _mk_batch(env, name="批次一")

    reorder_service.add_member(
        batch.id, _mk_wf(env, "wf1").id, "u", "U", ""
    )

    log = ReleaseBatchLog.objects.filter(operation_type="add_item").first()
    assert log is not None
    assert log.batch_name == "批次一"


# ==============================================================================
# 权限
# ==============================================================================


def test_delete_view_requires_permission(rf, env):
    """无 delete_releasebatch ⇒ PermissionDenied。"""
    from sql.extensions.release_batch import views as rb_views

    request = rf.post("/release_batch/1/delete/")
    request.user = env["other"]
    with pytest.raises(PermissionDenied):
        rb_views.delete(request, 1)


def test_change_permission_alone_cannot_delete(rf, env):
    """★ 只给 change_releasebatch（能调序）**不能**删批次 —— 权限是分开的。

    这里**直接调视图函数**而不是走 HTTP 403：平台 403 错误页的渲染链会掐断
    MySQL 连接（既有缺陷，见 docs/changelogs/2026-12-10_ddl-sync-error-message-real-reason.md），
    走 HTTP 会把断言变成 500。
    """
    from sql.extensions.release_batch import views as rb_views

    # 非超管（超管对所有权限短路 ⇒ 测不出权限隔离）
    user = _mk_plain_user(env, "rb_p7_chg")
    user = _grant(user, "change_releasebatch")
    batch = _mk_batch(env, created_by=user.username)

    request = rf.post("/release_batch/%s/delete/" % batch.id, {"reason": "试试"})
    request.user = user
    with pytest.raises(PermissionDenied):
        rb_views.delete(request, batch.id)

    assert ReleaseBatch.objects.filter(pk=batch.id).exists()


# ==============================================================================
# 视图端点
# ==============================================================================


def test_delete_view_deletes_and_redirects_to_list(client, env):
    """视图端点：删除 ⇒ 批次没了 + 跳回列表页（看板已不存在）。"""
    user = _grant(env["su"], "delete_releasebatch")
    client.force_login(user)
    batch = _mk_batch(env)
    wf = _mk_wf(env, "wf1")
    _add_raw(env, batch, wf)

    with patch.object(notify_service, "notify_for_release_batch"):
        resp = client.post(
            "/release_batch/%s/delete/" % batch.id,
            {"reason": "建错了"},
            HTTP_HOST="127.0.0.1",
        )

    assert resp.status_code == 302
    assert "/release_batch/list/" in resp["Location"]
    assert "msg=" in resp["Location"]
    assert not ReleaseBatch.objects.filter(pk=batch.id).exists()
    assert SqlWorkflow.objects.filter(pk=wf.id).exists()


def test_delete_view_requires_reason(client, env):
    """视图层也拦空原因（不能只靠服务端）。"""
    user = _grant(env["su"], "delete_releasebatch")
    client.force_login(user)
    batch = _mk_batch(env)

    resp = client.post(
        "/release_batch/%s/delete/" % batch.id,
        {"reason": ""},
        HTTP_HOST="127.0.0.1",
    )

    assert resp.status_code == 302
    assert "err=" in resp["Location"]
    assert ReleaseBatch.objects.filter(pk=batch.id).exists()


def test_delete_view_rejects_running_batch(client, env):
    """在跑的批次删不掉 ⇒ 跳回看板并带错误提示。"""
    user = _grant(env["su"], "delete_releasebatch")
    client.force_login(user)
    batch = _mk_batch(env)
    wf = _mk_wf(env, "wf1", status="workflow_executing")
    _add_raw(env, batch, wf)

    resp = client.post(
        "/release_batch/%s/delete/" % batch.id,
        {"reason": "清理"},
        HTTP_HOST="127.0.0.1",
    )

    assert resp.status_code == 302
    assert "err=" in resp["Location"]
    assert ReleaseBatch.objects.filter(pk=batch.id).exists()


def test_delete_view_invisible_batch_is_404(client, env):
    """看不见的批次 ⇒ 404（不泄露"存在但无权"）。"""
    user = _grant(env["su"], "delete_releasebatch")
    # 去掉超管身份 + 批次不属于他 ⇒ 不可见
    user.is_superuser = False
    user.save()
    client.force_login(user)
    batch = _mk_batch(env, created_by="rb_p7_other")

    resp = client.post(
        "/release_batch/%s/delete/" % batch.id,
        {"reason": "清理"},
        HTTP_HOST="127.0.0.1",
    )

    assert resp.status_code == 404
    assert ReleaseBatch.objects.filter(pk=batch.id).exists()


# ==============================================================================
# 页面
# ==============================================================================


def test_list_page_shows_delete_button_with_permission(client, env):
    """列表页：有 delete_releasebatch ⇒ 出现删除按钮。"""
    user = _mk_plain_user(env, "rb_p7_viewer")
    user = _grant(user, "view_releasebatch")
    user = _grant(user, "delete_releasebatch")
    client.force_login(user)
    batch = _mk_batch(env, name="可删批次", created_by=user.username)

    resp = client.get("/release_batch/list/", HTTP_HOST="127.0.0.1")
    content = resp.content.decode("utf-8")

    assert resp.status_code == 200
    assert "可删批次" in content
    assert "/release_batch/%s/delete/" % batch.id in content
    assert "rbDeleteBatch" in content
    # CUSTOM-MODIFIED: 2026-12-29 确认弹窗必须写明「不可撤销」@ mavis
    # 关联: docs/changelogs/2026-12-29_release-batch-delete-hardening.md §2.1
    assert "此操作不可撤销。" in content


def test_list_page_hides_delete_button_without_permission(client, env):
    """★ 列表页：无 delete_releasebatch ⇒ 删除按钮整个不渲染。"""
    user = _mk_plain_user(env, "rb_p7_viewer2")
    user = _grant(user, "view_releasebatch")
    client.force_login(user)
    batch = _mk_batch(env, name="不可删批次", created_by=user.username)

    resp = client.get("/release_batch/list/", HTTP_HOST="127.0.0.1")
    content = resp.content.decode("utf-8")

    assert resp.status_code == 200
    assert "不可删批次" in content
    assert "/release_batch/%s/delete/" % batch.id not in content
    assert "rb-del-reason-%s" % batch.id not in content
    # 无权限时**连 JS 都不渲染**（同 Phase 5 的约定）
    assert "rbDeleteBatch" not in content
    # 无权限 ⇒ 页面里也不该出现删除提示文案
    assert "不可撤销" not in content


def test_board_page_shows_delete_button_with_permission(client, env):
    """看板：有 delete_releasebatch ⇒ 出现「删除批次」按钮。"""
    user = _mk_plain_user(env, "rb_p7_viewer3")
    user = _grant(user, "view_releasebatch")
    user = _grant(user, "delete_releasebatch")
    client.force_login(user)
    batch = _mk_batch(env, created_by=user.username)

    resp = client.get("/release_batch/detail/%s/" % batch.id, HTTP_HOST="127.0.0.1")
    content = resp.content.decode("utf-8")

    assert resp.status_code == 200
    assert "删除批次" in content
    assert "/release_batch/%s/delete/" % batch.id in content
    # CUSTOM-MODIFIED: 2026-12-29 确认弹窗必须写明「不可撤销」@ mavis
    # 关联: docs/changelogs/2026-12-29_release-batch-delete-hardening.md §2.1
    assert "此操作不可撤销。" in content


def test_board_page_hides_delete_button_without_permission(client, env):
    """★ 看板：无 delete_releasebatch ⇒ 删除按钮不渲染。"""
    user = _mk_plain_user(env, "rb_p7_viewer4")
    user = _grant(user, "view_releasebatch")
    client.force_login(user)
    batch = _mk_batch(env, created_by=user.username)

    resp = client.get("/release_batch/detail/%s/" % batch.id, HTTP_HOST="127.0.0.1")
    content = resp.content.decode("utf-8")

    assert resp.status_code == 200
    # 断言用 URL 与 hidden input，而不是按钮文字 ——
    # 页面底部的 JS 注释里也出现了「删除批次」四个字，按钮文字断言会误判
    assert "/release_batch/%s/delete/" % batch.id not in content
    assert "rb-del-reason-%s" % batch.id not in content
    # 无权限时**连 JS 都不渲染**（同 Phase 5 的约定）
    assert "rbDeleteBatch" not in content
    # 无权限 ⇒ 页面里也不该出现删除提示文案
    assert "不可撤销" not in content


# ==============================================================================
# 删除确认加固（不可撤销提示）
# ==============================================================================


def _rb_prompt_js(html):
    """从页面 HTML 里取出 ``rbDeleteBatch`` 函数的 JS 源码。

    列表页与看板各有一份**同样的**函数 ⇒ 用它比对两处文案是否漂移。
    """
    start = html.find("function rbDeleteBatch(")
    assert start != -1, "页面里没有 rbDeleteBatch"
    end = html.find("</script>", start)
    assert end != -1, "rbDeleteBatch 没有正常闭合"
    return html[start:end]


def test_delete_prompt_identical_on_both_entries(client, env):
    """★ 两个入口的确认弹窗文案必须**逐字一致**（防两处漂移）。"""
    user = _mk_plain_user(env, "rb_p7_viewer5")
    user = _grant(user, "view_releasebatch")
    user = _grant(user, "delete_releasebatch")
    client.force_login(user)
    batch = _mk_batch(env, created_by=user.username)

    list_html = client.get("/release_batch/list/", HTTP_HOST="127.0.0.1").content.decode("utf-8")
    board_html = client.get(
        "/release_batch/detail/%s/" % batch.id, HTTP_HOST="127.0.0.1"
    ).content.decode("utf-8")

    list_js = _rb_prompt_js(list_html)
    board_js = _rb_prompt_js(board_html)
    assert list_js == board_js, "列表页与看板的删除弹窗文案不一致"
    assert "此操作不可撤销。" in list_js


def test_delete_success_message_says_irreversible(client, env):
    """★ 删除后的提示要说清：删了哪个批次、几个工单、撤不回来了。"""
    from urllib.parse import unquote

    user = _grant(env["su"], "delete_releasebatch")
    client.force_login(user)
    batch = _mk_batch(env, name="待删批次")

    resp = client.post(
        "/release_batch/%s/delete/" % batch.id,
        {"reason": "建错了"},
        HTTP_HOST="127.0.0.1",
    )

    assert resp.status_code == 302
    assert "msg=" in resp["Location"]
    msg = unquote(resp["Location"].split("msg=", 1)[1])
    assert "待删批次" in msg
    assert "删除不可撤销" in msg


# ==============================================================================
# 通知
# ==============================================================================


def test_delete_sends_notification(env):
    """批次被删除 ⇒ 通知工单提交人（内容含批次名与工单号）。"""
    batch = _mk_batch(env, name="要删的批次")
    wf = _mk_wf(env, "wf1", engineer="rb_p7_other")
    _add_raw(env, batch, wf)

    recipients, cc = notify_service.member_recipients(batch)
    assert [u.username for u in recipients] == ["rb_p7_other"]

    captured = {}

    def _capture(event):
        captured["event"] = event

    with patch.object(notify_service, "notify_for_release_batch", _capture):
        notify_service.notify_deleted(
            "要删的批次", [wf.id], "清理", recipients, cc, "rb_p7_su", "超管"
        )

    event = captured["event"]
    assert event.event == "deleted"
    assert "要删的批次" in event.content
    assert "wf#%s" % wf.id in event.content
    assert "清理" in event.content


def test_member_recipients_includes_creator(env):
    """收件人 = 工单提交人 + 批次创建人（创建人不在成员里时也要算上）。"""
    batch = _mk_batch(env, created_by="rb_p7_other")
    wf = _mk_wf(env, "wf1", engineer="rb_p7_su")
    _add_raw(env, batch, wf)

    recipients, cc = notify_service.member_recipients(batch)

    assert "rb_p7_su" in [u.username for u in recipients]
    assert "rb_p7_other" in [u.username for u in cc]
