# -*- coding: utf-8 -*-
"""上线批次 Phase 3 —— 工单列表页两列 + 批次筛选的单测。

## CUSTOM-MODIFIED: 2026-12-28 新增 @ mavis
## 关联设计: docs/designs/2026-12-18_workflow-exec-order-design.md §6.4 / §7
## 关联规划: docs/designs/2026-12-18_workflow-exec-order-dev-plan.md §5
## 关联变更: docs/changelogs/2026-12-28_workflow-exec-order-phase3.md

覆盖：

* 两列的数据口径（批次名 / 顺序 seq/total / 跳看板链接）；
* 不在批次的工单 ⇒ 两列为空；
* 按批次筛选：命中 / 传了**无权查看**的批次 ⇒ 空结果集（不泄露）；
* 列表页渲染：总开关开 ⇒ 有下拉 + 两列；开关关 ⇒ 都没有（零侵入）；
  **没有批次查看权限 ⇒ 也没有**（不给人添空列，只有 change 权限 ⇒ 仍然有）；
* 批次名链接：**有权查看**该批次才给链接。
"""

import json

import pytest
from django.contrib.auth.models import Permission

from sql.extensions.release_batch.models import ReleaseBatch, ReleaseBatchItem
from sql.extensions.release_batch.services import listview as listview_service
from sql.models import Instance, ResourceGroup, SqlWorkflow, SqlWorkflowContent, Users

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _rb_env(settings):
    """单测环境：打开功能总开关。"""
    settings.CUSTOM_RELEASE_BATCH_ENABLED = True


@pytest.fixture
def env():
    inst = Instance.objects.create(
        instance_name="rb_p3_mysql", type="master", db_type="mysql",
        host="127.0.0.1", port=3306, user="u", password="p",
    )
    grp = ResourceGroup.objects.create(group_name="rb_p3_grp")
    su = Users.objects.create(username="rb_p3_su", display="超管", is_superuser=True)
    other = Users.objects.create(username="rb_p3_other", display="别人")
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


def _mk_wf(env, name, engineer=None, status="workflow_review_pass"):
    who = engineer or env["su"].username
    wf = SqlWorkflow.objects.create(
        workflow_name=name,
        group_id=env["grp"].group_id, group_name=env["grp"].group_name,
        engineer=who, engineer_display="rb",
        audit_auth_groups="", status=status,
        syntax_type=2, is_backup=0,
        instance=env["inst"], db_name="rb_p3_db",
    )
    SqlWorkflowContent.objects.create(
        workflow=wf, sql_content="select 1;", review_content="[]"
    )
    return wf


def _mk_batch(env, name="rb_p3 批次", created_by=None, group_id=None, **kw):
    base = dict(
        name=name,
        group_id=group_id if group_id is not None else env["grp"].group_id,
        created_by=created_by or env["su"].username,
        created_by_display="创建人",
    )
    base.update(kw)
    return ReleaseBatch.objects.create(**base)


# ==============================================================================
# 两列的数据口径
# ==============================================================================


def test_decorate_rows_fills_batch_columns(env):
    """在批次的工单 ⇒ 两列有值（批次名 + seq/total + 看板链接）。"""
    batch = _mk_batch(env)
    wf1 = _mk_wf(env, "wf1")
    wf2 = _mk_wf(env, "wf2")
    ReleaseBatchItem.objects.create(batch=batch, workflow=wf1, seq=1)
    ReleaseBatchItem.objects.create(batch=batch, workflow=wf2, seq=2)

    rows = [{"id": wf1.id}, {"id": wf2.id}]
    listview_service.decorate_rows(rows, env["su"])

    assert rows[0]["release_batch_id"] == batch.id
    assert rows[0]["release_batch_name"] == batch.name
    assert rows[0]["release_batch_seq"] == 1
    assert rows[0]["release_batch_total"] == 2
    assert rows[0]["release_batch_url"] != ""
    assert rows[1]["release_batch_seq"] == 2


def test_decorate_rows_empty_for_non_member(env):
    """不在批次的工单 ⇒ 两列为空。"""
    batch = _mk_batch(env)
    wf = _mk_wf(env, "wf1")
    ReleaseBatchItem.objects.create(batch=batch, workflow=wf, seq=1)

    rows = [{"id": 99999}]
    listview_service.decorate_rows(rows, env["su"])

    assert rows[0]["release_batch_name"] == ""
    assert rows[0]["release_batch_seq"] == 0
    assert rows[0]["release_batch_total"] == 0
    assert rows[0]["release_batch_url"] == ""


