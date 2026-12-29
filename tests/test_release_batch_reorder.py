# -*- coding: utf-8 -*-
"""上线批次 Phase 2 —— 调序 / 插队 / 加成员 / 留痕 / 通知 的单测。

## CUSTOM-MODIFIED: 2026-12-28 新增 @ mavis
## 关联设计: docs/designs/2026-12-18_workflow-exec-order-design.md §5.1 / §5.2 / §5.3 / §5.4 / §5.5
## 关联规划: docs/designs/2026-12-18_workflow-exec-order-dev-plan.md §4
## 关联变更: docs/changelogs/2026-12-28_workflow-exec-order-phase2.md

覆盖：

* 加成员：追加到队尾 / 已在别的批次拒绝 / 状态不对拒绝 / 批次已中止拒绝；
* 调序：整段重排后 seq 连续 1..N / 已开始的成员拒绝 / 目标越界拒绝 /
  **已开始的成员 seq 永远不变**；
* 移除成员：移除后整段重排 / 已开始的成员拒绝；
* 插队豁免：**原因必填** / 可撤销；
* 中止批次 / 变更卡点强度；
* **事务原子性**：失败的操作不落库（seq 不变、无留痕）；
* 通知：收件人 / 文案 / 开关默认开、显式关时静默。
"""

from unittest.mock import patch

import pytest
from django.contrib.auth.models import Permission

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
    """单测环境：打开功能总开关 + 挂上 release_batch 路由（同 Phase 1）。"""
    settings.CUSTOM_RELEASE_BATCH_ENABLED = True
    settings.ROOT_URLCONF = "sql.extensions.release_batch.urls_for_tests"


@pytest.fixture
def env():
    inst = Instance.objects.create(
        instance_name="rb_p2_mysql", type="master", db_type="mysql",
        host="127.0.0.1", port=3306, user="u", password="p",
    )
    grp = ResourceGroup.objects.create(group_name="rb_p2_grp")
    su = Users.objects.create(username="rb_p2_su", display="超管", is_superuser=True)
    other = Users.objects.create(username="rb_p2_other", display="别人")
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
        instance=env["inst"], db_name="rb_p2_db",
    )
    SqlWorkflowContent.objects.create(
        workflow=wf, sql_content="select 1;", review_content="[]"
    )
    return wf


def _mk_batch(env, name="rb_p2 批次", created_by=None, **kw):
    base = dict(
        name=name,
        group_id=env["grp"].group_id,
        created_by=created_by or env["su"].username,
        created_by_display="创建人",
    )
    base.update(kw)
    return ReleaseBatch.objects.create(**base)


def _seqs(batch_id):
    """批次内 (seq, workflow_id) 列表。"""
    return [
        (i.seq, i.workflow_id)
        for i in ReleaseBatchItem.objects.filter(batch_id=batch_id).order_by("seq")
    ]


def _add(env, batch, workflow):
    """加一个成员（走真实服务）。"""
    return reorder_service.add_member(
        batch.id, workflow.id, "rb_p2_su", "超管", ""
    )["item"]


def _add_raw(env, batch, workflow):
    """直接建一个成员（**绕过** add_member 的状态校验）。

    现实场景：成员是工单「已审批通过」时加进来的，之后才开始执行。
    测试"已开始"的成员必须这样建 —— ``add_member`` 本来就该拒绝这种工单。
    """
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
# 加成员
# ==============================================================================


def test_add_member_appends_to_tail(env):
    """加成员 ⇒ 追加到队尾 + 写留痕。"""
    batch = _mk_batch(env)
    wf1 = _mk_wf(env, "wf1")
    wf2 = _mk_wf(env, "wf2")

    _add(env, batch, wf1)
    item = _add(env, batch, wf2)

    assert item.seq == 2
    assert _seqs(batch.id) == [(1, wf1.id), (2, wf2.id)]
    logs = list(batch.logs.all())
    assert len(logs) == 2
    assert logs[0].operation_type == "add_item"


def test_add_member_rejects_duplicate_batch(env):
    """一个工单最多属于一个批次 ⇒ 拒绝并说明所在批次。"""
    batch1 = _mk_batch(env, name="批次一")
    batch2 = _mk_batch(env, name="批次二")
    wf = _mk_wf(env, "wf1")
    _add(env, batch1, wf)

    with pytest.raises(reorder_service.BatchOperationError) as exc:
        reorder_service.add_member(batch2.id, wf.id, "u", "U", "")
    assert "批次一" in str(exc.value)
    assert ReleaseBatchItem.objects.filter(workflow_id=wf.id).count() == 1


