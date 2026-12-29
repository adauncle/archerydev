# -*- coding: utf-8 -*-
"""上线批次 —— 工单标识改用工单名称（``名称（wf#编号）``）的单测。

## CUSTOM-MODIFIED: 2026-12-29 新增 @ mavis
## 关联变更: docs/changelogs/2026-12-29_release-batch-workflow-label.md

用户反馈（2026-12-29）：

> 上线批次工单要使用工单名称，当前使用 wf 开头的非常不直观

本文件钉住四条规则：

1. 格式 = **名称（wf#编号）**，编号必须保留（同名工单存在）；
2. 名称过长要截断；
3. **无权查看的成员不能露名称** —— 只给 ``wf#编号``；
4. 没有 user 上下文时保守只给编号（与改动前逐字一致）。
"""

from urllib.parse import unquote

import pytest
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType

from sql.extensions.release_batch.models import ReleaseBatch, ReleaseBatchItem
from sql.extensions.release_batch.services import board as board_service
from sql.extensions.release_batch.services import gate as gate_service
from sql.extensions.release_batch.services import labels as label_service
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
        instance_name="rb_lbl_mysql", type="master", db_type="mysql",
        host="127.0.0.1", port=3306, user="u", password="p",
    )
    grp = ResourceGroup.objects.create(group_name="rb_lbl_grp")
    su = Users.objects.create(username="rb_lbl_su", display="超管", is_superuser=True)
    other = Users.objects.create(username="rb_lbl_other", display="别人")
    return dict(inst=inst, grp=grp, su=su, other=other)


def _grant(user, codename):
    ct, _ = ContentType.objects.get_or_create(app_label="sql", model="permission")
    perm, _ = Permission.objects.get_or_create(
        codename=codename, content_type=ct, defaults={"name": codename}
    )
    user.user_permissions.add(perm)
    return Users.objects.get(pk=user.pk)


def _mk_wf(env, name, status="workflow_review_pass", engineer=None):
    wf = SqlWorkflow.objects.create(
        workflow_name=name,
        group_id=env["grp"].group_id, group_name=env["grp"].group_name,
        engineer=(engineer or env["su"].username),
        engineer_display="rb", audit_auth_groups="", status=status,
        syntax_type=2, is_backup=0,
        instance=env["inst"], db_name="rb_lbl_db",
    )
    SqlWorkflowContent.objects.create(
        workflow=wf, sql_content="select 1;", review_content="[]"
    )
    return wf


def _mk_batch(env, name="rb_lbl 批次", created_by=None):
    return ReleaseBatch.objects.create(
        name=name,
        group_id=env["grp"].group_id,
        created_by=created_by or env["su"].username,
        created_by_display="创建人",
    )


def _mk_item(batch, wf, seq):
    return ReleaseBatchItem.objects.create(batch=batch, workflow=wf, seq=seq)


def _msg_of(resp):
    """从重定向的 Location 里取出提示文本（URL 解码后）。"""
    location = resp["Location"]
    key = "msg=" if "msg=" in location else "err="
    return unquote(location.split(key, 1)[1])


# ==============================================================================
# 1. 显示规则本身
# ==============================================================================


def test_label_is_name_then_id():
    """★ 标识 = 「名称（wf#编号）」—— 名称在前、编号在后。"""
    assert label_service.workflow_label(10368, "订单中心改字段") == (
        "订单中心改字段（wf#10368）"
    )


def test_label_keeps_id_for_same_name():
    """★ 同名工单靠编号区分 ⇒ 编号必须保留。"""
    a = label_service.workflow_label(10368, "测试2")
    b = label_service.workflow_label(10369, "测试2")
    assert a != b
    assert "wf#10368" in a and "wf#10369" in b


def test_label_without_name_falls_back_to_id():
    """没有名称时只给编号（不能出现空的括号）。"""
    assert label_service.workflow_label(10368, "") == "wf#10368"
    assert label_service.workflow_label(10368, "   ") == "wf#10368"


def test_label_masked_hides_name():
    """★ 无权查看 ⇒ 只给编号，名称一个字都不露。"""
    assert label_service.workflow_label(10368, "订单中心改字段", masked=True) == "wf#10368"
    assert "订单中心" not in label_service.workflow_label(
        10368, "订单中心改字段", masked=True
    )


def test_long_name_is_truncated():
    """★ 名称过长要截断并加省略号。"""
    long_name = "A" * 60
    short = label_service.truncate_name(long_name)
    assert len(short) == label_service.NAME_MAX_LEN + 1  # 30 + 省略号
    assert short.endswith("…")

    label = label_service.workflow_label(10368, long_name)
    assert label_service.NAME_MAX_LEN + 1 <= len(label.split("（")[0]) + 1


