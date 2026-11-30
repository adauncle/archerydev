# -*- coding: utf-8 -*-
"""gh-ost 两个相邻尾巴的回归测试 (2026-11-30)

## 关联: docs/changelogs/2026-11-30_ddl-ghost-precheck-failed-deadlock.md

## 尾巴 1: precheck_failed 的 ghost task 永久挡住工单页「立即执行」按钮 (死锁)
`sql/views.py` 把 `precheck_failed` 算进 active -> `is_can_execute` 永远 False
-> 「立即执行」按钮消失; 同时前端 cancel 按钮漏了 precheck_failed、retry 白名单
也不含它 -> 审核通过的工单彻底死锁 (谁都执行不了, 取消也点不到)。

## 尾巴 2: 全部走 INSTANT 时, native_alter_results 是永远 pending 的假状态
`native_alter_results` 只被 gh-ost 的 `start` 端点消费 (_trigger_native_alters);
没有 ghost task 就没有 start -> 记录永远 pending, 页面却渲染「N 条待执行」表格
+「已加入小表原生 ALTER 队列 · 提交后会自动跑」绿条 —— 承诺了不会发生的事。

## 核心覆盖
A. detail 视图: precheck_failed 不算 active -> 「立即执行」按钮回来
B. detail 视图: 告警块出现 + 列出失败预检项 + table_type 额外标红
C. detail 视图: queued / running 仍然挡住按钮 (防双 ALTER, 不能被修坏)
D. detail 视图: 无 ghost task 时不渲染 native 假状态 (表格块 + 绿条)
E. can_enable_ghost: enable_gh_ost=True 时不显示「启用 gh-ost」按钮 (防循环点)
F. retry 端点: precheck_failed 放行 -> 重跑预检; 仍不过是转回 precheck_failed
G. retry 端点: queued / running 仍 409 (不回归)
H. progress.html: precheck_failed 出「重新预检并重试」+「取消迁移」两个按钮

跑法: pytest tests/test_ddl_ghost_precheck_failed_deadlock.py
"""
import json

import pytest
from django.conf import settings as django_settings

pytestmark = pytest.mark.skipif(
    "sql.extensions.ddl_gh_ost.apps.DdlGhOstConfig" not in django_settings.INSTALLED_APPS,
    reason="CUSTOM_GH_OST_ENABLED 未开启, ddl_gh_ost app 未安装, 本组用例不适用",
)


SQL_ALTER = "ALTER TABLE t_precheck_deadlock ADD sg_a int NULL DEFAULT NULL"

USERNAME = "precheck_deadlock_admin"


# ===========================================================================
# 预检报告构造
# ===========================================================================
def _precheck_report(failed=("table_type",)):
    """构造一份 6 项预检报告。failed 里的项 passed=False。"""
    checks = [
        {"name": "binlog_row", "passed": "binlog_row" not in failed,
         "message": "binlog_format=ROW", "evidence": {}},
        {"name": "disk_space", "passed": "disk_space" not in failed,
         "message": "剩余空间 120GB", "evidence": {}},
        {"name": "privilege", "passed": "privilege" not in failed,
         "message": "权限充足", "evidence": {}},
        {"name": "target_readonly", "passed": "target_readonly" not in failed,
         "message": "落点是 master", "evidence": {}},
        {"name": "table_exists", "passed": "table_exists" not in failed,
         "message": "表存在", "evidence": {}},
        {"name": "table_type", "passed": "table_type" not in failed,
         "message": "ENGINE=InnoDB ROW_FORMAT=DYNAMIC", "evidence": {}},
    ]
    failed_count = len(failed)
    return {
        "passed": failed_count == 0,
        "checks": checks,
        "summary": ("6/6 通过" if failed_count == 0
                    else "%d/6 通过 (%s 失败)" % (6 - failed_count, ",".join(failed))),
        "table_size_bytes": 1024 * 1024,
    }


