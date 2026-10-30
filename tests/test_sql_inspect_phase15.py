"""RaccoonX 巡检 Phase 1.5 · 补齐能力单测 (B1/B2/B3/B5)。

## CUSTOM-MODIFIED: RaccoonX 接入 Archery Phase 1.5 @ 2026-10-29 @ mavis
## 关联 changelog: docs/changelogs/2026-10-29_sql-inspect-phase15-capability-gap-fill.md

覆盖:
1. ★ B3 路径穿越防御 —— 文件名白名单 (安全关键)
2. B3 报告下载 —— 二进制 + PK 头校验 + 404
3. B1 django-q2 调度同步 —— 先删后建 / 停用即撤
4. B1 定时入口 scheduled_run —— 建 task / 跳过在跑的 / 停用不跑
5. B2 批量建任务 —— 跳过重复 / source 正确
6. ★ 并发闸门 —— 上限生效 / 释放后可再抢
7. B2 批量 API —— 越权用户只能批量自己可见的实例
8. B3 下载 API —— 越权 403 / 无报告文件提示
9. B1 定时配置 API —— 非 DBA 403 / cron 非法拒绝
10. B5 通知 —— 手动触发不发 / 批量触发发群
"""
import ast

import pytest
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.test import Client, RequestFactory
from django.urls import reverse

from django_q.models import Schedule

from sql.extensions.sql_inspect import tasks as t
from sql.extensions.sql_inspect.models import InspectSchedule, InspectTask
from sql.extensions.sql_inspect.services import notify as si_notify
from sql.extensions.sql_inspect.services import scheduler as si_scheduler
from sql.extensions.sql_inspect.services.raccoonx_client import (
    RaccoonXClient,
    RaccoonXError,
    sanitize_report_name,
)
from sql.extensions.sql_inspect import views as si_views
from sql.models import Instance, ResourceGroup, Users

pytestmark = pytest.mark.django_db


# ===========================================================================
# fixtures
# ===========================================================================

def _mk_instance(name, group=None):
    inst = Instance.objects.create(
        instance_name=name, type="master", db_type="mysql",
        host="127.0.0.1", port=3306, user="u", password="p",
    )
    # ⚠️ resource_group 是 M2M —— 不能在 create() 里直接赋值 (TypeError),
    #    必须 create 之后用 .set()
    if group is not None:
        inst.resource_group.set([group])
    return inst


def _mk_user(username, superuser=False):
    if superuser:
        return Users.objects.create_superuser(
            username=username, password="pwd", email="%s@test.local" % username,
        )
    return Users.objects.create_user(
        username=username, password="pwd", email="%s@test.local" % username,
    )


@pytest.fixture
def env(monkeypatch):
    """挡掉真实 HTTP 与真实入队 —— 不往 qcluster 的 broker 里丢测试消息。"""
    monkeypatch.setattr(t, "schedule_run", lambda task_id: None)
    monkeypatch.setattr(t, "schedule_poll", lambda task_id, poll_count=0: None)

    group = ResourceGroup.objects.create(
        group_name="si_p15_group", group_parent_id=0, is_deleted=0,
    )
    # ⚠️ rd 单独一个组, 且该组**不含** inst_b ——
    #    否则 rd 在批量时也能看到 inst_b, "越权看不到" 的断言失去意义
    #    (Archery 的实例可见性 = 资源组间接关联: 用户在组里就能看到组内全部实例)
    group_rd = ResourceGroup.objects.create(
        group_name="si_p15_group_rd", group_parent_id=0, is_deleted=0,
    )
    inst_a = _mk_instance("si_p15_a", group)
    inst_b = _mk_instance("si_p15_b", group)
    su = _mk_user("si_p15_admin", superuser=True)
    rd = _mk_user("si_p15_rd")
    group_rd.users_set.add(rd)
    group_rd.instance_set.add(inst_a)

    # 清掉可能残留的并发槽位
    for i in range(8):
        cache.delete("%s%d" % (t.SLOT_KEY_PREFIX, i))

    return {
        "group": group, "group_rd": group_rd,
        "inst_a": inst_a, "inst_b": inst_b,
        "su": su, "rd": rd,
    }


