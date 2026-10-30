"""RaccoonX 巡检 Phase 1 · 视图与权限单测。

## 关联 changelog: docs/changelogs/2026-10-29_raccoonx-phase1-implementation.md §9
## 关联设计: docs/designs/2026-10-28_raccoonx-integration-design-v2.md §3.8 + §4

覆盖:
1. 4 个 perm 各自的行为
2. 实例隔离: 业务 RD 只能看到有 instancepermission 的实例
3. DBA / DBA组长 / superuser 看全量
4. 未登录 → 302
5. 越权访问详情 → 403
6. 复制 SQL 端点: AJAX 取原文 (不进 HTML) + 越权防护
"""
import pytest
from django.core.exceptions import PermissionDenied
from django.test import Client, RequestFactory
from django.urls import reverse

from sql.extensions.sql_inspect.models import (
    InspectFinding,
    InspectIndexAdvice,
    InspectTask,
)
from sql.extensions.sql_inspect import views as si_views
from sql.models import Instance, ResourceGroup, Users

pytestmark = pytest.mark.django_db


def _mk_instance(name):
    return Instance.objects.create(
        instance_name=name, type="master", db_type="mysql",
        host="127.0.0.1", port=3306, user="u", password="p",
    )


def _mk_user(username, superuser=False):
    return Users.objects.create_superuser(
        username=username, password="pwd", email="%s@test.local" % username,
    ) if superuser else Users.objects.create_user(
        username=username, password="pwd", email="%s@test.local" % username,
    )


def _grant(user, perm):
    user.user_permissions.add(
        __import__("django.contrib.auth.models", fromlist=["Permission"])
        .Permission.objects.get(codename=perm)
    )


@pytest.fixture
def env():
    inst_a = _mk_instance("si_inst_a")
    inst_b = _mk_instance("si_inst_b")
    su = _mk_user("si_admin", superuser=True)
    rd = _mk_user("si_rd")
    # 业务 RD 只对 inst_a 有权限 (Archery 的实例可见性 = 资源组间接关联)
    rg = ResourceGroup.objects.create(
        group_name="si_rd_group", group_parent_id=0, is_deleted=0,
    )
    # ⚠️ Users.resource_group / Instance.resource_group 是 M2M, 反向访问器是
    #    users_set / instance_set (不是 users / instance)
    rg.users_set.add(rd)
    rg.instance_set.add(inst_a)
    task_a = InspectTask.objects.create(
        instance=inst_a, db_name="db_a", status="success", created_by=su,
        inspector_token="archery-1", health_score=88,
        risk_high=1, risk_medium=2, risk_low=3, risk_info=0,
    )
    task_b = InspectTask.objects.create(
        instance=inst_b, db_name="db_b", status="running", created_by=su,
        inspector_token="archery-2",
    )
    finding = InspectFinding.objects.create(
        task=task_a, level="high", category="index", title="缺失索引",
        description="缺索引", suggested_sql="CREATE INDEX idx_x ON t (c);",
        affected_object="db_a.t.c",
    )
    advice = InspectIndexAdvice.objects.create(
        task=task_a, level="high", affected_object="db_a.t.c",
        affected_table="t", affected_column="c", affected_schema="db_a",
        suggested_sql="CREATE INDEX `idx_t_c` ON `db_a`.`t` (`c`);",
        rows_examined=1500000, rows_sent=100,
    )
    return dict(inst_a=inst_a, inst_b=inst_b, su=su, rd=rd, rg=rg,
                task_a=task_a, task_b=task_b, finding=finding, advice=advice)


# ===========================================================================
# 未登录
# ===========================================================================

def test_anonymous_redirects_to_login(env):
    c = Client(raise_request_exception=False)
    r = c.get(reverse("sql_inspect:task_list"))
    assert r.status_code == 302, "未登录应跳转登录页, 实际 %s" % r.status_code


# ===========================================================================
# perm 守卫
#
# ⚠️ 为什么用 RequestFactory 直接调 view, 不用 client.get() 断言 403:
# 本项目 (上游同样) 的 403 错误页渲染链会先渲染 common/templates/errors/403.html
# → extends base.html → 走 global_info 上下文处理器 → 查 DB
# → 而 PermissionDenied 是在 TestCase 的 atomic 块内抛出的, 事务已被标记
#   needs_rollback → 403 页渲染的 DB 查询报 TransactionManagementError
# → 500 错误页 → session.save() 再报 (2006)
# **这是项目既有行为, 不是本次改动引入** (已用上游 ddl_sync:pair_list 做对照实验坐实)。
# 生产环境不受影响 (Django 的 convert_exception_to_response 会正常返回 403 页),
# 真实 HTTP 的 403 验证放在 134 dev E2E 里做。
# ========================================================================


def _call_view(view_func, user, method="get", url="/", **kwargs):
    rf = RequestFactory()
    request = getattr(rf, method)(url, **kwargs)
    request.user = user
    return view_func(request)