# ===========================================================================
# fixtures
# ===========================================================================
@pytest.fixture
def scene(db, settings, monkeypatch):
    """造一个 gh-ost 场景: superuser + 实例 + 资源组 + 工单。

    隔离纪律 (本组用例**不能**碰任何真实数据库):
    - 实例指向不可达端口 (127.0.0.1:1) -> 任何漏网的连接立刻 refused, 不拖时间
    - big_table_alert mock 成"不是大表"
    - lazy auto-enable 的 `_enable_ghost_for_workflow` mock 成 no-op
      (它在 detail 视图渲染时触发, 会真去连库跑预检)
      原函数保留在 scene["enable_ghost_real"], 供直接调用它的两个用例使用
    """
    from sql.models import Instance, ResourceGroup, SqlWorkflow, SqlWorkflowContent, Users
    from sql.extensions.ddl_gh_ost.services import table_risk
    from sql.extensions.ddl_gh_ost import views as ghost_views

    settings.CUSTOM_GH_OST_ENABLED = True

    # 大表检测会连库 -> 一律 mock 成"不是大表", 避免测试环境连不上真库
    monkeypatch.setattr(table_risk, "build_big_table_alert", lambda **kw: None)

    # lazy auto-enable 会真连库跑预检 -> 隔离 (原函数留一份给直测用例)
    enable_ghost_real = ghost_views._enable_ghost_for_workflow
    monkeypatch.setattr(
        ghost_views, "_enable_ghost_for_workflow",
        lambda workflow, created_by: {"ok": True, "passed": True, "tasks": [],
                                      "summary": "unit-test: lazy auto-enable 已隔离"},
    )

    inst, _ = Instance.objects.get_or_create(
        instance_name="precheck deadlock instance",
        defaults=dict(type="master", db_type="mysql", host="127.0.0.1",
                      port=1, user="root", password=""),
    )
    grp, _ = ResourceGroup.objects.get_or_create(
        group_name="precheck deadlock group", defaults=dict(group_parent_id=0),
    )
    su = Users.objects.create_superuser(
        username=USERNAME, password="precheck_deadlock_pwd", email="pd@test.local",
    )
    wf = SqlWorkflow.objects.create(
        workflow_name="precheck deadlock wf", group_id=grp.group_id,
        group_name=grp.group_name, instance=inst, db_name="hly_platform",
        syntax_type=1, engineer=su.username, engineer_display=su.username,
        audit_auth_groups="1", status="workflow_review_pass",
        is_backup=True, enable_gh_ost=True, gh_ost_mode="smart",
    )
    SqlWorkflowContent.objects.create(
        workflow=wf, sql_content=SQL_ALTER, review_content="[]", execute_result="",
    )
    return {"inst": inst, "grp": grp, "su": su, "wf": wf,
            "enable_ghost_real": enable_ghost_real}


def _make_task(wf, status="precheck_failed", failed=("table_type",), index=0):
    from sql.extensions.ddl_gh_ost.models import DdlGhostTask

    return DdlGhostTask.objects.create(
        workflow=wf, task_type="ghost", statement_index=index,
        db_name=wf.db_name, table_name="t_precheck_deadlock",
        alter_statement=SQL_ALTER,
        precheck_passed=(not failed), precheck_report=_precheck_report(failed),
        status=status, error_message="预检未通过" if status == "precheck_failed" else "",
    )


def _get_detail(client, wf):
    resp = client.get("/detail/%s/" % wf.id)
    assert resp.status_code == 200, resp.status_code
    return resp


def _html(resp):
    return resp.content.decode("utf-8", "replace")


# ===========================================================================
# A. precheck_failed 不算 active -> 「立即执行」按钮回来
# ===========================================================================
def test_precheck_failed_workflow_has_execute_button(scene, client):
    """★ 核心: 预检失败的工单必须重新出现「立即执行」按钮 (否则死锁)。"""
    from django.test import Client

    client.force_login(scene["su"])
    _make_task(scene["wf"], status="precheck_failed")
    resp = _get_detail(client, scene["wf"])

    assert len(resp.context["active_ghost_tasks"]) == 0, \
        "precheck_failed 不是「在跑」, 不能算 active"
    assert resp.context["is_can_execute"] is True, \
        "预检失败的工单必须有执行入口, 否则审核通过也没人能执行"
    assert 'value="立即执行"' in _html(resp), "页面必须出现「立即执行」按钮"