def _grant(user, perm):
    """给用户授某个 model 权限 (codename)。"""
    from django.contrib.auth.models import Permission

    user.user_permissions.add(Permission.objects.get(codename=perm))


def _call_view(view_func, user, method="get", url="/", data=None):
    """直接调 view 断言 PermissionDenied。

    ⚠️ 不用 client.get() 断言 403 —— 本项目的 403 错误页渲染链会先渲染
    errors/403.html → extends base.html → 走 global_info 上下文处理器查 DB,
    而 PermissionDenied 是在 TestCase 的 atomic 块内抛出的, 事务已 needs_rollback
    → 403 页渲染的 DB 查询报 TransactionManagementError → 500。
    这是项目既有行为 (Phase 1 已坐实), 真实 HTTP 的 403 验证放在 134 dev E2E。
    """
    rf = RequestFactory()
    if method == "post":
        request = rf.post(url, data or {})
    else:
        request = rf.get(url, data or {})
    request.user = user
    return view_func(request)


# ===========================================================================
# 1) ★ B3 路径穿越防御
# ===========================================================================

def test_sanitize_report_name_rejects_path_traversal():
    """上游 /api/download_file 的 name 完全不做净化 → Archery 侧必须自己挡。"""
    bad = [
        "../etc/passwd",
        "../../etc/shadow",
        "..",
        ".",
        "a/b.docx",
        "a\\b.docx",
        "....//....//etc/passwd",
        "x.docx/../../etc/passwd",
        ".hidden.docx",
        "x.txt",
        "x.pdf",
        "",
        None,
    ]
    for name in bad:
        assert sanitize_report_name(name) == "", "必须拒绝: %r" % (name,)


def test_sanitize_report_name_accepts_real_report():
    good = "MySQL巡检报告_API-archery-25_20261029_143013.docx"
    assert sanitize_report_name(good) == good
    assert sanitize_report_name("report-2026.docx") == "report-2026.docx"
    assert sanitize_report_name("报告_A.docx") == "报告_A.docx"


def test_sanitize_report_name_rejects_encoded_separator():
    assert sanitize_report_name("a%2f..%2fetc%2fpasswd") == ""
    assert sanitize_report_name("a%5c..%5cetc") == ""


# ===========================================================================
# 2) B3 报告下载
# ===========================================================================

class _FakeResp:
    def __init__(self, status_code=200, content=b""):
        self.status_code = status_code
        self.content = content
        self.text = "err" if status_code >= 400 else ""


def test_download_report_file_success(monkeypatch):
    payload = b"PK\x03\x04" + b"x" * 100

    def fake_get(url, params=None, headers=None, timeout=None):
        assert params["name"].endswith(".docx")
        return _FakeResp(200, payload)

    monkeypatch.setattr(
        "sql.extensions.sql_inspect.services.raccoonx_client.requests.get", fake_get,
    )
    client = RaccoonXClient()
    content, name = client.download_report_file("报告_x.docx")
    assert content == payload
    assert name == "报告_x.docx"


def test_download_report_file_404(monkeypatch):
    monkeypatch.setattr(
        "sql.extensions.sql_inspect.services.raccoonx_client.requests.get",
        lambda *a, **kw: _FakeResp(404, b"nope"),
    )
    with pytest.raises(RaccoonXError):
        RaccoonXClient().download_report_file("x.docx")


def test_download_report_file_rejects_non_docx(monkeypatch):
    """返回的不是 docx (缺 PK 头) → 必须报错, 不能把垃圾文件给用户。"""
    monkeypatch.setattr(
        "sql.extensions.sql_inspect.services.raccoonx_client.requests.get",
        lambda *a, **kw: _FakeResp(200, b"<html>404</html>"),
    )
    with pytest.raises(RaccoonXError):
        RaccoonXClient().download_report_file("x.docx")


def test_download_report_file_rejects_traversal_before_request(monkeypatch):
    """非法文件名必须在**发请求之前**就被挡下 (不能先发出去再判断)。"""
    called = []

    def fake_get(*a, **kw):
        called.append(1)
        return _FakeResp(200, b"PK")

    monkeypatch.setattr(
        "sql.extensions.sql_inspect.services.raccoonx_client.requests.get", fake_get,
    )
    with pytest.raises(RaccoonXError):
        RaccoonXClient().download_report_file("../../etc/passwd")
    assert not called, "非法文件名不该发出任何请求"