def test_view_perm_required_for_task_list(env):
    rd = env["rd"]
    with pytest.raises(PermissionDenied):
        _call_view(si_views.task_list, rd, url=reverse("sql_inspect:task_list"))


def test_add_perm_required_for_start(env):
    rd = env["rd"]
    with pytest.raises(PermissionDenied):
        _call_view(si_views.api_start, rd, method="post",
                   url=reverse("sql_inspect:api_start"),
                   data={"instance_id": env["inst_a"].id})


def test_change_perm_required_for_cancel(env):
    rd = env["rd"]
    with pytest.raises(PermissionDenied):
        _call_view(si_views.api_cancel, rd, method="post",
                   url=reverse("sql_inspect:api_cancel",
                               args=[env["task_b"].id]))


def test_view_perm_granted_shows_list(env):
    rd = env["rd"]
    _grant(rd, "view_inspecttask")
    c = Client(raise_request_exception=False)
    c.force_login(rd)
    r = c.get(reverse("sql_inspect:task_list"))
    assert r.status_code == 200


def test_superuser_can_see_list(env):
    c = Client(raise_request_exception=False)
    c.force_login(env["su"])
    r = c.get(reverse("sql_inspect:task_list"))
    assert r.status_code == 200
    body = r.content.decode("utf-8")
    assert "si_inst_a" in body
    assert "si_inst_b" in body


# ===========================================================================
# 实例隔离
# ===========================================================================

def test_rd_only_sees_own_instance(env):
    rd = env["rd"]
    _grant(rd, "view_inspecttask")
    c = Client(raise_request_exception=False)
    c.force_login(rd)
    r = c.get(reverse("sql_inspect:task_list"))
    body = r.content.decode("utf-8")
    assert "si_inst_a" in body, "有权限的实例应可见"
    assert "si_inst_b" not in body, "无权限的实例不该出现"


def test_rd_cannot_open_other_instance_detail(env):
    rd = env["rd"]
    with pytest.raises(PermissionDenied):
        _call_view(si_views.task_detail, rd,
                   url=reverse("sql_inspect:task_detail",
                               args=[env["task_b"].id]))


def test_rd_can_open_own_instance_detail(env):
    rd = env["rd"]
    _grant(rd, "view_inspecttask")
    c = Client(raise_request_exception=False)
    c.force_login(rd)
    r = c.get(reverse("sql_inspect:task_detail", args=[env["task_a"].id]))
    assert r.status_code == 200


def test_dba_group_sees_all(env):
    from django.contrib.auth.models import Group
    dba = _mk_user("si_dba")
    dba.groups.add(Group.objects.create(name="DBA"))
    _grant(dba, "view_inspecttask")
    c = Client(raise_request_exception=False)
    c.force_login(dba)
    r = c.get(reverse("sql_inspect:task_list"))
    body = r.content.decode("utf-8")
    assert "si_inst_a" in body and "si_inst_b" in body


# ===========================================================================
# 批量体检弹窗 · 资源组下拉 (2026-10-29 修复)
#
# ⚠️ 这组测试是补上 Phase 1.5 的覆盖缺口:
#    之前**没有任何测试断言 task_list 的 resource_groups 上下文**,
#    只测了 api_batch_start (走 group.instance_set, 另一条能工作的代码路径),
#    于是"下拉恒空"这个 bug 一直没人发现。
#
# ⚠️ 全部用**真实模型对象** —— Instance.resource_group 是 M2M,
#    手搓假对象会把 bug 一起 mock 掉。
# ===========================================================================

def test_task_list_dropdown_has_resource_group(env):
    """superuser 的批量体检下拉里必须有资源组 (曾恒空)。"""
    c = Client(raise_request_exception=False)
    c.force_login(env["su"])
    r = c.get(reverse("sql_inspect:task_list"))
    assert r.status_code == 200
    body = r.content.decode("utf-8")
    # option 文案: "<组名> (<N> 个实例)"
    assert "si_rd_group (1 个实例)" in body, "批量体检下拉里应有 si_rd_group"
    assert '<option value="%s"' % env["rg"].group_id in body


def test_task_list_dropdown_only_visible_instances_groups(env):
    """只列"当前用户可见实例所属的资源组" —— 别人的组不该出现在下拉里。"""
    # inst_b 所在组, 但 rd 不在这个组 → rd 看不到 inst_b
    rg_b = ResourceGroup.objects.create(
        group_name="si_b_only_group", group_parent_id=0, is_deleted=0,
    )
    rg_b.instance_set.add(env["inst_b"])

    _grant(env["rd"], "view_inspecttask")
    c = Client(raise_request_exception=False)
    c.force_login(env["rd"])
    r = c.get(reverse("sql_inspect:task_list"))
    body = r.content.decode("utf-8")
    assert "si_rd_group" in body, "rd 自己在的组应该出现"
    assert "si_b_only_group" not in body, "rd 看不到的组不该出现在下拉里"

    # superuser 看全量 → 该组应该出现
    c2 = Client(raise_request_exception=False)
    c2.force_login(env["su"])
    body2 = c2.get(reverse("sql_inspect:task_list")).content.decode("utf-8")
    assert "si_b_only_group" in body2, "superuser 看全量, 该组应该出现"