def test_precheck_failed_marked_in_context(scene, client):
    """预检失败要有独立标记 (供页面渲染告警块)。"""
    from django.test import Client

    client.force_login(scene["su"])
    _make_task(scene["wf"], status="precheck_failed")
    resp = _get_detail(client, scene["wf"])

    assert resp.context["has_precheck_failed_ghost_task"] is True
    assert len(resp.context["precheck_failed_ghost_tasks"]) == 1
    assert len(resp.context["active_ghost_tasks"]) == 0


# ===========================================================================
# B. 告警块: 出现 + 列出失败项 + table_type 额外标红
# ===========================================================================
def test_precheck_failed_alert_block_rendered(scene, client):
    """告警块必须出现, 并列出失败的预检项。"""
    from django.test import Client

    client.force_login(scene["su"])
    _make_task(scene["wf"], status="precheck_failed", failed=("table_type",))
    resp = _get_detail(client, scene["wf"])
    html = _html(resp)

    assert 'id="gh-ost-precheck-failed-block"' in html, "必须渲染预检失败告警块"
    assert "table_type" in html, "告警块要列出失败的预检项名"
    assert "ENGINE=InnoDB ROW_FORMAT=DYNAMIC" in html, "告警块要列出失败原因"


def test_precheck_failed_alert_block_marks_table_type_red(scene, client):
    """table_type 失败 -> 额外标红提示 (普通 ALTER 同样锁表重建)。"""
    from django.test import Client

    client.force_login(scene["su"])
    _make_task(scene["wf"], status="precheck_failed", failed=("table_type",))
    resp = _get_detail(client, scene["wf"])
    html = _html(resp)

    assert "走普通 ALTER 同样会锁表重建" in html, \
        "table_type 失败必须提示锁表风险 (安全兜底)"


def test_precheck_failed_alert_block_no_table_type_no_lock_warning(scene, client):
    """非 table_type 失败 (比如磁盘不足) 不该误报锁表风险。"""
    from django.test import Client

    client.force_login(scene["su"])
    _make_task(scene["wf"], status="precheck_failed", failed=("disk_space",))
    resp = _get_detail(client, scene["wf"])
    html = _html(resp)

    assert 'id="gh-ost-precheck-failed-block"' in html
    assert "disk_space" in html
    assert "走普通 ALTER 同样会锁表重建" not in html, \
        "只有 table_type 失败才有锁表风险, 别误报"


def test_no_alert_block_when_task_not_precheck_failed(scene, client):
    """没有预检失败 task 时不渲染告警块。"""
    from django.test import Client

    client.force_login(scene["su"])
    _make_task(scene["wf"], status="running")
    resp = _get_detail(client, scene["wf"])

    assert resp.context["has_precheck_failed_ghost_task"] is False
    assert 'id="gh-ost-precheck-failed-block"' not in _html(resp)


# ===========================================================================
# C. queued / running 仍然挡住「立即执行」(防双 ALTER, 不能被修坏)
# ===========================================================================
@pytest.mark.parametrize("status", ["queued", "running", "cut_over"])
def test_active_status_still_blocks_execute_button(scene, client, status):
    """★ 防呆护栏: 真的在跑的 task 必须继续挡住「立即执行」(避免双 ALTER)。"""
    from django.test import Client

    client.force_login(scene["su"])
    _make_task(scene["wf"], status=status)
    resp = _get_detail(client, scene["wf"])

    assert len(resp.context["active_ghost_tasks"]) == 1, \
        "%s 必须算 active" % status
    assert resp.context["is_can_execute"] is False, \
        "%s 时不能出现「立即执行」" % status
    assert 'value="立即执行"' not in _html(resp)


