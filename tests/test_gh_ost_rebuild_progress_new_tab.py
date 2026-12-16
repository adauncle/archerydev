# -*- coding: utf-8 -*-
"""碎片回收：进度页新标签页打开 + 任务列表补回收任务进度入口

关联: docs/changelogs/2026-12-15_gh-ost-rebuild-progress-new-tab.md

背景:
    碎片回收选表页 (/gh_ost/rebuild/select/) 点「开始回收」后, 原来用
    `window.location.href` **整页跳转**到碎片回收进度页 -> 选表页的 instance /
    筛选 / 勾选状态全丢; 一次勾 N 张表只看得见第一个 task 的进度;
    进度页唯一出口是 Django admin 详情页 (要另登 admin, 生产上还直接 403 CSRF)。

覆盖:
    A. 选表页: 不再整页跳转 / 用新标签页打开 / 当前页留结果面板
    B. 进度页: 主出口是平台任务列表, admin 链接降级 + 新标签页
    C. 任务列表: 回收 task (workflow=NULL) 也有「查看进度」入口
    D. 三个模板都能正常渲染 (防模板语法错)
"""
import os
import re

import pytest
from django.template.loader import render_to_string

pytestmark = pytest.mark.django_db

TPL_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "sql", "extensions", "ddl_gh_ost", "templates", "ddl_gh_ost",
)


def _src(name):
    """读模板源码 (模板里有 Django 标签, 用源码断言盯住关键片段)。"""
    with open(os.path.join(TPL_DIR, name), encoding="utf-8") as f:
        return f.read()


# ===========================================================================
# A. 选表页
# ===========================================================================
def test_select_page_no_full_page_jump():
    """★ 选表页不再用 window.location.href 整页跳到进度页。"""
    src = _src("rebuild_select.html")
    assert "window.location.href = '/gh_ost/rebuild/progress/" not in src, (
        "进度页不能再整页跳转 —— 用户要求「跳出新的页面」"
    )


def test_select_page_opens_new_tab():
    """★ 进度页用**新标签页**打开, 且 window.open 在用户手势的同步上下文里先开**同源占位页**。

    要点 1: 提交是异步 fetch, 等 fetch 回来再 window.open 会被弹窗拦截器吞掉
            -> 必须先同步开占位页, 拿到 task_id 再处理。
    要点 2: 占位页**不能用 about:blank** —— 部分宿主 (Electron 内置浏览器) 里
            about:blank 不继承 opener 源, 之后给 w.location 赋值抛跨域 SecurityError。
    要点 3: **不能依赖 window.open 的返回值** —— 134 dev 浏览器实测该宿主
            window.open 返回 null (标签页被宿主开出来了, 但页面拿不到句柄),
            事后改 location 改不动 => 占位页要能自己找到 task 并跳过去。
    """
    src = _src("rebuild_select.html")
    # CUSTOM-MODIFIED: 2026-12-16 占位页 URL 多了 ?count= (勾选了几张表) @ mavis
    # 关联: docs/changelogs/2026-12-16_gh-ost-rebuild-batch-progress.md
    # 原来断言的是不含 count 的 URL 字面量 -> 改成在 openProgressPlaceholder 函数体里
    # 断言「同源占位页 URL + 新标签页」这个语义
    fn = src.split("function openProgressPlaceholder")[1].split("\n  }")[0]
    assert "/gh_ost/rebuild/progress/pending/?count=" in fn, "缺同源占位页的 window.open"
    assert "'_blank'" in fn, "占位页必须用新标签页打开"
    assert "window.open('about:blank'" not in src, "占位页不能用 about:blank (跨源赋值会抛错)"
    assert "progressWin.location = url" in src, "缺 Chrome 快路径: 把占位页改指到进度页"
    # openProgressPlaceholder 必须在点击处理器里**同步**调用 (不能塞进 fetch 回调)
    handler = src.split("btn-start-rebuild').addEventListener")[1]
    open_idx = handler.find("openProgressPlaceholder(")
    fetch_idx = handler.find("fetch(")
    assert open_idx > 0 and fetch_idx > 0
    assert open_idx < fetch_idx, "openProgressPlaceholder 必须在 fetch 之前同步调用"


def test_select_page_has_result_panel():
    """★ 当前页留「本次提交结果」面板 —— 多表时每个 task 都有独立进度入口。"""
    src = _src("rebuild_select.html")
    assert 'id="submit-result"' in src
    assert "function renderSubmitResult" in src
    # 每个成功 task 一条「新标签页」的进度链接
    assert "/gh_ost/rebuild/progress/" in src
    assert "r.task_id + '/" in src
    assert 'target="_blank"' in src
    # 面板里给出平台任务列表入口 (不用登 Django admin)
    assert "/gh_ost/admin_list/?task_type=rebuild" in src