# ===========================================================================
# 3) B1 django-q2 调度同步
# ===========================================================================

def test_sync_schedule_creates_q_schedule(env):
    from django_q.models import Schedule

    sched = InspectSchedule.objects.create(
        name="p15_sched", cron_expression="0 3 * * *", enabled=True,
        created_by=env["su"],
    )
    sched.instances.set([env["inst_a"]])

    assert si_scheduler.sync_schedule(sched) is True
    sched.refresh_from_db()
    assert sched.q_schedule_name == "sql_inspect_%s" % sched.id

    obj = Schedule.objects.filter(name=sched.q_schedule_name).first()
    assert obj is not None
    # ⚠️ django-q2 的 schedule_type 是**单字符枚举**, cron 对应 'C' (不是 "cron")
    assert obj.schedule_type == "C"
    assert obj.cron == "0 3 * * *"
    assert obj.func == si_scheduler.SCHEDULED_RUN_FUNC
    assert obj.repeats == -1
    # ⚠️ args 必须是 **tuple 字面量** —— django-q2 用 ast.literal_eval 解析,
    #    非 tuple 的单值会被包成 ([x],) → 目标函数收到 list 而不是 int
    assert ast.literal_eval(obj.args) == (sched.id,)
    # next_run 必须被 django-q2 算出来 (croniter 可用才会算)
    assert obj.next_run is not None, "croniter 缺失时 next_run 算不出来"


def test_sync_schedule_disabled_removes_q_schedule(env):
    from django_q.models import Schedule

    sched = InspectSchedule.objects.create(
        name="p15_sched2", cron_expression="0 3 * * *", enabled=True,
        created_by=env["su"],
    )
    si_scheduler.sync_schedule(sched)
    assert Schedule.objects.filter(name=sched.q_schedule_name).exists()

    sched.enabled = False
    sched.save(update_fields=["enabled"])
    si_scheduler.sync_schedule(sched)
    assert not Schedule.objects.filter(name=sched.q_schedule_name).exists()


def test_sync_schedule_is_idempotent(env):
    """反复同步不能堆出多个 Schedule (改 cron 走先删后建)。"""
    from django_q.models import Schedule

    sched = InspectSchedule.objects.create(
        name="p15_sched3", cron_expression="0 3 * * *", enabled=True,
        created_by=env["su"],
    )
    si_scheduler.sync_schedule(sched)
    sched.cron_expression = "0 4 * * *"
    sched.save(update_fields=["cron_expression"])
    si_scheduler.sync_schedule(sched)

    name = si_scheduler.q_schedule_name(sched.id)
    assert Schedule.objects.filter(name=name).count() == 1
    assert Schedule.objects.get(name=name).cron == "0 4 * * *"


def test_sync_schedule_rejects_empty_cron(env):
    sched = InspectSchedule.objects.create(
        name="p15_sched4", cron_expression="", enabled=True, created_by=env["su"],
    )
    assert si_scheduler.sync_schedule(sched) is False


def test_sync_schedule_uses_own_cluster_name(env):
    """★ 回归防护: Schedule.cluster 必须是**本环境自己的** cluster 名。

    django-q2 的 scheduler 只处理 `cluster IS NULL`(且本机是默认 cluster) 或
    `cluster == Conf.CLUSTER_NAME` 的记录。

    ⚠️ 134 dev 与 110 prod **共用同一个 MySQL** → django_q.Schedule 表是共享的:
      - cluster 写死成固定值 → 两边都不执行 → 110 prod 的定时巡检根本跑不起来
      - cluster 留空            → 两边都执行   → 同一个巡检跑两遍 (重复巡检 + 重复通知)
    """
    from django_q.conf import Conf

    sched = InspectSchedule.objects.create(
        name="p15_sched_cluster", cron_expression="0 3 * * *", enabled=True,
        created_by=env["su"],
    )
    si_scheduler.sync_schedule(sched)

    obj = Schedule.objects.filter(name=si_scheduler.q_schedule_name(sched.id)).first()
    assert obj is not None
    assert obj.cluster == Conf.CLUSTER_NAME, (
        "cluster 必须是本环境 cluster 名 (%s), 实际 %s"
        % (Conf.CLUSTER_NAME, obj.cluster)
    )
    # 绝不能是硬编码的固定值
    assert obj.cluster != "sql-inspect", "cluster 不能写死 —— 两套环境会互相不执行"