def test_mixed_precheck_failed_and_queued_still_blocks(scene, client):
    """混合场景: 一条 precheck_failed + 一条 queued -> 仍按 active 处理。"""
    from django.test import Client

    client.force_login(scene["su"])
    _make_task(scene["wf"], status="precheck_failed", index=0)
    _make_task(scene["wf"], status="queued", index=1)
    resp = _get_detail(client, scene["wf"])

    assert len(resp.context["active_ghost_tasks"]) == 1
    assert resp.context["is_can_execute"] is False
    assert resp.context["has_precheck_failed_ghost_task"] is True


# ===========================================================================
# D. native 假状态: 无 ghost task 时不渲染表格块 + 绿条
# ===========================================================================
NATIVE_ITEM = {
    "statement_index": 0, "db": "hly_platform", "table": "t_precheck_deadlock",
    "alter": SQL_ALTER, "status": "pending",
}


def test_no_native_alter_table_without_ghost_task(scene, client):
    """★ 没有 ghost task -> 不渲染「小表原生 ALTER 执行结果」表格 (假状态)。"""
    from django.test import Client

    scene["wf"].native_alter_results = [dict(NATIVE_ITEM)]
    scene["wf"].save(update_fields=["native_alter_results"])

    client.force_login(scene["su"])
    resp = _get_detail(client, scene["wf"])
    html = _html(resp)

    assert resp.context["has_ghost_task"] is False
    assert resp.context["has_native_alter"] is False, \
        "没有 ghost task 就没有 start, native 队列不算存在"
    assert "小表原生 ALTER 执行结果" not in html, "不能渲染永远 pending 的假状态表格"


def test_no_native_alter_green_bar_without_ghost_task(scene, client):
    """★ 没有 ghost task -> 不渲染「已加入小表原生 ALTER 队列」绿条。"""
    from django.test import Client

    scene["wf"].native_alter_results = [dict(NATIVE_ITEM)]
    scene["wf"].save(update_fields=["native_alter_results"])

    client.force_login(scene["su"])
    resp = _get_detail(client, scene["wf"])
    html = _html(resp)

    assert 'id="gh-ost-native-alter-block"' not in html, \
        "绿条承诺「提交后会自动跑」, 没有 start 就永远不会跑"


def test_native_alter_table_shown_with_ghost_task(scene, client):
    """有 ghost task -> native 表格正常显示 (不能误伤)。"""
    from django.test import Client

    scene["wf"].native_alter_results = [dict(NATIVE_ITEM)]
    scene["wf"].save(update_fields=["native_alter_results"])

    client.force_login(scene["su"])
    _make_task(scene["wf"], status="queued")
    resp = _get_detail(client, scene["wf"])
    html = _html(resp)

    assert resp.context["has_ghost_task"] is True
    assert resp.context["has_native_alter"] is True
    assert "小表原生 ALTER 执行结果" in html


# ===========================================================================
# E. can_enable_ghost 防循环点
# ===========================================================================
def test_enable_ghost_button_hidden_when_submitter_checked_gh_ost(scene, client):
    """★ 提交人勾了 gh-ost -> 不再显示「启用 gh-ost」按钮 (点了也是白点)。"""
    from django.test import Client

    scene["wf"].enable_gh_ost = True
    scene["wf"].save(update_fields=["enable_gh_ost"])

    client.force_login(scene["su"])
    resp = _get_detail(client, scene["wf"])
    html = _html(resp)

    assert resp.context["can_enable_ghost"] is False
    assert 'id="btn-enable-ghost"' not in html


def test_enable_ghost_button_shown_when_not_checked(scene, client):
    """提交人没勾 gh-ost -> DBA 兜底按钮仍然显示 (不能误伤)。"""
    from django.test import Client

    scene["wf"].enable_gh_ost = False
    scene["wf"].save(update_fields=["enable_gh_ost"])

    client.force_login(scene["su"])
    resp = _get_detail(client, scene["wf"])
    html = _html(resp)

    assert resp.context["can_enable_ghost"] is True
    assert 'id="btn-enable-ghost"' in html


def test_enable_ghost_button_hidden_when_ghost_task_exists(scene, client):
    """已经有 task -> 不显示启用按钮 (老逻辑, 不回归)。"""
    from django.test import Client

    client.force_login(scene["su"])
    _make_task(scene["wf"], status="queued")
    resp = _get_detail(client, scene["wf"])

    assert resp.context["can_enable_ghost"] is False