def test_select_page_popup_blocked_fallback():
    """★ 不依赖 window.open 的返回值: 结果面板始终给可点的进度链接 + 提示。

    宿主把 window.open 的返回值吞掉时 (实测 Electron 内置浏览器返回 null),
    页面仍要有路可走 —— 每个 task 一条「查看进度 ↗」新标签页链接。
    """
    src = _src("rebuild_select.html")
    assert "closeProgressPlaceholder" in src
    assert "renderSubmitResult(results);" in src, "结果面板不能依赖 window.open 的返回值"
    # 面板里始终给出手动打开的入口
    assert "r.task_id + '/" in src
    assert "查看进度" in src


def test_select_page_keeps_selection_state():
    """★ 成功的表自动取消勾选 (防重复触发), 失败的保留勾选 (方便重试)。"""
    src = _src("rebuild_select.html")
    assert "if (r.ok) state.selected.delete(r.key);" in src


# ===========================================================================
# B. 进度页
# ===========================================================================
def test_progress_page_exit_is_platform_task_list():
    """★ 进度页主出口改成平台自己的任务列表 (用 Archery 登录就能看)。"""
    src = _src("progress_rebuild.html")
    assert "/gh_ost/admin_list/?task_type=rebuild" in src
    # 主按钮带 target=_blank (新标签页, 不把进度页顶掉)
    m = re.search(r'<a[^>]*href="/gh_ost/admin_list/\?task_type=rebuild"[^>]*>', src)
    assert m, "缺平台任务列表按钮"
    assert 'target="_blank"' in m.group(0)


def test_progress_page_admin_link_is_secondary_and_new_tab():
    """★ admin 详情链接保留但降级, 且新标签页打开 (原来会顶掉进度页 + 跳 admin 登录)。"""
    src = _src("progress_rebuild.html")
    m = re.search(r'<a[^>]*href="/admin/ddl_gh_ost/ddlghosttask/[^"]*"[^>]*>', src)
    assert m, "admin 详情链接被误删了"
    assert 'target="_blank"' in m.group(0)


# ===========================================================================
# C. 任务列表
# ===========================================================================
def test_task_list_rebuild_row_has_progress_button():
    """★ 回收 task (workflow=NULL) 在任务列表里也有「查看进度」入口。

    根因: 原来整块包在 {% if t.workflow %} 里, 而回收 task 的 workflow 是 NULL
    -> 模板里写好的 rebuild 分支永远走不到。
    """
    src = _src("task_list.html")
    assert re.search(r'{%\s*if t\.task_type == "rebuild"\s*%}', src), (
        "缺 rebuild 分支 (要放在 workflow 判断之外)"
    )
    assert 'href="/gh_ost/rebuild/progress/{{ t.id }}/"' in src
    # ghost 分支仍走工单进度页
    assert 'href="/gh_ost/progress/{{ t.workflow.id }}/"' in src


# ===========================================================================
# D. 模板能正常渲染 (防模板语法错)
# ===========================================================================
def test_progress_page_renders():
    """★ 进度页能正常渲染 (传真实模型实例, 模板里要调 task.get_status_display)。"""
    from sql.extensions.ddl_gh_ost.models import DdlGhostTask

    task = DdlGhostTask(
        task_type="rebuild", status="running",
        db_name="e2e_db", table_name="e2e_tbl", target_table="e2e_db.e2e_tbl",
    )
    out = render_to_string("ddl_gh_ost/progress_rebuild.html", {"task": task})
    assert "碎片回收进度" in out
    assert "/gh_ost/admin_list/?task_type=rebuild" in out


def test_select_page_renders():
    out = render_to_string(
        "ddl_gh_ost/rebuild_select.html",
        {"instances": [], "current_instance_id": None},
    )
    assert "开始回收" in out
    assert 'id="submit-result"' in out


def test_task_list_page_renders():
    out = render_to_string(
        "ddl_gh_ost/task_list.html",
        {"tasks": [], "can_operate": False},
    )
    assert "gh-ost" in out or "碎片" in out or "任务" in out


# ===========================================================================
# E. 进度页占位页 + 轮询端点 (新标签页不依赖 window.open 返回值)
# ===========================================================================
@pytest.fixture
def admin_client():
    from django.test import Client
    from sql.models import Users

    su = Users.objects.create_superuser(
        username="rebuild_newtab_admin", password="rebuild_newtab_pwd",
        email="rebuild_newtab@test.local",
    )
    c = Client()
    c.force_login(su)
    return c


def test_pending_page_view_renders(admin_client):
    """★ 占位页能打开 (新标签页先落这里), 带轮询脚本。"""
    resp = admin_client.get("/gh_ost/rebuild/progress/pending/")
    assert resp.status_code == 200
    html = resp.content.decode("utf-8")
    assert "正在提交" in html
    assert "/gh_ost/rebuild/pending_status/" in html
    assert "location.replace('/gh_ost/rebuild/progress/'" in html