def test_add_member_rejects_bad_status(env):
    """只加「审批中」或「已审批通过、尚未执行」的工单（2026-12-29 放宽，见 Phase 6）。"""
    batch = _mk_batch(env)
    wf = _mk_wf(env, "wf1", status="workflow_executing")

    with pytest.raises(reorder_service.BatchOperationError) as exc:
        reorder_service.add_member(batch.id, wf.id, "u", "U", "")
    # 工单状态的显示名走 i18n（dev 上是中文"执行中"）⇒ 断言文案里稳定的那部分
    assert "已审批通过" in str(exc.value)
    assert "wf#%s" % wf.id in str(exc.value)


def test_add_member_rejects_aborted_batch(env):
    """批次已中止 ⇒ 不能再加工单。"""
    batch = _mk_batch(env)
    wf = _mk_wf(env, "wf1")
    reorder_service.abort_batch(batch.id, "出问题", "u", "U")

    with pytest.raises(reorder_service.BatchOperationError):
        reorder_service.add_member(batch.id, wf.id, "u", "U", "")


# ==============================================================================
# 调序
# ==============================================================================


def test_reorder_keeps_seq_continuous(env):
    """调序后 seq 仍然是 1..N 连续。"""
    batch = _mk_batch(env)
    wf1 = _mk_wf(env, "wf1")
    wf2 = _mk_wf(env, "wf2")
    wf3 = _mk_wf(env, "wf3")
    for wf in (wf1, wf2, wf3):
        _add(env, batch, wf)

    items = {i.workflow_id: i for i in batch.items.all()}
    result = reorder_service.reorder(batch.id, items[wf3.id].id, 1, "u", "U", "")

    assert result["before_seq"] == 3
    assert result["after_seq"] == 1
    assert _seqs(batch.id) == [(1, wf3.id), (2, wf1.id), (3, wf2.id)]
    assert [s for s, _ in _seqs(batch.id)] == [1, 2, 3]


def test_reorder_writes_log(env):
    """调序写留痕（谁、从哪到哪）。"""
    batch = _mk_batch(env)
    wf1 = _mk_wf(env, "wf1")
    wf2 = _mk_wf(env, "wf2")
    for wf in (wf1, wf2):
        _add(env, batch, wf)
    items = {i.workflow_id: i for i in batch.items.all()}

    reorder_service.reorder(batch.id, items[wf2.id].id, 1, "u", "U", "客户要求")

    log = batch.logs.filter(operation_type="reorder").first()
    assert log is not None
    assert log.before_seq == 2
    assert log.after_seq == 1
    assert "客户要求" in log.operation_info


def test_reorder_rejects_started_member(env):
    """已开始的成员 ⇒ 顺序锁定，不能调。"""
    batch = _mk_batch(env)
    wf1 = _mk_wf(env, "wf1")
    wf2 = _mk_wf(env, "wf2", status="workflow_executing")
    _add(env, batch, wf1)
    _add_raw(env, batch, wf2)
    items = {i.workflow_id: i for i in batch.items.all()}

    with pytest.raises(reorder_service.BatchOperationError) as exc:
        reorder_service.reorder(batch.id, items[wf2.id].id, 1, "u", "U", "")
    assert "顺序已锁定" in str(exc.value)
    assert _seqs(batch.id) == [(1, wf1.id), (2, wf2.id)]


def test_reorder_rejects_target_out_of_segment(env):
    """目标位置超出可调区间 ⇒ 拒绝（不能挤动已开始的成员）。"""
    batch = _mk_batch(env)
    wf1 = _mk_wf(env, "wf1", status="workflow_finish")   # 已执行 ⇒ 锁定
    wf2 = _mk_wf(env, "wf2")
    wf3 = _mk_wf(env, "wf3")
    _add_raw(env, batch, wf1)
    _add(env, batch, wf2)
    _add(env, batch, wf3)
    items = {i.workflow_id: i for i in batch.items.all()}

    # wf2 / wf3 所在的可调区间是 [2,3]；把 wf3 移到 1 ⇒ 会挤动已执行的 wf1 ⇒ 拒绝
    with pytest.raises(reorder_service.BatchOperationError) as exc:
        reorder_service.reorder(batch.id, items[wf3.id].id, 1, "u", "U", "")
    assert "超出可调整范围" in str(exc.value)
    assert _seqs(batch.id) == [(1, wf1.id), (2, wf2.id), (3, wf3.id)]


