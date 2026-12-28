# -*- coding: utf-8 -*-
"""上线批次 Phase 1 —— 只读看板 + 新建批次的视图单测。

## CUSTOM-MODIFIED: 2026-12-25 新增 @ mavis
## 关联设计: docs/designs/2026-12-18_workflow-exec-order-design.md §6 / §7
## 关联规划: docs/designs/2026-12-18_workflow-exec-order-dev-plan.md §3（交付物 1.6 / 1.8 / 1.9）
## 关联变更: docs/changelogs/2026-12-25_workflow-exec-order-phase1.md

覆盖：

* 批次列表页 / 批次看板页可打开（``sql.view_releasebatch``）；
* 无权限 ⇒ 403；
* 新建批次 ⇒ 落库 + 写留痕（``sql.add_releasebatch``）；
* 可见范围（设计稿 §7）：普通用户只看**自己创建**的批次；
* 跨组成员工单**打码**（无权查看的成员只显示工单号与状态）。
"""

import pytest
from django.contrib.auth.models import Permission

from sql.extensions.release_batch.models import ReleaseBatch, ReleaseBatchItem, ReleaseBatchLog
from sql.models import Instance, ResourceGroup, SqlWorkflow, SqlWorkflowContent, Users

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _rb_env(settings):
    """单测环境：打开功能总开关 + 挂上 release_batch 路由。

    路由表是**导入期**建好的（``archery/urls.py`` 里的 include 受开关控制），
    单测改设置来不及 ⇒ 用测试专用 URLConf（见 ``urls_for_tests.py`` 的说明）。
    """
    settings.CUSTOM_RELEASE_BATCH_ENABLED = True
    settings.ROOT_URLCONF = "sql.extensions.release_batch.urls_for_tests"


@pytest.fixture
def env():
    inst = Instance.objects.create(
        instance_name="rb_p1v_mysql", type="master", db_type="mysql",
        host="127.0.0.1", port=3306, user="u", password="p",
    )
    grp = ResourceGroup.objects.create(group_name="rb_p1v_grp")
    su = Users.objects.create(username="rb_p1v_su", display="超管", is_superuser=True)
    other = Users.objects.create(username="rb_p1v_other", display="别人")
    return dict(inst=inst, grp=grp, su=su, other=other)


def _grant(user, codename):
    """授一个业务权限码（用 get_or_create：--reuse-db 时不会重跑 post_migrate）。"""
    from django.contrib.contenttypes.models import ContentType

    ct, _ = ContentType.objects.get_or_create(app_label="sql", model="permission")
    perm, _ = Permission.objects.get_or_create(
        codename=codename, content_type=ct, defaults={"name": codename}
    )
    user.user_permissions.add(perm)
    return Users.objects.get(pk=user.pk)


def _mk_wf(env, name, engineer=None):
    who = engineer or env["su"].username
    wf = SqlWorkflow.objects.create(
        workflow_name=name,
        group_id=env["grp"].group_id, group_name=env["grp"].group_name,
        engineer=who, engineer_display="rb",
        audit_auth_groups="", status="workflow_review_pass",
        syntax_type=2, is_backup=0,
        instance=env["inst"], db_name="rb_p1v_db",
    )
    SqlWorkflowContent.objects.create(
        workflow=wf, sql_content="select 1;", review_content="[]"
    )
    return wf


def _mk_batch(env, name="rb_p1v 批次", created_by=None, **kw):
    base = dict(
        name=name,
        group_id=env["grp"].group_id,
        created_by=created_by or env["su"].username,
        created_by_display="创建人",
    )
    base.update(kw)
    return ReleaseBatch.objects.create(**base)


# ---------------------------------------------------------------- 列表页


def test_list_page_ok(client, env):
    """有 view_releasebatch ⇒ 列表页 200，且能看到自己的批次。"""
    user = _grant(env["su"], "view_releasebatch")
    client.force_login(user)
    batch = _mk_batch(env, name="会员中心 v2 上线")

    resp = client.get("/release_batch/list/")

    assert resp.status_code == 200
    body = resp.content.decode()
    assert "会员中心 v2 上线" in body
    assert batch.name in body