def test_pending_status_pending_when_no_task(admin_client):
    """★ 还没建出 task -> pending=true (占位页继续等)。"""
    resp = admin_client.get("/gh_ost/rebuild/pending_status/?since=2020-01-01T00:00:00+00:00")
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data.get("pending") is True
    assert "task_id" not in data


def test_pending_status_finds_new_task(admin_client):
    """★ 建的 task 能被占位页找到 -> 返回 task_id 供前端跳转。"""
    from django.utils import timezone
    from sql.extensions.ddl_gh_ost.models import DdlGhostTask
    from sql.models import Users

    user = Users.objects.get(username="rebuild_newtab_admin")
    task = DdlGhostTask.objects.create(
        workflow=None, task_type="rebuild", status="queued",
        db_name="e2e_db", table_name="e2e_tbl", target_table="e2e_db.e2e_tbl",
        created_by=user.username,
    )
    since = (timezone.now() - timezone.timedelta(seconds=5)).isoformat()
    resp = admin_client.get("/gh_ost/rebuild/pending_status/?since=%s" % since)
    data = resp.json()
    assert data["ok"] is True
    assert data["pending"] is False
    assert data["task_id"] == task.id
    assert data["target_table"] == "e2e_db.e2e_tbl"


def test_pending_status_ignores_old_task(admin_client):
    """★ 太老的 task 不算数 (不能把上一次的回收当成这次)。"""
    from django.utils import timezone
    from sql.extensions.ddl_gh_ost.models import DdlGhostTask
    from sql.models import Users

    user = Users.objects.get(username="rebuild_newtab_admin")
    DdlGhostTask.objects.create(
        workflow=None, task_type="rebuild", status="success",
        db_name="e2e_db", table_name="old_tbl", target_table="e2e_db.old_tbl",
        created_by=user.username,
    )
    since = (timezone.now() + timezone.timedelta(seconds=5)).isoformat()
    resp = admin_client.get("/gh_ost/rebuild/pending_status/?since=%s" % since)
    data = resp.json()
    assert data["ok"] is True
    assert data.get("pending") is True, "早于 since 的 task 不该被认领"


def test_pending_status_requires_login():
    """★ 没登录 -> 跳登录 (不给匿名用户泄露 task)。"""
    from django.test import Client

    resp = Client().get("/gh_ost/rebuild/pending_status/?since=2020-01-01T00:00:00+00:00")
    assert resp.status_code in (302, 403)


def test_pending_status_accepts_aware_since(admin_client):
    """★ since 带时区偏移 (aware) 也不能炸。

    项目 settings.USE_TZ=False, MySQL 后端不接受 aware datetime
    (ValueError: MySQL backend does not support timezone-aware datetimes
    when USE_TZ is False) —— 视图必须自己按 USE_TZ 归一化。
    """
    resp = admin_client.get(
        "/gh_ost/rebuild/pending_status/?since=2020-01-01T00:00:00%2B08:00"
    )
    assert resp.status_code == 200
    assert resp.json()["ok"] is True


# ===========================================================================
# F. 进度页目标表名渲染 (修 db.table.table 重复)
# ===========================================================================
def test_progress_page_target_table_not_duplicated():
    """★ 目标表只显示一遍 (原来拼成 db.table.table)。

    根因: 模板写的是
        {{ task.target_table|default:task.db_name|stringformat:"s"|add:"."|add:task.table_name }}
    而 rebuild 场景 target_table 本来就是 "db.table", default 过滤器不生效,
    于是变成 "db.table" + "." + "table" -> db.table.table。
    """
    from sql.extensions.ddl_gh_ost.models import DdlGhostTask

    task = DdlGhostTask(
        task_type="rebuild", status="running",
        db_name="e2e_db", table_name="e2e_tbl", target_table="e2e_db.e2e_tbl",
    )
    out = render_to_string("ddl_gh_ost/progress_rebuild.html", {"task": task})
    assert "e2e_db.e2e_tbl.e2e_tbl" not in out, "目标表名重复了"
    assert "e2e_db.e2e_tbl" in out


def test_progress_page_target_table_fallback_without_target_table():
    """★ 老数据没有 target_table 时, 用 db_name.table_name 兜底 (不能显示空)。"""
    from sql.extensions.ddl_gh_ost.models import DdlGhostTask

    task = DdlGhostTask(
        task_type="rebuild", status="running",
        db_name="e2e_db", table_name="e2e_tbl", target_table="",
    )
    out = render_to_string("ddl_gh_ost/progress_rebuild.html", {"task": task})
    assert "e2e_db.e2e_tbl" in out
    assert "e2e_db.e2e_tbl.e2e_tbl" not in out