def test_task_list_dropdown_instance_in_multiple_groups(env):
    """一个实例属于多个组时, 每个组下都要列出它 (M2M 语义)。"""
    rg2 = ResourceGroup.objects.create(
        group_name="si_multi_group", group_parent_id=0, is_deleted=0,
    )
    rg2.instance_set.add(env["inst_a"])

    c = Client(raise_request_exception=False)
    c.force_login(env["su"])
    body = c.get(reverse("sql_inspect:task_list")).content.decode("utf-8")
    assert "si_rd_group (1 个实例)" in body
    assert "si_multi_group (1 个实例)" in body


def test_task_list_dropdown_skips_deleted_group(env):
    """is_deleted=1 的组不该出现在下拉里。"""
    env["rg"].is_deleted = 1
    env["rg"].save()
    c = Client(raise_request_exception=False)
    c.force_login(env["su"])
    body = c.get(reverse("sql_inspect:task_list")).content.decode("utf-8")
    assert "si_rd_group" not in body, "已删除的组不该出现在下拉里"


# ===========================================================================
# 复制 SQL 端点
# ===========================================================================

def test_copy_sql_returns_original_text(env):
    c = Client(raise_request_exception=False)
    c.force_login(env["su"])
    r = c.get(reverse("sql_inspect:api_copy_sql",
                       args=[env["task_a"].id, env["finding"].id]))
    assert r.status_code == 200
    data = r.json()
    assert data["status"] == 0
    assert data["data"]["suggested_sql"] == "CREATE INDEX idx_x ON t (c);"
    assert data["data"]["level"] == "high"
    assert data["data"]["affected_object"] == "db_a.t.c"


def test_copy_advice_sql_returns_ddl(env):
    c = Client(raise_request_exception=False)
    c.force_login(env["su"])
    r = c.get(reverse("sql_inspect:api_copy_advice_sql",
                       args=[env["task_a"].id, env["advice"].id]))
    assert r.status_code == 200
    data = r.json()
    assert data["status"] == 0
    assert data["data"]["suggested_sql"].startswith("CREATE INDEX")


def test_copy_sql_cross_task_is_404(env):
    """finding 不属于该 task → 404 (防越权拿别的任务的 SQL)"""
    c = Client(raise_request_exception=False)
    c.force_login(env["su"])
    r = c.get(reverse("sql_inspect:api_copy_sql",
                       args=[env["task_b"].id, env["finding"].id]))
    assert r.status_code == 404


def test_detail_page_does_not_inline_sql(env):
    """⚠️ 设计要求: SQL 不塞进 HTML (XSS 风险), 要走 AJAX 取。"""
    c = Client(raise_request_exception=False)
    c.force_login(env["su"])
    r = c.get(reverse("sql_inspect:task_detail", args=[env["task_a"].id]))
    body = r.content.decode("utf-8")
    assert "CREATE INDEX idx_x ON t (c);" not in body, \
        "SQL 不该直接出现在 HTML 里, 必须走 AJAX"
    assert "CREATE INDEX `idx_t_c`" not in body, \
        "索引建议 DDL 也不该直接出现在 HTML 里"


def test_task_status_endpoint(env):
    c = Client(raise_request_exception=False)
    c.force_login(env["su"])
    r = c.get(reverse("sql_inspect:api_task_status", args=[env["task_a"].id]))
    assert r.status_code == 200
    data = r.json()
    assert data["status"] == 0
    assert data["data"]["status"] == "success"
    assert data["data"]["health_score"] == 88
    assert data["data"]["risk_high"] == 1


def test_api_start_rejects_duplicate_running_task(env, monkeypatch):
    """同一实例已有 running 任务 → 拒绝"""
    c = Client(raise_request_exception=False)
    c.force_login(env["su"])
    r = c.post(reverse("sql_inspect:api_start"),
               {"instance_id": env["inst_b"].id})
    assert r.status_code == 200
    data = r.json()
    assert data["status"] == 1, "重复提交应被拒: %s" % data
    assert "在跑" in data["msg"]


def test_api_start_creates_task(env, monkeypatch):
    """新建任务 + 排异步 (异步排程用 monkeypatch 挡掉, 不真跑)"""
    from sql.extensions.sql_inspect import tasks as t

    called = {}
    monkeypatch.setattr(t, "schedule_run", lambda tid: called.setdefault("id", tid))
    c = Client(raise_request_exception=False)
    c.force_login(env["su"])
    r = c.post(reverse("sql_inspect:api_start"),
               {"instance_id": env["inst_a"].id, "db_name": "db_a"})
    assert r.status_code == 200
    data = r.json()
    assert data["status"] == 0, data
    new_id = data["data"]["task_id"]
    task = InspectTask.objects.get(pk=new_id)
    assert task.inspector_token == "archery-%s" % new_id
    assert task.status == "queued"
    assert called.get("id") == new_id