def test_cluster_name_helper_matches_django_q_conf():
    from django_q.conf import Conf

    assert si_scheduler._cluster_name() == Conf.CLUSTER_NAME


# ===========================================================================
# 4) B1 定时入口
# ===========================================================================

def test_scheduled_run_creates_tasks_with_schedule_source(env):
    sched = InspectSchedule.objects.create(
        name="p15_run", cron_expression="0 3 * * *", enabled=True,
        created_by=env["su"],
    )
    sched.instances.set([env["inst_a"], env["inst_b"]])

    created = t.scheduled_run(sched.id)
    assert len(created) == 2
    tasks = InspectTask.objects.filter(id__in=created)
    assert tasks.count() == 2
    assert all(x.source == "schedule" for x in tasks)
    # 巡检标识必须是 archery-<id> —— 否则 RaccoonX 那边报告名匹配不上
    for x in tasks:
        assert x.inspector_token == "archery-%s" % x.id
        assert x.created_by_id == env["su"].id

    sched.refresh_from_db()
    assert sched.last_run_at is not None


def test_scheduled_run_skips_instance_with_running_task(env):
    InspectTask.objects.create(
        instance=env["inst_a"], status="running", created_by=env["su"],
        inspector_token="archery-x",
    )
    sched = InspectSchedule.objects.create(
        name="p15_run2", cron_expression="0 3 * * *", enabled=True,
        created_by=env["su"],
    )
    sched.instances.set([env["inst_a"], env["inst_b"]])

    created = t.scheduled_run(sched.id)
    assert len(created) == 1, "已有任务在跑的实例必须跳过"


def test_scheduled_run_disabled_does_nothing(env):
    sched = InspectSchedule.objects.create(
        name="p15_run3", cron_expression="0 3 * * *", enabled=False,
        created_by=env["su"],
    )
    sched.instances.set([env["inst_a"]])
    assert t.scheduled_run(sched.id) == []
    assert InspectTask.objects.count() == 0


def test_scheduled_run_no_instances(env):
    sched = InspectSchedule.objects.create(
        name="p15_run4", cron_expression="0 3 * * *", enabled=True,
        created_by=env["su"],
    )
    assert t.scheduled_run(sched.id) == []


# ===========================================================================
# 5) B2 批量建任务
# ===========================================================================

def test_create_batch_tasks(env):
    created, skipped = t.create_batch_tasks(
        [env["inst_a"], env["inst_b"]], env["su"],
    )
    assert len(created) == 2
    assert skipped == []
    assert all(
        InspectTask.objects.get(pk=i).source == "batch" for i in created
    )


def test_create_batch_tasks_skips_running(env):
    InspectTask.objects.create(
        instance=env["inst_a"], status="running", created_by=env["su"],
        inspector_token="archery-x",
    )
    created, skipped = t.create_batch_tasks(
        [env["inst_a"], env["inst_b"]], env["su"],
    )
    assert len(created) == 1
    assert len(skipped) == 1


# ===========================================================================
# 6) ★ 并发闸门
# ===========================================================================

def test_slot_limit_is_enforced(env, monkeypatch):
    monkeypatch.setattr(t, "_max_concurrent", lambda: 2)
    assert t._acquire_inspect_slot(101) != ""
    assert t._acquire_inspect_slot(102) != ""
    assert t._acquire_inspect_slot(103) == "", "超过上限必须抢不到"


def test_slot_release_allows_reuse(env, monkeypatch):
    monkeypatch.setattr(t, "_max_concurrent", lambda: 2)
    key = t._acquire_inspect_slot(201)
    assert key != ""
    assert t._acquire_inspect_slot(202) != ""
    assert t._acquire_inspect_slot(203) == ""
    t._release_inspect_slot(201)
    assert t._acquire_inspect_slot(203) != "", "释放后必须能再抢到"