def test_batch_total_is_whole_batch_not_page(env):
    """顺序列的分母是**批次总成员数**，不是当前页有几个。"""
    batch = _mk_batch(env)
    wf1 = _mk_wf(env, "wf1")
    for i in range(2, 6):
        wf = _mk_wf(env, "wf%d" % i)
        ReleaseBatchItem.objects.create(batch=batch, workflow=wf, seq=i)
    ReleaseBatchItem.objects.create(batch=batch, workflow=wf1, seq=1)

    rows = [{"id": wf1.id}]
    listview_service.decorate_rows(rows, env["su"])

    assert rows[0]["release_batch_seq"] == 1
    assert rows[0]["release_batch_total"] == 5


def test_no_board_link_when_batch_not_visible(env):
    """★ 无权查看该批次 ⇒ 不给看板链接（但批次名仍显示，与详情页同口径）。"""
    batch = _mk_batch(env, created_by="someone_else")
    wf = _mk_wf(env, "wf1")
    ReleaseBatchItem.objects.create(batch=batch, workflow=wf, seq=1)

    rows = [{"id": wf.id}]
    listview_service.decorate_rows(rows, env["other"])

    assert rows[0]["release_batch_name"] == batch.name
    assert rows[0]["release_batch_url"] == ""


# ==============================================================================
# 批次筛选
# ==============================================================================


def test_filter_queryset_by_batch(env):
    """按批次筛选 ⇒ 只剩该批次的工单。"""
    from sql.models import SqlWorkflow as WF

    batch = _mk_batch(env)
    in_batch = _mk_wf(env, "in")
    out_batch = _mk_wf(env, "out")
    ReleaseBatchItem.objects.create(batch=batch, workflow=in_batch, seq=1)

    qs = WF.objects.all()
    filtered = listview_service.filter_queryset_by_batch(qs, env["su"], batch.id)
    ids = [w.id for w in filtered]
    assert in_batch.id in ids
    assert out_batch.id not in ids


def test_filter_by_invisible_batch_returns_empty(env):
    """★ 传了无权查看的批次 ⇒ **空结果集**（不泄露该批次是否存在）。"""
    from sql.models import SqlWorkflow as WF

    batch = _mk_batch(env, created_by="someone_else")
    wf = _mk_wf(env, "wf1")
    ReleaseBatchItem.objects.create(batch=batch, workflow=wf, seq=1)

    qs = WF.objects.all()
    filtered = listview_service.filter_queryset_by_batch(qs, env["other"], batch.id)
    assert list(filtered) == []


# ==============================================================================
# 列表接口
# ==============================================================================


def test_list_api_returns_batch_columns(client, env):
    """列表接口给每行补上批次字段。"""
    user = _grant(env["su"], "menu_sqlworkflow")
    client.force_login(user)
    batch = _mk_batch(env)
    wf = _mk_wf(env, "wf1")
    ReleaseBatchItem.objects.create(batch=batch, workflow=wf, seq=1)

    resp = client.post(
        "/sqlworkflow_list/",
        {"limit": 10, "offset": 0, "navStatus": ""},
        HTTP_HOST="127.0.0.1",
    )
    data = json.loads(resp.content.decode())
    assert resp.status_code == 200
    row = [r for r in data["rows"] if r["id"] == wf.id][0]
    assert row["release_batch_name"] == batch.name
    assert row["release_batch_seq"] == 1
    assert row["release_batch_total"] == 1


def test_list_api_filter_by_batch(client, env):
    """列表接口支持按批次筛选。"""
    user = _grant(env["su"], "menu_sqlworkflow")
    client.force_login(user)
    batch = _mk_batch(env)
    wf_in = _mk_wf(env, "in")
    wf_out = _mk_wf(env, "out")
    ReleaseBatchItem.objects.create(batch=batch, workflow=wf_in, seq=1)

    resp = client.post(
        "/sqlworkflow_list/",
        {
            "limit": 10,
            "offset": 0,
            "navStatus": "",
            "release_batch_id": batch.id,
        },
        HTTP_HOST="127.0.0.1",
    )
    data = json.loads(resp.content.decode())
    ids = [r["id"] for r in data["rows"]]
    assert wf_in.id in ids
    assert wf_out.id not in ids