def test_name_at_limit_is_not_truncated():
    """刚好到上限的名称不截断。"""
    exact = "B" * label_service.NAME_MAX_LEN
    assert label_service.truncate_name(exact) == exact


def test_label_seq_with_and_without_name():
    """卡点话术里的标识：带顺序号。"""
    assert label_service.workflow_label_seq(150, "改字段", seq=1) == (
        "改字段（wf#150，顺序 1）"
    )
    assert label_service.workflow_label_seq(150, "改字段", seq=1, masked=True) == (
        "wf#150（顺序 1）"
    )


# ==============================================================================
# 2. 看板成员行
# ==============================================================================


def test_member_view_label_has_name(env):
    """★ 有权查看的成员：标识带名称。"""
    batch = _mk_batch(env)
    wf = _mk_wf(env, "订单中心改字段")
    item = _mk_item(batch, wf, 1)

    row = board_service.member_view(item, env["su"])
    assert row["masked"] is False
    assert row["label"] == "订单中心改字段（wf#%s）" % wf.id


def test_member_view_label_masked(env):
    """★ 无权查看的成员：标识只有编号。"""
    batch = _mk_batch(env)
    wf = _mk_wf(env, "别人的单", engineer=env["other"].username)
    item = _mk_item(batch, wf, 1)

    viewer = Users.objects.create(username="rb_lbl_viewer", display="看客")
    row = board_service.member_view(item, viewer)
    assert row["masked"] is True
    assert row["label"] == "wf#%s" % wf.id
    assert "别人的单" not in row["label"]


def test_board_page_shows_name_and_id(client, env):
    """★ 看板表格里同时出现名称与编号。"""
    client.force_login(env["su"])
    batch = _mk_batch(env)
    wf = _mk_wf(env, "订单中心改字段")
    _mk_item(batch, wf, 1)

    resp = client.get("/release_batch/detail/%s/" % batch.id, HTTP_HOST="127.0.0.1")
    content = resp.content.decode("utf-8")

    assert resp.status_code == 200
    assert "订单中心改字段（wf#%s）" % wf.id in content


def test_board_page_hides_name_for_cross_group(client, env):
    """★ 跨组成员的名称不露（只给编号 + 「无权限查看」标记）。"""
    viewer = Users.objects.create(username="rb_lbl_viewer2", display="看客")
    viewer = _grant(viewer, "view_releasebatch")
    client.force_login(viewer)
    batch = _mk_batch(env, created_by=viewer.username)
    wf = _mk_wf(env, "别的组的单", engineer=env["other"].username)
    _mk_item(batch, wf, 1)

    resp = client.get("/release_batch/detail/%s/" % batch.id, HTTP_HOST="127.0.0.1")
    content = resp.content.decode("utf-8")

    assert resp.status_code == 200
    assert "别的组的单" not in content
    assert "wf#%s" % wf.id in content
    assert "无权限查看" in content


def test_board_page_truncates_long_name(client, env):
    """★ 看板里的长名称被截断。"""
    client.force_login(env["su"])
    batch = _mk_batch(env)
    # workflow_name 列最长 50 字符 ⇒ 用满列做截断用例
    wf = _mk_wf(env, "长" * 50)
    _mk_item(batch, wf, 1)

    resp = client.get("/release_batch/detail/%s/" % batch.id, HTTP_HOST="127.0.0.1")
    content = resp.content.decode("utf-8")

    assert "长" * label_service.NAME_MAX_LEN + "…" in content
    assert "长" * (label_service.NAME_MAX_LEN + 1) + "…" not in content


# ==============================================================================
# 3. 批次列表页 / 工单详情页区块
# ==============================================================================


def test_list_page_next_label_has_name(client, env):
    """★ 列表页「下一个该执行」用名称。"""
    client.force_login(env["su"])
    batch = _mk_batch(env)
    wf = _mk_wf(env, "订单中心改字段")
    _mk_item(batch, wf, 1)

    resp = client.get("/release_batch/list/", HTTP_HOST="127.0.0.1")
    content = resp.content.decode("utf-8")

    assert resp.status_code == 200
    assert "订单中心改字段（wf#%s）" % wf.id in content


def test_workflow_detail_page_shows_name(client, env):
    """★ 工单详情页「上线批次」区块的「上一个 / 下一个 / 下一个该执行」都用名称。"""
    client.force_login(env["su"])
    batch = _mk_batch(env)
    first = _mk_wf(env, "第一张单")
    _mk_item(batch, first, 1)
    second = _mk_wf(env, "第二张单")
    _mk_item(batch, second, 2)
    third = _mk_wf(env, "第三张单")
    _mk_item(batch, third, 3)

    resp = client.get("/detail/%s/" % second.id, HTTP_HOST="127.0.0.1")
    content = resp.content.decode("utf-8")

    assert resp.status_code == 200
    # 「上一个」= 第一张单
    assert "第一张单（wf#%s）" % first.id in content
    # 「下一个」= 第三张单
    assert "第三张单（wf#%s）" % third.id in content
    # 「下一个该执行」= 第一张单（它还没执行完）
    assert "第一张单（wf#%s）" % first.id in content