# ===========================================================================
# F/G. retry 端点
# ===========================================================================
def _retry(scene, monkeypatch, precheck_passed=True):
    from django.test import RequestFactory
    from sql.extensions.ddl_gh_ost import views as ghost_views

    monkeypatch.setattr(ghost_views, "_require_change_perm", lambda request, action: None)
    monkeypatch.setattr(ghost_views, "start_ghost_process", lambda task, instance=None: 424242)
    monkeypatch.setattr(ghost_views, "start_poller", lambda task_id: True)
    monkeypatch.setattr(
        ghost_views, "run_all_prechecks",
        lambda **kw: _precheck_report(() if precheck_passed else ("table_type",)),
    )

    rf = RequestFactory()
    req = rf.post("/gh_ost/retry/%s/" % scene["wf"].id)
    req.user = scene["su"]
    return ghost_views.retry(req, scene["wf"].id)


def test_retry_allows_precheck_failed(scene, monkeypatch):
    """★ 预检失败的 task 现在可以重试 (白名单放开)。"""
    task = _make_task(scene["wf"], status="precheck_failed")

    resp = _retry(scene, monkeypatch, precheck_passed=True)

    assert resp.status_code == 200, resp.content
    task.refresh_from_db()
    assert task.status == "running", "重试成功应进入 running"


def test_retry_precheck_failed_rechecks_precheck(scene, monkeypatch):
    """★ 重试必须**重跑**预检 (不能复用旧的失败结果直接开跑)。"""
    task = _make_task(scene["wf"], status="precheck_failed")

    resp = _retry(scene, monkeypatch, precheck_passed=True)

    assert resp.status_code == 200, resp.content
    task.refresh_from_db()
    assert task.precheck_passed is True
    assert task.precheck_report["passed"] is True


def test_retry_precheck_failed_still_failing_stays_precheck_failed(scene, monkeypatch):
    """重跑预检仍不过 -> 保持 precheck_failed + 明确原因 (不能偷偷开跑)。"""
    task = _make_task(scene["wf"], status="precheck_failed")

    resp = _retry(scene, monkeypatch, precheck_passed=False)

    assert resp.status_code == 409, resp.content
    task.refresh_from_db()
    assert task.status == "precheck_failed", "预检仍不过就不能启动 gh-ost"
    assert "重跑预检未通过" in (task.error_message or ""), "要给出明确原因"


@pytest.mark.parametrize("status", ["queued", "running", "cut_over", "success"])
def test_retry_still_rejects_non_retryable_status(scene, monkeypatch, status):
    """★ 不回归: queued / running / success 仍然 409。"""
    _make_task(scene["wf"], status=status)

    resp = _retry(scene, monkeypatch, precheck_passed=True)

    assert resp.status_code == 409, resp.content
    # 注意: JsonResponse 的中文会被 json 转义成 \uXXXX, 必须先 json.loads 取原文
    #      (Django 的 JsonResponse 没有 .json() 方法, 那是 requests/DRF 的)
    payload = json.loads(resp.content.decode("utf-8"))
    assert "只能重试" in payload.get("error", "")


@pytest.mark.parametrize("status", ["failed", "cancelled"])
def test_retry_still_allows_failed_and_cancelled(scene, monkeypatch, status):
    """不回归: failed / cancelled 仍然可重试。"""
    task = _make_task(scene["wf"], status=status)
    task.precheck_passed = True
    task.save(update_fields=["precheck_passed"])

    resp = _retry(scene, monkeypatch, precheck_passed=True)

    assert resp.status_code == 200, resp.content


# ===========================================================================
# H. progress.html 按钮
# ===========================================================================
def _render_progress(scene, client, task_status):
    from django.test import Client

    _make_task(scene["wf"], status=task_status)
    client.force_login(scene["su"])
    resp = client.get("/gh_ost/progress/%s/" % scene["wf"].id)
    assert resp.status_code == 200, resp.status_code
    return _html(resp)