def test_reorder_never_moves_started_member_seq(env):
    """**已开始的成员 seq 永远不变** —— 别的成员怎么调都不动它。"""
    batch = _mk_batch(env)
    wf1 = _mk_wf(env, "wf1", status="workflow_executing")   # 锁定
    wf2 = _mk_wf(env, "wf2")
    wf3 = _mk_wf(env, "wf3")
    _add_raw(env, batch, wf1)
    _add(env, batch, wf2)
    _add(env, batch, wf3)
    items = {i.workflow_id: i for i in batch.items.all()}

    reorder_service.reorder(batch.id, items[wf3.id].id, 2, "u", "U", "")

    seqs = dict((wid, seq) for seq, wid in _seqs(batch.id))
    assert seqs[wf1.id] == 1          # 已开始的成员没被挤动
    assert seqs[wf3.id] == 2
    assert seqs[wf2.id] == 3


def test_reorder_transaction_is_atomic(env):
    """★ 事务原子性：失败的操作**什么都不落库**（seq 不变、无留痕）。"""
    batch = _mk_batch(env)
    wf1 = _mk_wf(env, "wf1")
    wf2 = _mk_wf(env, "wf2")
    for wf in (wf1, wf2):
        _add(env, batch, wf)
    items = {i.workflow_id: i for i in batch.items.all()}
    logs_before = batch.logs.count()

    with pytest.raises(reorder_service.BatchOperationError):
        reorder_service.reorder(batch.id, items[wf2.id].id, 99, "u", "U", "")

    assert _seqs(batch.id) == [(1, wf1.id), (2, wf2.id)]
    assert batch.logs.count() == logs_before


def test_movable_bounds(env):
    """可重排区间的判定（设计稿 §5.1）。"""
    batch = _mk_batch(env)
    wf1 = _mk_wf(env, "wf1", status="workflow_executing")
    wf2 = _mk_wf(env, "wf2")
    wf3 = _mk_wf(env, "wf3")
    _add_raw(env, batch, wf1)
    _add(env, batch, wf2)
    _add(env, batch, wf3)

    members = list(batch.items.select_related("workflow").order_by("seq"))
    bounds = reorder_service.movable_bounds(members)

    assert members[0].id not in bounds                    # 已开始的成员不可重排
    assert bounds[members[1].id] == (2, 3)
    assert bounds[members[2].id] == (2, 3)


# ==============================================================================
# 移除成员
# ==============================================================================


def test_remove_member_resequences(env):
    """移除成员 ⇒ 剩余成员整段重排（1..M 连续）。"""
    batch = _mk_batch(env)
    wf1 = _mk_wf(env, "wf1")
    wf2 = _mk_wf(env, "wf2")
    wf3 = _mk_wf(env, "wf3")
    for wf in (wf1, wf2, wf3):
        _add(env, batch, wf)
    items = {i.workflow_id: i for i in batch.items.all()}

    reorder_service.remove_member(batch.id, items[wf2.id].id, "u", "U", "不做了")

    assert _seqs(batch.id) == [(1, wf1.id), (2, wf3.id)]
    log = batch.logs.filter(operation_type="remove_item").first()
    assert log is not None
    assert "不做了" in log.operation_info


def test_remove_member_rejects_started(env):
    """已开始的成员不能移出批次。"""
    batch = _mk_batch(env)
    wf1 = _mk_wf(env, "wf1", status="workflow_executing")
    item = _add_raw(env, batch, wf1)

    with pytest.raises(reorder_service.BatchOperationError) as exc:
        reorder_service.remove_member(batch.id, item.id, "u", "U", "")
    assert "顺序已锁定" in str(exc.value)
    assert ReleaseBatchItem.objects.filter(batch_id=batch.id).count() == 1


# ==============================================================================
# 插队豁免
# ==============================================================================


def test_bypass_requires_reason(env):
    """★ 插队豁免必须填原因。"""
    batch = _mk_batch(env)
    wf = _mk_wf(env, "wf1")
    item = _add(env, batch, wf)

    with pytest.raises(reorder_service.BatchOperationError) as exc:
        reorder_service.set_bypass(batch.id, item.id, True, "   ", "u", "U")
    assert "必须填写原因" in str(exc.value)

    item.refresh_from_db()
    assert item.bypass is False