def test_list_api_filter_by_invisible_batch_empty(client, env):
    """传了无权查看的批次 ⇒ 返回空列表。"""
    user = _grant(env["su"], "menu_sqlworkflow")
    user.is_superuser = False
    user.save()
    client.force_login(user)
    batch = _mk_batch(env, created_by="someone_else")
    wf = _mk_wf(env, "wf1")
    ReleaseBatchItem.objects.create(batch=batch, workflow=wf, seq=1)

    resp = client.post(
        "/sqlworkflow_list/",
        {
            "limit": 10,
            "offset": 0,
            "navStatus": "",
            "release_batch_id": batch.id,
        },
        HTTP_HOST="127.0.0.1",
    )
    data = json.loads(resp.content.decode())
    assert data["total"] == 0
    assert data["rows"] == []


# ==============================================================================
# 列表页渲染
# ==============================================================================


def test_list_page_has_batch_filter_and_columns(client, env):
    """总开关开 ⇒ 页面有「上线批次」下拉与两列定义。"""
    user = _grant(env["su"], "view_releasebatch")
    client.force_login(user)
    _mk_batch(env, name="会员中心 v2 上线")

    resp = client.get("/sqlworkflow/", HTTP_HOST="127.0.0.1")
    body = resp.content.decode()

    assert resp.status_code == 200
    assert 'id="release_batch_id"' in body
    assert "会员中心 v2 上线" in body
    assert "title: '上线批次'" in body
    assert "title: '顺序'" in body


def test_list_page_no_batch_ui_when_feature_disabled(client, env, settings):
    """★ 总开关关 ⇒ 没有下拉、没有两列（零侵入）。"""
    settings.CUSTOM_RELEASE_BATCH_ENABLED = False
    user = _grant(env["su"], "view_releasebatch")
    client.force_login(user)
    _mk_batch(env, name="会员中心 v2 上线")

    resp = client.get("/sqlworkflow/", HTTP_HOST="127.0.0.1")
    body = resp.content.decode()

    assert resp.status_code == 200
    assert 'id="release_batch_id"' not in body
    assert "title: '上线批次'" not in body


def test_list_page_no_batch_ui_without_permission(client, env):
    """★ 总开关开、但用户**没有**批次查看权限 ⇒ 不出下拉、不出两列。

    关联: docs/changelogs/2026-12-31_workflow-exec-order-phase4-columns-permission.md

    背景：总开关是全局的（生产上一开全员都开）⇒ 只看开关的话，没有批次权限的同事
    也会在工单列表页看到两个**空列**和一个**空下拉**（纯噪声）。
    ⇒ 改成「总开关 **且** 有批次查看权限（view 或 change）」才显示。
    """
    user = _grant(env["su"], "menu_sqlworkflow")
    user.is_superuser = False
    user.save()
    client.force_login(user)
    _mk_batch(env, name="会员中心 v2 上线")

    resp = client.get("/sqlworkflow/", HTTP_HOST="127.0.0.1")
    body = resp.content.decode()

    assert resp.status_code == 200
    assert 'id="release_batch_id"' not in body
    assert "title: '上线批次'" not in body
    assert "title: '顺序'" not in body


def test_list_page_batch_ui_with_change_permission_only(client, env):
    """★ 只有 ``change_releasebatch``（没有 view）⇒ 也要出下拉与两列。

    关联: docs/changelogs/2026-12-31_workflow-exec-order-phase4-columns-permission.md

    理由：能调序/加成员的人本来就要用「目标批次」下拉 ⇒ 不能因为没有 view 权限而少东西。
    """
    user = _grant(env["su"], "change_releasebatch")
    user.is_superuser = False
    user.save()
    client.force_login(user)
    _mk_batch(env, name="会员中心 v2 上线")

    resp = client.get("/sqlworkflow/", HTTP_HOST="127.0.0.1")
    body = resp.content.decode()

    assert resp.status_code == 200
    assert 'id="release_batch_id"' in body
    assert "title: '上线批次'" in body
    assert "title: '顺序'" in body