def test_list_page_requires_permission(rf, env):
    """无权限 ⇒ PermissionDenied。

    ★ 这里**直接调 view 函数**而不是走 HTTP 403：134 dev 的 403 错误页渲染链
      会把 MySQL 连接掐断（报 2006 + 事务 broken），是 dev 环境既有行为
      （见 docs/changelogs/2026-12-22_slowquery-phase1-l1-l2-report.md §⑥），
      与本次改动无关 ⇒ 绕开渲染链，只测守卫本身。
    """
    from django.core.exceptions import PermissionDenied

    from sql.extensions.release_batch import views as rb_views

    request = rf.get("/release_batch/list/")
    request.user = env["other"]
    with pytest.raises(PermissionDenied):
        rb_views.list_view(request)


def test_list_page_filters_by_status(client, env):
    """状态筛选：只列出该状态的批次。"""
    user = _grant(env["su"], "view_releasebatch")
    client.force_login(user)
    _mk_batch(env, name="待执行批次")
    done = _mk_batch(env, name="已完成批次")
    ReleaseBatchItem.objects.create(
        batch=done, workflow=_mk_wf(env, "wf_done"), seq=1
    )
    # 注意: 必须用**同一个** item 实例改状态 —— 两次 items.first() 拿到的是两个不同实例,
    # 改在前一个、保存的是后一个 ⇒ 状态没落库（实测踩过）。
    item = done.items.first()
    item.workflow.status = "workflow_finish"
    item.workflow.save(update_fields=["status"])

    resp = client.get("/release_batch/list/", {"status": "finished"})

    assert resp.status_code == 200
    body = resp.content.decode()
    assert "已完成批次" in body
    assert "待执行批次" not in body


# ---------------------------------------------------------------- 看板页


def test_detail_page_ok(client, env):
    """有 view_releasebatch ⇒ 看板页 200，含成员与状态。"""
    user = _grant(env["su"], "view_releasebatch")
    client.force_login(user)
    batch = _mk_batch(env, name="会员中心 v2 上线")
    wf = _mk_wf(env, "建表工单")
    ReleaseBatchItem.objects.create(batch=batch, workflow=wf, seq=1)

    resp = client.get("/release_batch/detail/%s/" % batch.id)

    assert resp.status_code == 200
    body = resp.content.decode()
    assert "会员中心 v2 上线" in body
    assert "建表工单" in body
    assert ("wf#%s" % wf.id) in body


def test_detail_page_404_for_invisible_batch(client, env):
    """看不到的批次 ⇒ 404（不泄露批次是否存在）。"""
    user = _grant(env["other"], "view_releasebatch")
    client.force_login(user)
    batch = _mk_batch(env, name="别人的批次", created_by=env["su"].username)

    resp = client.get("/release_batch/detail/%s/" % batch.id)
    assert resp.status_code == 404


def test_member_is_masked_when_no_permission(client, env):
    """跨组成员工单按其自身权限打码（设计稿 §7）。"""
    user = _grant(env["other"], "view_releasebatch")
    client.force_login(user)
    batch = _mk_batch(env, name="跨组批次", created_by=env["other"].username)
    wf = _mk_wf(env, "别组的工单", engineer=env["su"].username)
    ReleaseBatchItem.objects.create(batch=batch, workflow=wf, seq=1)

    resp = client.get("/release_batch/detail/%s/" % batch.id)

    assert resp.status_code == 200
    body = resp.content.decode()
    assert ("wf#%s" % wf.id) in body          # 工单号照给
    assert "别组的工单" not in body            # 名称打码
    assert "无权限查看" in body


# ---------------------------------------------------------------- 新建批次


def test_create_batch(client, env):
    """新建批次 ⇒ 落库 + 写留痕 + 跳转到看板页。"""
    user = _grant(env["su"], "add_releasebatch")
    client.force_login(user)

    resp = client.post(
        "/release_batch/create/",
        {
            "name": "会员中心 v2 上线",
            "demand_url": "http://demand/9",
            "group_id": env["grp"].group_id,
            "policy": "strict",
            "remark": "备注",
        },
    )

    assert resp.status_code == 302
    batch = ReleaseBatch.objects.get(name="会员中心 v2 上线")
    assert batch.policy == "strict"
    assert batch.group_id == env["grp"].group_id
    assert batch.created_by == env["su"].username
    assert batch.created_by_display
    log = ReleaseBatchLog.objects.filter(batch=batch, operation_type="create").first()
    assert log is not None
    assert log.operator == env["su"].username


def test_create_batch_requires_permission(rf, env):
    """无 add_releasebatch ⇒ PermissionDenied（同样绕开 403 渲染链，见上）。"""
    from django.core.exceptions import PermissionDenied

    from sql.extensions.release_batch import views as rb_views

    request = rf.post("/release_batch/create/", {"name": "偷偷建批次"})
    request.user = env["other"]
    with pytest.raises(PermissionDenied):
        rb_views.create_batch(request)
    assert not ReleaseBatch.objects.filter(name="偷偷建批次").exists()