def test_bypass_set_and_revoke(env):
    """插队可开可撤销，留痕分别记 bypass / unbatch。"""
    batch = _mk_batch(env)
    wf = _mk_wf(env, "wf1")
    item = _add(env, batch, wf)

    reorder_service.set_bypass(batch.id, item.id, True, "客户催", "u", "U")
    item.refresh_from_db()
    assert item.bypass is True
    assert item.bypass_reason == "客户催"

    reorder_service.set_bypass(batch.id, item.id, False, "", "u", "U")
    item.refresh_from_db()
    assert item.bypass is False
    assert item.bypass_reason == ""

    types = list(batch.logs.values_list("operation_type", flat=True))
    assert "bypass" in types
    assert "unbatch" in types


# ==============================================================================
# 中止批次 / 变更策略
# ==============================================================================


def test_abort_batch_requires_reason(env):
    """中止批次必须填原因。"""
    batch = _mk_batch(env)
    with pytest.raises(reorder_service.BatchOperationError):
        reorder_service.abort_batch(batch.id, "", "u", "U")
    batch.refresh_from_db()
    assert batch.is_aborted is False


def test_abort_batch(env):
    """中止批次 ⇒ 顺序约束解除。"""
    batch = _mk_batch(env)
    reorder_service.abort_batch(batch.id, "客户取消上线", "u", "U")
    batch.refresh_from_db()
    assert batch.is_aborted is True
    assert batch.abort_reason == "客户取消上线"
    assert batch.abort_time is not None
    assert batch.logs.filter(operation_type="abort").exists()


def test_change_policy(env):
    """变更卡点强度 ⇒ 写留痕。"""
    batch = _mk_batch(env)
    result = reorder_service.change_policy(batch.id, "permissive", "u", "U")
    batch.refresh_from_db()
    assert batch.policy == "permissive"
    assert result["before"] == "strict"
    assert batch.logs.filter(operation_type="policy_change").exists()


# ==============================================================================
# 通知
# ==============================================================================


def test_notify_reordered_recipients_and_content(env):
    """顺序被调整 ⇒ 收件人 = 成员工单提交人 + 批次创建人（抄送）。"""
    creator = Users.objects.create(username="rb_p2_creator", display="批次创建人")
    batch = _mk_batch(env, created_by=creator.username, created_by_display="批次创建人")
    wf1 = _mk_wf(env, "wf1", engineer="rb_p2_su")
    wf2 = _mk_wf(env, "wf2", engineer="rb_p2_other")
    for wf in (wf1, wf2):
        _add(env, batch, wf)
    items = {i.workflow_id: i for i in batch.items.all()}

    with patch.object(notify_service, "notify_for_release_batch") as mock_send:
        reorder_service.reorder(batch.id, items[wf2.id].id, 1, "u", "U", "客户要求")

    assert mock_send.call_count == 0  # 服务层不直接发通知，由视图层调用

    with patch.object(notify_service, "notify_for_release_batch") as mock_send:
        notify_service.notify_reordered(
            batch, items[wf2.id], 2, 1, "客户要求", "u", "U"
        )
    assert mock_send.call_count == 1
    event = mock_send.call_args[0][0]
    assert event.event == "reordered"
    assert "客户要求" in event.content
    assert "wf#%s" % wf2.id in event.content
    recipients = [u.username for u in event.recipients]
    assert "rb_p2_other" in recipients
    assert "rb_p2_su" in recipients
    cc = [u.username for u in event.cc_recipients]
    assert "rb_p2_creator" in cc


def test_release_batch_notify_enabled_default_on():
    """★ 通知开关：未设置 ⇒ 默认开。"""
    from sql.notify import release_batch_notify_enabled

    assert release_batch_notify_enabled() is True


def test_release_batch_notify_disabled_by_config():
    """通知开关：显式设为 false ⇒ 关。"""
    from common.config import SysConfig
    from sql.notify import release_batch_notify_enabled

    SysConfig().set("release_batch_notify_enabled", False)
    assert release_batch_notify_enabled() is False


def test_notify_for_release_batch_respects_switch():
    """开关关闭 ⇒ 静默（不发任何通道）。"""
    from common.config import SysConfig
    from sql.notify import ReleaseBatchEvent, notify_for_release_batch

    SysConfig().set("release_batch_notify_enabled", False)
    event = ReleaseBatchEvent(event="reordered", title="t", content="c")
    with patch("sql.notify.auto_notify") as mock_auto:
        notify_for_release_batch(event)
    assert mock_auto.call_count == 0


