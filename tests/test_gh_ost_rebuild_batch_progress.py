# -*- coding: utf-8 -*-
"""碎片回收：批量提交后新标签页只跟踪一个 task（批次进度页）

关联: docs/changelogs/2026-12-16_gh-ost-rebuild-batch-progress.md

背景:
    生产现场 2026-12-16: 一次勾 10 张表 -> 弹窗写「提交完成: 成功 10 张，失败 0 张」,
    新标签页跳到 /gh_ost/rebuild/progress/104/ 显示「100% / 成功 / 迁移完成」,
    但这批里 #112 (954 万行) 还在 copying 85%。

    根因:
      1. 占位页轮询的 pending_status 只返回**一个** task (order_by("-id").first()),
         命中即跳走 -> 只跟踪到批次里最早创建的那个 (往往是秒完的小表);
         选表页的 Chrome 快路径同样指向 firstOk (第一个成功的)。
      2. 弹窗文案把「提交成功」写成「成功 N 张」-> 被读成「N 张表都回收完成了」。
      3. 选表页的结果面板只有 task_id, 没有实时状态。

覆盖:
    A. pending_status 返回整批 task_ids
    B. 批次进度页 + 批量状态端点
    C. 选表页: 文案 / count 透传 / 批次快路径 / 面板实时状态
    D. 模板渲染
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
    with open(os.path.join(TPL_DIR, name), encoding="utf-8") as f:
        return f.read()


@pytest.fixture
def admin_client():
    from django.test import Client
    from sql.models import Users

    su = Users.objects.create_superuser(
        username="rebuild_batch_admin", password="rebuild_batch_pwd",
        email="rebuild_batch@test.local",
    )
    c = Client()
    c.force_login(su)
    return c


@pytest.fixture
def plain_client():
    """非 DBA 普通用户 (有碎片回收 perm, 但不在 DBA/审批人 组里)。"""
    from django.contrib.auth.models import Permission
    from django.test import Client
    from sql.models import Users

    u = Users.objects.create_user(
        username="rebuild_batch_plain", password="rebuild_batch_pwd2",
        email="rebuild_batch_plain@test.local",
    )
    u.user_permissions.add(
        Permission.objects.get(codename="view_ddlghosttask_rebuild"))
    u = Users.objects.get(pk=u.pk)      # 刷新 perm 缓存
    c = Client()
    c.force_login(u)
    return c


def _make_task(username, table, status="running", **kw):
    from sql.extensions.ddl_gh_ost.models import DdlGhostTask

    return DdlGhostTask.objects.create(
        workflow=None, task_type="rebuild", status=status,
        db_name="e2e_db", table_name=table,
        target_table="e2e_db.%s" % table,
        created_by=username, **kw
    )


# ===========================================================================
# A. pending_status 返回整批
# ===========================================================================
def test_pending_status_returns_whole_batch(admin_client):
    """★ 一次提交 N 张表 -> pending_status 返回**整批** task_ids。

    原来只返回 order_by("-id").first() 一个 -> 占位页只跟踪批次里最早创建的那个。
    """
    from django.utils import timezone

    user = "rebuild_batch_admin"
    t1 = _make_task(user, "tbl_a")
    t2 = _make_task(user, "tbl_b")
    t3 = _make_task(user, "tbl_c")
    since = (timezone.now() - timezone.timedelta(seconds=30)).isoformat()
    resp = admin_client.get("/gh_ost/rebuild/pending_status/?since=%s" % since)
    data = resp.json()
    assert data["ok"] is True
    assert data["pending"] is False
    assert data["task_ids"] == [t1.id, t2.id, t3.id]
    assert data["count"] == 3
    # 兼容: task_id 仍指向**最新**那个 (旧占位页逻辑用的是它)
    assert data["task_id"] == t3.id


def test_pending_status_keeps_single_task_shape(admin_client):
    """★ 只有 1 个 task 时, 老字段照旧可用 (不破坏昨天的占位页)。"""
    from django.utils import timezone

    t1 = _make_task("rebuild_batch_admin", "tbl_only")
    since = (timezone.now() - timezone.timedelta(seconds=30)).isoformat()
    data = admin_client.get(
        "/gh_ost/rebuild/pending_status/?since=%s" % since).json()
    assert data["task_id"] == t1.id
    assert data["task_ids"] == [t1.id]


# ===========================================================================
# B. 批次进度页 + 批量状态端点
# ===========================================================================
def test_batch_page_renders(admin_client):
    """★ 批次进度页能打开, 每个 task 一行 + 汇总。"""
    t1 = _make_task("rebuild_batch_admin", "tbl_a")
    t2 = _make_task("rebuild_batch_admin", "tbl_b")
    resp = admin_client.get(
        "/gh_ost/rebuild/progress/batch/?ids=%s,%s&count=2" % (t1.id, t2.id))
    assert resp.status_code == 200
    html = resp.content.decode("utf-8")
    assert "批次进度" in html
    assert 'data-task="%d"' % t1.id in html
    assert 'data-task="%d"' % t2.id in html
    # 汇总四个计数
    assert 'id="sumTotal"' in html
    assert 'id="sumRunning"' in html
    assert 'id="sumSuccess"' in html
    assert 'id="sumFailed"' in html


def test_batch_page_requires_login():
    """★ 没登录 -> 跳登录。"""
    from django.test import Client

    resp = Client().get("/gh_ost/rebuild/progress/batch/?ids=1")
    assert resp.status_code in (302, 403)


def test_batch_status_returns_all_tasks(admin_client):
    """★ 批量状态端点**一次**返回 N 个 task 的状态 (不是 N 个请求)。"""
    t1 = _make_task("rebuild_batch_admin", "tbl_a", status="success",
                    progress_pct=100, progress_rows_copied=10,
                    progress_rows_total=10)
    t2 = _make_task("rebuild_batch_admin", "tbl_b", status="running",
                    current_stage="copying", progress_pct=43,
                    progress_rows_copied=43, progress_rows_total=100)
    resp = admin_client.get(
        "/gh_ost/rebuild/batch_status/?ids=%s,%s" % (t1.id, t2.id))
    data = resp.json()
    assert data["ok"] is True
    assert len(data["tasks"]) == 2
    by_id = {t["id"]: t for t in data["tasks"]}
    assert by_id[t1.id]["status"] == "success"
    assert by_id[t1.id]["pct"] == 100
    assert by_id[t2.id]["status"] == "running"
    assert by_id[t2.id]["pct"] == 43
    assert by_id[t2.id]["current_stage"] == "copying"
    assert by_id[t2.id]["target_table"] == "e2e_db.tbl_b"


def test_batch_status_non_dba_only_sees_own(plain_client):
    """★ 非 DBA 只能拿到**自己提交**的 task (与任务管理页同一口径)。"""
    mine = _make_task("rebuild_batch_plain", "tbl_mine")
    others = _make_task("someone_else", "tbl_other")
    resp = plain_client.get(
        "/gh_ost/rebuild/batch_status/?ids=%s,%s" % (mine.id, others.id))
    data = resp.json()
    got = {t["id"]: t for t in data["tasks"]}
    assert mine.id in got
    assert got[mine.id].get("target_table") == "e2e_db.tbl_mine"
    # 别人的 task 不给看
    assert got[others.id].get("target_table") is None
    assert got[others.id]["status"] == "missing"


def test_batch_status_requires_login():
    """★ 没登录 -> 302/403。"""
    from django.test import Client

    resp = Client().get("/gh_ost/rebuild/batch_status/?ids=1")
    assert resp.status_code in (302, 403)


# ===========================================================================
# C. 选表页
# ===========================================================================
def test_select_page_popup_wording_is_not_recycle_complete():
    """★ 弹窗文案不能把「提交成功」写成「成功 N 张」(会被读成回收完成)。

    只断言**真正会执行的字符串** (var msg = '...'), 不看注释 ——
    注释里本来就要留着旧文案做对照。
    """
    src = _src("rebuild_select.html")
    m = re.search(r"var msg = '([^']*)'", src)
    assert m, "找不到弹窗文案"
    head = m.group(1)
    assert "提交完成" not in head, head
    assert "已提交" in head, head
    assert "回收过程还在后台执行" in src


def test_select_page_passes_count_to_placeholder():
    """★ 开占位页时带上勾选张数 -> 占位页据此决定跳批次页还是单 task 页。"""
    src = _src("rebuild_select.html")
    assert "openProgressPlaceholder(state.selected.size)" in src
    assert "'/gh_ost/rebuild/progress/pending/?count=' + (count || 1)" in src


def test_select_page_batch_fast_path():
    """★ 批量时快路径指向**批次页**, 不再指向第一个 task。"""
    src = _src("rebuild_select.html")
    assert "'/gh_ost/rebuild/progress/batch/?ids=' + okIds.join(',')" in src
    assert "url = '/gh_ost/rebuild/progress/' + firstOk.task_id + '/';" not in src, (
        "不能再只跳第一个 task 的进度页"
    )


def test_select_page_result_panel_has_live_status():
    """★ 结果面板每行有实时状态位 + 轮询批量状态端点。"""
    src = _src("rebuild_select.html")
    assert "'/gh_ost/rebuild/batch_status/?ids='" in src
    assert "startResultPolling" in src
    assert "data-task=" in src
    assert "查看本批进度 ↗" in src


# ===========================================================================
# D. 模板渲染
# ===========================================================================
def test_batch_template_renders():
    """★ 批次页模板能正常渲染 (防模板语法错)。"""
    out = render_to_string(
        "ddl_gh_ost/progress_rebuild_batch.html",
        {"ids": [1, 2], "since": "2026-12-16T00:00:00+08:00", "count": 2},
    )
    assert "批次进度" in out
    assert "/gh_ost/rebuild/batch_status/" in out
    assert "/gh_ost/rebuild/pending_status/" in out


def test_batch_template_ids_rendered_as_js_array():
    """★ `var IDS` 必须渲染成**数组字面量**, 否则整个脚本语法错误不执行。

    踩过的坑 (2026-12-16 134 dev 真浏览器实测):
        模板写成 `var IDS = {{ ids|join:"," }};` -> 渲染成 `var IDS = 146,147;`
        -> SyntaxError: Unexpected number -> **整个 <script> 不执行**
        -> 批次页只剩骨架: 汇总全是 0、状态列全是「—」、一行都不刷新。
        单测当时只断言了「模板能渲染」(渲染确实成功), 抓不到 JS 层的语法错。

    下面用 IDS.length / IDS.join / IDS.indexOf / IDS.push, 所以必须是数组。
    """
    out = render_to_string(
        "ddl_gh_ost/progress_rebuild_batch.html",
        {"ids": [146, 147], "since": "2026-12-16T00:00:00+08:00", "count": 2},
    )
    assert re.search(r"var IDS = \[146,147\];", out), "IDS 必须渲染成数组字面量"
    # 反向断言: 不能出现没有方括号的裸逗号列表
    #   (只看**行首**赋值 —— 模板注释里留着 `var IDS = 146,147;` 这个反例说明, 不是代码)
    assert not re.search(r"^[ \t]*var IDS = 146,147;", out, re.M), (
        "IDS 不能渲染成裸逗号列表"
    )


def _script_blocks(html):
    """取出 HTML 里的 <script>...</script> 正文。"""
    return re.findall(r"<script[^>]*>(.*?)</script>", html, flags=re.S | re.I)


# 模板里由 Django 插值出来的 JS 变量 —— 这些值一旦没加引号/方括号就是 JS 语法错
_JS_VARS = ("IDS", "SINCE", "COUNT", "EXPECTED")
# 只认**行首**的赋值 (允许缩进): 注释里的反例 (// ... var IDS = 146,147;) 不算
_ASSIGN_RE = re.compile(r"^[ \t]*var\s+(\w+)\s*=\s*([^;]+);", re.M)


def _assert_js_literals_valid(code, label):
    """模板插值出来的 JS 变量必须是**合法字面量**。

    不依赖 node 的轻量检查 (node 在 134 dev 上没有, 不能当唯一防线):
        var IDS = 146,147;   -> 非法 (逗号列表) -> SyntaxError: Unexpected number
        var IDS = [146,147]; -> 合法
        var SINCE = '...';   -> 合法
    """
    for name, raw in _ASSIGN_RE.findall(code):
        if name not in _JS_VARS:
            continue
        v = raw.strip()
        ok = (
            (v.startswith("'") and v.endswith("'"))
            or (v.startswith('"') and v.endswith('"'))
            or bool(re.fullmatch(r"-?\d+", v))
            or bool(re.fullmatch(r"\[[^\[\]]*\]", v))
            or v in ("true", "false", "null", "undefined")
        )
        assert ok, "%s: 变量 %s 的值不是合法 JS 字面量: %r" % (label, name, v)


def test_batch_template_js_vars_are_valid_literals():
    """★ 批次页: 模板插值出来的 JS 变量必须是合法字面量 (不依赖 node)。"""
    out = render_to_string(
        "ddl_gh_ost/progress_rebuild_batch.html",
        {"ids": [146, 147], "since": "2026-12-16T00:00:00+08:00", "count": 2},
    )
    for idx, code in enumerate(_script_blocks(out)):
        _assert_js_literals_valid(code, "批次页 script#%d" % idx)


def test_pending_template_js_vars_are_valid_literals():
    """★ 占位页: 模板插值出来的 JS 变量必须是合法字面量 (不依赖 node)。"""
    out = render_to_string(
        "ddl_gh_ost/progress_rebuild_pending.html",
        {"since": "2026-12-16T00:00:00+08:00", "count": 3},
    )
    for idx, code in enumerate(_script_blocks(out)):
        _assert_js_literals_valid(code, "占位页 script#%d" % idx)


def test_batch_template_js_syntax_valid():
    """★ 用 node --check 真校验批次页 <script> 的 JS 语法。

    背景: 「模板能渲染」不等于「JS 能解析」。134 dev 首次真跑时
        `var IDS = 146,147;` 让整个脚本不执行, 而单测全绿。
    node 不在 134 dev 上 -> 找不到就跳过 (本机 / CI 有 node 时才跑)。
    """
    import shutil
    import subprocess
    import tempfile

    node = shutil.which("node")
    if not node:
        pytest.skip("node 不可用, 跳过 JS 语法校验")

    out = render_to_string(
        "ddl_gh_ost/progress_rebuild_batch.html",
        {"ids": [146, 147], "since": "2026-12-16T00:00:00+08:00", "count": 2},
    )
    blocks = _script_blocks(out)
    assert blocks, "批次页里应该有 <script> 块"
    for idx, code in enumerate(blocks):
        with tempfile.NamedTemporaryFile(
                "w", suffix=".js", delete=False, encoding="utf-8") as f:
            f.write(code)
            path = f.name
        try:
            proc = subprocess.run(
                [node, "--check", path], capture_output=True, text=True)
            assert proc.returncode == 0, (
                "批次页第 %d 个 <script> 有 JS 语法错: %s" % (idx, proc.stderr)
            )
        finally:
            os.unlink(path)


def test_pending_template_js_syntax_valid():
    """★ 占位页 <script> 的 JS 语法也要过 node --check。"""
    import shutil
    import subprocess
    import tempfile

    node = shutil.which("node")
    if not node:
        pytest.skip("node 不可用, 跳过 JS 语法校验")

    out = render_to_string(
        "ddl_gh_ost/progress_rebuild_pending.html",
        {"since": "2026-12-16T00:00:00+08:00", "count": 3},
    )
    blocks = _script_blocks(out)
    assert blocks, "占位页里应该有 <script> 块"
    for idx, code in enumerate(blocks):
        with tempfile.NamedTemporaryFile(
                "w", suffix=".js", delete=False, encoding="utf-8") as f:
            f.write(code)
            path = f.name
        try:
            proc = subprocess.run(
                [node, "--check", path], capture_output=True, text=True)
            assert proc.returncode == 0, (
                "占位页第 %d 个 <script> 有 JS 语法错: %s" % (idx, proc.stderr)
            )
        finally:
            os.unlink(path)


def test_pending_template_renders_with_count():
    """★ 占位页模板带 count 分流 (>1 走批次页)。"""
    out = render_to_string(
        "ddl_gh_ost/progress_rebuild_pending.html",
        {"since": "2026-12-16T00:00:00+08:00", "count": 3},
    )
    assert "COUNT" in out
    assert "/gh_ost/rebuild/progress/batch/?ids=" in out
    assert re.search(r"var COUNT = 3;", out)