def test_create_batch_requires_name(client, env):
    """批次名为空 ⇒ 报错页，不落库。"""
    user = _grant(env["su"], "add_releasebatch")
    client.force_login(user)
    resp = client.post("/release_batch/create/", {"name": "  "})
    assert resp.status_code == 200
    assert not ReleaseBatch.objects.exists()


def test_create_batch_invalid_policy_falls_back_to_strict(client, env):
    """非法卡点强度 ⇒ 落回 strict。"""
    user = _grant(env["su"], "add_releasebatch")
    client.force_login(user)
    client.post("/release_batch/create/", {"name": "强度非法", "policy": "whatever"})
    assert ReleaseBatch.objects.get(name="强度非法").policy == "strict"


# ---------------------------------------------------------------- 可见范围


def test_visibility_scope_for_normal_user(client, env):
    """普通用户只看**自己创建**的批次（设计稿 §7）。"""
    user = _grant(env["other"], "view_releasebatch")
    client.force_login(user)
    mine = _mk_batch(env, name="我建的批次", created_by=env["other"].username)
    _mk_batch(env, name="别人建的批次", created_by=env["su"].username)

    resp = client.get("/release_batch/list/")

    assert resp.status_code == 200
    body = resp.content.decode()
    assert "我建的批次" in body
    assert "别人建的批次" not in body
    # 自己建的批次能打开
    assert client.get("/release_batch/detail/%s/" % mine.id).status_code == 200


def test_visibility_scope_for_superuser(client, env):
    """超管看全量。"""
    client.force_login(env["su"])
    _mk_batch(env, name="甲批次", created_by=env["other"].username)
    _mk_batch(env, name="乙批次", created_by=env["su"].username)

    body = client.get("/release_batch/list/").content.decode()
    assert "甲批次" in body
    assert "乙批次" in body


# ---------------------------------------------------------------- 链接 404 修正
# 关联变更: docs/changelogs/2026-12-28_workflow-exec-order-link-404.md


def test_board_go_execute_link_resolves(client, env):
    """看板「去执行」按钮的 href 必须**能 resolve**。

    回归：原来写死 ``/sql/detail/<id>/``，而平台把 sql app 的路由挂在根路径
    （真实路径 ``/detail/<id>/``）⇒ 一点必 404。
    """
    from django.urls import resolve

    user = _grant(env["su"], "view_releasebatch")
    client.force_login(user)
    batch = _mk_batch(env, name="去执行链接批次")
    wf = _mk_wf(env, "去执行工单")
    ReleaseBatchItem.objects.create(batch=batch, workflow=wf, seq=1)

    body = client.get("/release_batch/detail/%s/" % batch.id).content.decode()

    assert 'href="/detail/%s/"' % wf.id in body
    assert "/sql/detail/" not in body
    # 链接目标真的能解析出视图（不只是字符串对）
    assert resolve("/detail/%s/" % wf.id)


def test_demand_url_rendered_as_link_only_when_http(client, env):
    """需求链接填了**非 URL** ⇒ 按纯文本显示，不渲染成相对链接（否则一点 404）。"""
    user = _grant(env["su"], "view_releasebatch")
    client.force_login(user)
    batch = _mk_batch(env, name="需求链接批次", demand_url="阿三大苏打")

    body = client.get("/release_batch/detail/%s/" % batch.id).content.decode()

    assert 'href="阿三大苏打"' not in body
    assert "需求 / 上线单：阿三大苏打" in body


def test_demand_url_rendered_as_link_when_http(client, env):
    """需求链接填了真 URL ⇒ 仍然是外链（行为不变）。"""
    user = _grant(env["su"], "view_releasebatch")
    client.force_login(user)
    batch = _mk_batch(env, name="需求链接批次2", demand_url="http://demand/9")

    body = client.get("/release_batch/detail/%s/" % batch.id).content.decode()

    assert 'href="http://demand/9"' in body


def test_list_page_demand_url_not_link(client, env):
    """批次列表页的「需求单」列同样不把非 URL 渲染成链接。"""
    user = _grant(env["su"], "view_releasebatch")
    client.force_login(user)
    _mk_batch(env, name="列表需求链接批次", demand_url="阿三大苏打")

    body = client.get("/release_batch/list/").content.decode()

    assert 'href="阿三大苏打"' not in body
    assert "阿三大苏打" in body