def test_workflow_detail_page_masks_other_group_name(client, env):
    """★ 工单详情页里无权查看的同批次成员不露名称。"""
    viewer = Users.objects.create(username="rb_lbl_viewer3", display="看客")
    client.force_login(viewer)
    batch = _mk_batch(env, created_by=viewer.username)
    # viewer 自己提交的工单（他能看）
    mine = _mk_wf(env, "我的单", engineer=viewer.username)
    _mk_item(batch, mine, 1)
    # 别人的工单（viewer 看不了）
    other_wf = _mk_wf(env, "别人的单", engineer=env["other"].username)
    _mk_item(batch, other_wf, 2)

    resp = client.get("/detail/%s/" % mine.id, HTTP_HOST="127.0.0.1")
    content = resp.content.decode("utf-8")

    assert resp.status_code == 200
    assert "别人的单" not in content
    assert "wf#%s" % other_wf.id in content


# ==============================================================================
# 4. 操作提示消息
# ==============================================================================


def test_add_member_message_has_name(client, env):
    """★ 加入批次的提示带名称。"""
    client.force_login(env["su"])
    batch = _mk_batch(env)
    wf = _mk_wf(env, "订单中心改字段")

    resp = client.post(
        "/release_batch/%s/member/add/" % batch.id,
        data={"workflow_id": wf.id},
        HTTP_HOST="127.0.0.1",
    )

    msg = _msg_of(resp)
    assert "订单中心改字段（wf#%s）" % wf.id in msg


def test_remove_member_message_has_name(client, env):
    """★ 移出批次的提示带名称。"""
    client.force_login(env["su"])
    batch = _mk_batch(env)
    wf = _mk_wf(env, "订单中心改字段")
    item = _mk_item(batch, wf, 1)

    resp = client.post(
        "/release_batch/%s/member/remove/" % batch.id,
        data={"item_id": item.id},
        HTTP_HOST="127.0.0.1",
    )

    msg = _msg_of(resp)
    assert "订单中心改字段（wf#%s）" % wf.id in msg


def test_reorder_message_has_name(client, env):
    """★ 调序的提示带名称。"""
    client.force_login(env["su"])
    batch = _mk_batch(env)
    wf1 = _mk_wf(env, "第一张单")
    item1 = _mk_item(batch, wf1, 1)
    wf2 = _mk_wf(env, "第二张单")
    _mk_item(batch, wf2, 2)

    resp = client.post(
        "/release_batch/%s/reorder/" % batch.id,
        data={"item_id": item1.id, "target_seq": 2},
        HTTP_HOST="127.0.0.1",
    )

    msg = _msg_of(resp)
    assert "第一张单（wf#%s）" % wf1.id in msg


def test_bypass_message_has_name(client, env):
    """★ 插队 / 撤销插队的提示带名称。"""
    client.force_login(env["su"])
    batch = _mk_batch(env)
    wf = _mk_wf(env, "订单中心改字段")
    item = _mk_item(batch, wf, 1)

    resp = client.post(
        "/release_batch/%s/bypass/" % batch.id,
        data={"item_id": item.id, "action": "bypass", "reason": "加急"},
        HTTP_HOST="127.0.0.1",
    )
    assert "订单中心改字段（wf#%s）" % wf.id in _msg_of(resp)

    resp2 = client.post(
        "/release_batch/%s/bypass/" % batch.id,
        data={"item_id": item.id, "action": "unbypass"},
        HTTP_HOST="127.0.0.1",
    )
    assert "订单中心改字段（wf#%s）" % wf.id in _msg_of(resp2)


def test_remove_message_masks_name_for_cross_group(client, env):
    """★ 操作跨组成员时，提示里**不能**带出它的名称。"""
    viewer = Users.objects.create(username="rb_lbl_viewer4", display="看客")
    viewer = _grant(viewer, "view_releasebatch")
    viewer = _grant(viewer, "change_releasebatch")
    client.force_login(viewer)
    batch = _mk_batch(env, created_by=viewer.username)
    other_wf = _mk_wf(env, "别人的单", engineer=env["other"].username)
    item = _mk_item(batch, other_wf, 1)

    resp = client.post(
        "/release_batch/%s/member/remove/" % batch.id,
        data={"item_id": item.id},
        HTTP_HOST="127.0.0.1",
    )

    msg = _msg_of(resp)
    assert "别人的单" not in msg
    assert "wf#%s" % other_wf.id in msg