def test_release_only_own_slot(env, monkeypatch):
    monkeypatch.setattr(t, "_max_concurrent", lambda: 2)
    t._acquire_inspect_slot(301)
    t._acquire_inspect_slot(302)
    t._release_inspect_slot(999)  # 不是自己的槽位
    assert t._acquire_inspect_slot(303) == "", "不能释放别人的槽位"


# ===========================================================================
# 7) B2 批量 API
# ===========================================================================

def test_api_batch_start_admin_sees_all(env):
    c = Client()
    c.force_login(env["su"])
    r = c.post(reverse("sql_inspect:api_batch_start"), {"group_id": env["group"].group_id})
    assert r.status_code == 200
    data = r.json()
    assert data["status"] == 0
    assert data["data"]["count"] == 2


def test_api_batch_start_restricted_user_only_own_instances(env):
    """普通用户只能批量自己资源组里的实例 (inst_b 不在其组 → 看不到)。

    ⚠️ 这里必须给 rd 授 add_inspecttask —— 否则被 perm 挡在装饰器那一层,
    根本走不到"批量范围受可见性限制"这段逻辑。
    """
    _grant(env["rd"], "add_inspecttask")
    c = Client(raise_request_exception=False)
    c.force_login(env["rd"])
    r = c.post(reverse("sql_inspect:api_batch_start"), {"group_id": env["group"].group_id})
    assert r.status_code == 200
    data = r.json()
    assert data["status"] == 0
    assert data["data"]["count"] == 1, "普通用户只能批量自己可见的实例"


def test_api_batch_start_requires_param(env):
    c = Client()
    c.force_login(env["su"])
    r = c.post(reverse("sql_inspect:api_batch_start"), {})
    assert r.status_code == 200
    assert r.json()["status"] == 1


# ===========================================================================
# 8) B3 下载 API
# ===========================================================================

def test_api_download_report_success(env, monkeypatch):
    task = InspectTask.objects.create(
        instance=env["inst_a"], status="success", created_by=env["su"],
        inspector_token="archery-1", report_url="MySQL巡检报告_API-archery-1.docx",
    )

    def fake_download(self, name):
        return (b"PK\x03\x04payload", name)

    monkeypatch.setattr(RaccoonXClient, "download_report_file", fake_download)

    c = Client()
    c.force_login(env["su"])
    r = c.get(reverse("sql_inspect:api_download_report", args=[task.id]))
    assert r.status_code == 200
    assert r.content.startswith(b"PK")
    assert "attachment" in r["Content-Disposition"]


def test_api_download_report_forbidden_for_other_user(env, monkeypatch):
    task = InspectTask.objects.create(
        instance=env["inst_b"], status="success", created_by=env["su"],
        inspector_token="archery-2", report_url="x.docx",
    )
    monkeypatch.setattr(
        RaccoonXClient, "download_report_file",
        lambda self, name: (b"PK", name),
    )
    # rd 只看得到 inst_a → 访问 inst_b 的报告必须被拒
    with pytest.raises(PermissionDenied):
        _call_view(si_views.api_download_report, env["rd"],
                   url=reverse("sql_inspect:api_download_report", args=[task.id]))


def test_api_download_report_without_report(env):
    task = InspectTask.objects.create(
        instance=env["inst_a"], status="success", created_by=env["su"],
        inspector_token="archery-3", report_url="",
    )
    c = Client()
    c.force_login(env["su"])
    r = c.get(reverse("sql_inspect:api_download_report", args=[task.id]))
    assert r.status_code == 200
    assert r.json()["status"] == 1


# ===========================================================================
# 9) B1 定时配置 API
# ===========================================================================

def test_api_schedule_save_admin(env):
    c = Client()
    c.force_login(env["su"])
    r = c.post(reverse("sql_inspect:api_schedule_save"), {
        "name": "p15_api_sched",
        "cron": "0 3 * * *",
        "instance_ids": str(env["inst_a"].id),
        "enabled": "1",
        "notify_high_risk": "1",
        "notify_daily_report": "1",
    })
    assert r.status_code == 200
    data = r.json()
    assert data["status"] == 0
    sched = InspectSchedule.objects.get(pk=data["data"]["schedule_id"])
    assert sched.name == "p15_api_sched"
    assert list(sched.instances.all()) == [env["inst_a"]]