def test_render_release_batch_message():
    """批次事件 ⇒ 渲染成 LegacyMessage（标题 / 正文 / 收件人）。"""
    from sql.notify import EventType, LegacyRender, ReleaseBatchEvent

    receiver = Users.objects.create(username="rb_p2_recv", display="收件人")
    event = ReleaseBatchEvent(
        event="reordered",
        title="[Archery 通知]上线批次顺序已调整",
        content="正文",
        recipients=[receiver],
    )
    notifier = LegacyRender(release_batch_event=event, event_type=EventType.RELEASE_BATCH)
    notifier.render_release_batch()
    assert len(notifier.messages) == 1
    assert notifier.messages[0].msg_title == "[Archery 通知]上线批次顺序已调整"
    assert notifier.messages[0].msg_content == "正文"
    assert notifier.messages[0].msg_to == [receiver]


# ==============================================================================
# 视图端点
# ==============================================================================


def test_reorder_view_requires_permission(rf, env):
    """写端点归 change_releasebatch —— 无权限 ⇒ PermissionDenied。"""
    from django.core.exceptions import PermissionDenied

    from sql.extensions.release_batch import views as rb_views

    request = rf.post("/release_batch/1/reorder/")
    request.user = env["other"]
    with pytest.raises(PermissionDenied):
        rb_views.reorder(request, 1)


def test_add_member_view(client, env):
    """视图端点：加入工单 ⇒ 落库 + 跳回看板。"""
    user = _grant(env["su"], "change_releasebatch")
    client.force_login(user)
    batch = _mk_batch(env)
    wf = _mk_wf(env, "wf1")

    resp = client.post(
        "/release_batch/%s/member/add/" % batch.id,
        {"workflow_id": wf.id},
        HTTP_HOST="127.0.0.1",
    )

    assert resp.status_code == 302
    assert ReleaseBatchItem.objects.filter(batch_id=batch.id, workflow_id=wf.id).exists()


def test_add_member_view_rejects_invisible_workflow(client, env):
    """★ 候选范围：只能加**自己有权限查看**的工单（设计稿 §5.5）。"""
    user = _grant(env["su"], "change_releasebatch")
    # 去掉超管身份，走"只能看自己提交的"分支
    user.is_superuser = False
    user.save()
    client.force_login(user)
    batch = _mk_batch(env)
    wf = _mk_wf(env, "别人的工单", engineer="rb_p2_other")

    resp = client.post(
        "/release_batch/%s/member/add/" % batch.id,
        {"workflow_id": wf.id},
        HTTP_HOST="127.0.0.1",
    )

    assert resp.status_code == 302
    assert "err=" in resp["Location"]
    assert not ReleaseBatchItem.objects.filter(batch_id=batch.id).exists()


def test_bypass_view_requires_reason(client, env):
    """插队原因必填 —— 视图层也要拦住（不能只靠服务端）。"""
    user = _grant(env["su"], "change_releasebatch")
    client.force_login(user)
    batch = _mk_batch(env)
    wf = _mk_wf(env, "wf1")
    item = _add(env, batch, wf)

    resp = client.post(
        "/release_batch/%s/bypass/" % batch.id,
        {"item_id": item.id, "action": "bypass", "reason": ""},
        HTTP_HOST="127.0.0.1",
    )

    assert resp.status_code == 302
    assert "err=" in resp["Location"]
    item.refresh_from_db()
    assert item.bypass is False


def test_reorder_view_moves_member(client, env):
    """视图端点：调序 ⇒ 落库 + 跳回看板（带成功提示）。"""
    user = _grant(env["su"], "change_releasebatch")
    client.force_login(user)
    batch = _mk_batch(env)
    wf1 = _mk_wf(env, "wf1")
    wf2 = _mk_wf(env, "wf2")
    for wf in (wf1, wf2):
        _add(env, batch, wf)
    items = {i.workflow_id: i for i in batch.items.all()}

    with patch.object(notify_service, "notify_for_release_batch"):
        resp = client.post(
            "/release_batch/%s/reorder/" % batch.id,
            {"item_id": items[wf2.id].id, "target_seq": "1"},
            HTTP_HOST="127.0.0.1",
        )

    assert resp.status_code == 302
    assert "msg=" in resp["Location"]
    assert _seqs(batch.id) == [(1, wf2.id), (2, wf1.id)]


def test_board_page_shows_bypass_count(client, env):
    """看板顶部显示插队计数。"""
    user = _grant(env["su"], "view_releasebatch")
    client.force_login(user)
    batch = _mk_batch(env)
    wf = _mk_wf(env, "wf1")
    item = _add(env, batch, wf)
    reorder_service.set_bypass(batch.id, item.id, True, "客户催", "u", "U")

    resp = client.get("/release_batch/detail/%s/" % batch.id, HTTP_HOST="127.0.0.1")
    body = resp.content.decode()
    assert resp.status_code == 200
    assert "1 个插队工单" in body