def test_add_member_denied_message_has_no_name(client, env):
    """★ 无权查看的工单**连名称都不能带**（加入就被拒）。"""
    viewer = Users.objects.create(username="rb_lbl_viewer5", display="看客")
    viewer = _grant(viewer, "view_releasebatch")
    viewer = _grant(viewer, "change_releasebatch")
    client.force_login(viewer)
    batch = _mk_batch(env, created_by=viewer.username)
    other_wf = _mk_wf(env, "别人的单", engineer=env["other"].username)

    resp = client.post(
        "/release_batch/%s/member/add/" % batch.id,
        data={"workflow_id": other_wf.id},
        HTTP_HOST="127.0.0.1",
    )

    msg = _msg_of(resp)
    assert "别人的单" not in msg
    assert "wf#%s" % other_wf.id in msg


# ==============================================================================
# 5. 卡点话术
# ==============================================================================


def test_gate_message_has_name_when_user_known(env):
    """★ 有 user 上下文时，卡点话术点名带名称。"""
    batch = _mk_batch(env)
    first = _mk_wf(env, "第一张单")
    _mk_item(batch, first, 1)
    second = _mk_wf(env, "第二张单")
    _mk_item(batch, second, 2)

    result = gate_service.check_gate(second, user=env["su"])

    assert result.status == gate_service.GATE_BLOCK
    assert "第一张单（wf#%s，顺序 1）" % first.id in result.reason


def test_gate_message_without_user_unchanged(env):
    """★ 没有 user 上下文 ⇒ 话术逐字沿用改动前的说法（不泄露名称）。"""
    batch = _mk_batch(env)
    first = _mk_wf(env, "第一张单")
    _mk_item(batch, first, 1)
    second = _mk_wf(env, "第二张单")
    _mk_item(batch, second, 2)

    result = gate_service.check_gate(second)

    assert result.status == gate_service.GATE_BLOCK
    assert "wf#%s（顺序 1）" % first.id in result.reason
    assert "第一张单" not in result.reason


def test_gate_message_masks_cross_group_name(env):
    """★ 无权查看的前置成员 ⇒ 话术里不露名称。"""
    batch = _mk_batch(env)
    other_wf = _mk_wf(env, "别人的单", engineer=env["other"].username)
    _mk_item(batch, other_wf, 1)
    mine = _mk_wf(env, "我的单", engineer=env["su"].username)
    _mk_item(batch, mine, 2)

    viewer = Users.objects.create(username="rb_lbl_viewer6", display="看客")
    result = gate_service.check_gate(mine, user=viewer)

    assert result.status == gate_service.GATE_BLOCK
    assert "别人的单" not in result.reason
    assert "wf#%s（顺序 1）" % other_wf.id in result.reason


def test_gate_result_shape_unchanged(env):
    """★ 卡点判定本身没变：返回值结构与拦截行为都保持原样。"""
    batch = _mk_batch(env)
    first = _mk_wf(env, "第一张单")
    _mk_item(batch, first, 1)
    second = _mk_wf(env, "第二张单")
    _mk_item(batch, second, 2)

    result = gate_service.check_gate(second, user=env["su"])

    assert result.blocking
    assert [m.workflow_id for m in result.blocking] == [first.id]
    assert result.status == gate_service.GATE_BLOCK
    assert result.lines


def test_describe_blocking_has_label(env):
    """被挡住的前置成员描述里也带 label。"""
    batch = _mk_batch(env)
    first = _mk_wf(env, "第一张单")
    _mk_item(batch, first, 1)
    second = _mk_wf(env, "第二张单")
    _mk_item(batch, second, 2)

    result = gate_service.check_gate(second, user=env["su"])
    rows = gate_service.describe_blocking(result, user=env["su"])

    assert rows[0]["label"] == "第一张单（wf#%s）" % first.id


# ==============================================================================
# 6. 服务层返回值的名称
# ==============================================================================


def test_remove_member_returns_name(env):
    """移出成员时把工单名称带出来（视图拼提示要用）。"""
    batch = _mk_batch(env)
    wf = _mk_wf(env, "订单中心改字段")
    item = _mk_item(batch, wf, 1)

    result = reorder_service.remove_member(batch.id, item.id, "rb_lbl_su")

    assert result["name"] == "订单中心改字段"
    assert result["workflow_id"] == wf.id


def test_add_member_returns_name(env):
    """加入成员时把工单名称带出来。"""
    batch = _mk_batch(env)
    wf = _mk_wf(env, "订单中心改字段")

    result = reorder_service.add_member(batch.id, wf.id, "rb_lbl_su")

    assert result["name"] == "订单中心改字段"