def test_api_schedule_save_non_dba_forbidden(env):
    """普通用户不能管定时配置 (视图与菜单用同一个判据)。"""
    with pytest.raises(PermissionDenied):
        _call_view(si_views.api_schedule_save, env["rd"], method="post",
                   url=reverse("sql_inspect:api_schedule_save"),
                   data={"name": "x", "cron": "0 3 * * *",
                         "instance_ids": str(env["inst_a"].id)})


def test_api_schedule_save_rejects_bad_cron(env):
    c = Client()
    c.force_login(env["su"])
    r = c.post(reverse("sql_inspect:api_schedule_save"), {
        "name": "bad", "cron": "not a cron", "instance_ids": str(env["inst_a"].id),
    })
    assert r.status_code == 200
    assert r.json()["status"] == 1


def test_api_schedule_save_requires_instance(env):
    c = Client()
    c.force_login(env["su"])
    r = c.post(reverse("sql_inspect:api_schedule_save"), {
        "name": "x", "cron": "0 3 * * *", "instance_ids": "",
    })
    assert r.json()["status"] == 1


def test_api_schedule_toggle_and_delete(env):
    c = Client()
    c.force_login(env["su"])
    r = c.post(reverse("sql_inspect:api_schedule_save"), {
        "name": "toggle_me", "cron": "0 3 * * *",
        "instance_ids": str(env["inst_a"].id), "enabled": "1",
    })
    sid = r.json()["data"]["schedule_id"]

    r = c.post(reverse("sql_inspect:api_schedule_toggle"), {"schedule_id": sid})
    assert r.json()["status"] == 0
    assert InspectSchedule.objects.get(pk=sid).enabled is False

    r = c.post(reverse("sql_inspect:api_schedule_delete"), {"schedule_id": sid})
    assert r.json()["status"] == 0
    assert not InspectSchedule.objects.filter(pk=sid).exists()


def test_valid_cron():
    ok, _ = si_views._valid_cron("0 3 * * *")
    assert ok is True
    ok, _ = si_views._valid_cron("*/30 * * * *")
    assert ok is True
    ok, err = si_views._valid_cron("not a cron")
    assert ok is False and err
    ok, err = si_views._valid_cron("")
    assert ok is False


def test_schedule_page_requires_dba(env):
    with pytest.raises(PermissionDenied):
        _call_view(si_views.schedule_list, env["rd"],
                   url=reverse("sql_inspect:schedule_list"))


def test_schedule_page_admin_ok(env):
    c = Client()
    c.force_login(env["su"])
    r = c.get(reverse("sql_inspect:schedule_list"))
    assert r.status_code == 200
    assert b"sqlins-s-cron" in r.content


# ===========================================================================
# 10) B5 通知
# ===========================================================================

def test_notify_skips_manual_source(env, monkeypatch):
    sent = []
    monkeypatch.setattr(si_notify, "_send_group", lambda msg, task: sent.append(msg) or True)
    task = InspectTask.objects.create(
        instance=env["inst_a"], status="success", created_by=env["su"],
        inspector_token="archery-n1", source="manual", health_score=90,
    )
    result = si_notify.notify_inspect_done(task)
    assert result == {"group": False, "person": False}
    assert not sent, "手动触发不该推通知"


def test_notify_sends_group_for_batch_source(env, monkeypatch):
    sent = []
    monkeypatch.setattr(si_notify, "_send_group", lambda msg, task: sent.append(msg) or True)
    monkeypatch.setattr(si_notify, "_send_person", lambda msg, task: False)
    task = InspectTask.objects.create(
        instance=env["inst_a"], status="success", created_by=env["su"],
        inspector_token="archery-n2", source="batch", health_score=72,
        risk_high=1, risk_medium=1, risk_low=1,
    )
    result = si_notify.notify_inspect_done(task)
    assert result["group"] is True
    assert len(sent) == 1
    assert "实例" in sent[0]
    assert "健康分: 72" in sent[0]