def test_progress_page_shows_retry_and_cancel_for_precheck_failed(scene, client):
    """★ 预检失败 -> 进度面板给出「重新预检并重试」+「取消迁移」两个出口。"""
    html = _render_progress(scene, client, "precheck_failed")

    assert 'id="retryBtn"' in html, "必须有「重新预检并重试」按钮"
    assert "重新预检并重试" in html
    assert 'id="cancelBtn"' in html, "必须有「取消迁移」按钮 (后端本来支持)"
    assert "/gh_ost/retry/" in html, "重试按钮要打到 retry 端点"


def test_progress_page_queued_shows_start_not_retry(scene, client):
    """不回归: queued 状态仍是「启动 gh-ost」, 不出重试按钮。"""
    html = _render_progress(scene, client, "queued")

    assert 'id="startBtn"' in html
    assert 'id="cancelBtn"' in html
    assert 'id="retryBtn"' not in html


# ===========================================================================
# 后端层: _enable_ghost_for_workflow 没建 task 时不写 native 队列
# ===========================================================================
def test_enable_ghost_does_not_write_native_when_no_task_created(scene, monkeypatch):
    """★ 全部走原生 (不建 ghost task) 时不写 native_alter_results。

    native_alter_results 只被 start 端点消费; 没有 task 就没有 start ->
    写进去就是永远 pending 的死数据。
    """
    scene["wf"].gh_ost_mode = "all_native"
    scene["wf"].save(update_fields=["gh_ost_mode"])

    result = scene["enable_ghost_real"](scene["wf"], created_by="unit-test")

    assert result.get("ok") is True, result
    scene["wf"].refresh_from_db()
    assert scene["wf"].native_alter_results in (None, [], ""), \
        "没有 ghost task 时不能写 native 队列 (永远 pending 的假状态)"


def test_enable_ghost_writes_native_when_task_created(scene, monkeypatch):
    """混合场景: 一条原生 + 一条 gh-ost -> native 队列照常写入 (不能误伤)。

    这时确实建了 ghost task -> 有 start 端点 -> native 记录会被真正消费,
    所以必须写。
    """
    from sql.extensions.ddl_gh_ost import views as ghost_views
    from sql.extensions.ddl_gh_ost.services import table_risk
    from sql.models import SqlWorkflowContent

    # 工单改成两条 ALTER: 第一条走原生, 第二条强制走 gh-ost
    SqlWorkflowContent.objects.filter(workflow=scene["wf"]).update(
        sql_content=(
            "ALTER TABLE t_native_part ADD sg_a int NULL DEFAULT NULL;\n"
            "ALTER TABLE t_ghost_part ADD sg_b int NULL DEFAULT NULL"
        )
    )

    def _fake_precheck(**kw):
        return _precheck_report(())

    monkeypatch.setattr(ghost_views, "run_all_prechecks", _fake_precheck)

    def _fake_risk(instance, db_name, table_name, alter_sql):
        use_ghost = "t_ghost_part" in (alter_sql or "")
        return {
            "use_ghost": use_ghost, "risk_level": "inplace",
            "reason": "单测强制分流", "degraded": False, "table": table_name,
            "threshold_mb": 50, "threshold_source": "unit-test",
            "size_mb": 100.0, "rows": 200000, "version": "8.0.22",
        }

    monkeypatch.setattr(table_risk, "evaluate_ddl_risk", _fake_risk)

    scene["wf"].gh_ost_mode = "smart"
    scene["wf"].save(update_fields=["gh_ost_mode"])

    result = scene["enable_ghost_real"](scene["wf"], created_by="unit-test")

    assert result.get("ok") is True, result
    scene["wf"].refresh_from_db()
    assert len(scene["wf"].native_alter_results) == 1, \
        "建了 ghost task 时 native 队列必须写入 (否则 start 时没有原生记录可跑)"
    assert scene["wf"].native_alter_results[0]["table"] == "t_native_part"
    assert scene["wf"].native_alter_results[0]["status"] == "pending"