# ===========================================================================
# 2026-10-29 修复: 取实例所属资源组 (M2M, 不是 FK)
#
# ⚠️ 原实现用 getattr(instance,'group_id') —— Instance 上根本没有这个属性,
#    恒返回 None → 批量/定时巡检的钉钉群通知**一直发不出去**,
#    而且日志打的是"资源组没配 webhook" —— 极具误导性。
# ===========================================================================

def test_resource_group_of_finds_m2m_group(env):
    """实例所属资源组要走 M2M 反查。"""
    grp = si_notify._resource_group_of(env["inst_a"])
    assert grp is not None, "应该能查到实例所属的资源组"
    assert grp.group_id == env["group"].group_id


def test_resource_group_of_prefers_group_with_webhook(env):
    """一个实例属于多个组时, 取**配了钉钉 webhook 的那个**。"""
    env["group"].ding_webhook = ""
    env["group"].save()
    grp_with_hook = ResourceGroup.objects.create(
        group_name="si_p15_group_hook", group_parent_id=0, is_deleted=0,
        ding_webhook="https://oapi.dingtalk.com/robot/send?access_token=xxx",
    )
    env["inst_a"].resource_group.add(grp_with_hook)

    grp = si_notify._resource_group_of(env["inst_a"])
    assert grp is not None
    assert grp.group_id == grp_with_hook.group_id, "应该优先取配了 webhook 的组"
    assert grp.ding_webhook


def test_resource_group_of_none_when_no_group(env):
    """实例不属于任何组时返回 None (而不是抛异常)。"""
    env["inst_a"].resource_group.clear()
    assert si_notify._resource_group_of(env["inst_a"]) is None


def test_notify_group_message_reaches_ding_when_webhook_set(env, monkeypatch):
    """端到端: 组配了 webhook → 群通知真的发出去 (之前恒跳过)。"""
    import sys
    import types

    env["group"].ding_webhook = "https://oapi.dingtalk.com/robot/send?access_token=xxx"
    env["group"].save()

    calls = []

    class _FakeMsgSender:
        @staticmethod
        def send_ding(webhook, content):
            calls.append((webhook, content))
            return True

    monkeypatch.setitem(
        sys.modules, "common.utils.sendmsg",
        types.SimpleNamespace(MsgSender=_FakeMsgSender),
    )
    task = InspectTask.objects.create(
        instance=env["inst_a"], status="success", created_by=env["su"],
        inspector_token="archery-n-hook", source="batch", health_score=72,
    )
    si_notify.notify_inspect_done(task)
    assert calls, "配了 webhook 就该真的发出群通知"
    assert calls[0][0] == env["group"].ding_webhook


def test_notify_person_only_when_high_risk(env, monkeypatch):
    person = []
    monkeypatch.setattr(si_notify, "_send_group", lambda msg, task: True)
    monkeypatch.setattr(si_notify, "_send_person", lambda msg, task: person.append(1) or True)

    task = InspectTask.objects.create(
        instance=env["inst_a"], status="success", created_by=env["su"],
        inspector_token="archery-n3", source="schedule", risk_high=0,
    )
    si_notify.notify_inspect_done(task)
    assert not person, "没高风险就不该单独通知本人"

    task2 = InspectTask.objects.create(
        instance=env["inst_a"], status="success", created_by=env["su"],
        inspector_token="archery-n4", source="schedule", risk_high=2,
    )
    si_notify.notify_inspect_done(task2)
    assert len(person) == 1


def test_notify_skipped_when_failed(env, monkeypatch):
    sent = []
    monkeypatch.setattr(si_notify, "_send_group", lambda msg, task: sent.append(1) or True)
    task = InspectTask.objects.create(
        instance=env["inst_a"], status="failed", created_by=env["su"],
        inspector_token="archery-n5", source="schedule",
    )
    result = si_notify.notify_inspect_done(task)
    assert result["group"] is False
    assert not sent


def test_notify_failure_does_not_raise(env, monkeypatch):
    def boom(msg, task):
        raise RuntimeError("webhook down")

    monkeypatch.setattr(si_notify, "_send_group", boom)
    task = InspectTask.objects.create(
        instance=env["inst_a"], status="success", created_by=env["su"],
        inspector_token="archery-n6", source="schedule",
    )
    result = si_notify.notify_inspect_done(task)
    assert result["group"] is False
