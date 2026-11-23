# -*- coding: utf-8 -*-
"""源工单详情页跨库同步块 —— 只展示真正生成了镜像工单的条目

关联: docs/changelogs/2026-11-23_ddl-sync-detail-only-mirror-workflows.md

需求原话 (产品负责人):
    「原来的逻辑是只有生成镜像工单的才会显示, 所以不会触发镜像工单的不需要展示」

根因: sql/views.py 的 ddl_sync_as_source 把**所有** history 行 (含 skipped /
      target_workflow=None) 都塞进 context —— 而 2026-09-02 原始设计里这个块
      只列镜像工单 (模板无条件渲染 wf#{{ h.target_workflow_id }})。

覆盖:
1. ★ view 层过滤 —— 没生成镜像工单的记录不展示
2. ★ 一条镜像工单都没有 -> 整块不出现
3. ★ failed 的镜像工单**必须**继续展示 (不能按 sync_status 过滤)
4. ★ 文案 / 徽标三态 / error_message 状态守卫
5. ★ 同步判定零变化 (本次只改展示层)
"""
import io
import os
import re

import pytest

from common.utils.const import WorkflowStatus, WorkflowType
from sql.extensions.ddl_sync.models import DdlSyncHistory, DdlSyncPair
from sql.models import (
    Instance, ResourceGroup, SqlWorkflow, SqlWorkflowContent, Users, WorkflowAudit,
)

pytestmark = pytest.mark.django_db

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEMPLATE_PATH = os.path.join(ROOT, "sql", "templates", "detail.html")
VIEWS_PATH = os.path.join(ROOT, "sql", "views.py")

BLOCK_TITLE = "DDL 跨库同步 - 已配置"


# ====================== 夹具 ======================

@pytest.fixture
def env():
    """一套最小可用的对象图: 源实例/目标实例/组/超管/库对。"""
    src_inst = Instance.objects.create(
        instance_name="e9_src_mysql", type="master", db_type="mysql",
        host="127.0.0.1", port=3306, user="u", password="p",
    )
    tgt_inst = Instance.objects.create(
        instance_name="e9_tgt_mysql", type="master", db_type="mysql",
        host="127.0.0.2", port=3306, user="u", password="p",
    )
    grp = ResourceGroup.objects.create(group_name="e9_grp")
    su = Users.objects.create(username="e9_user", display="e9", is_superuser=True)
    pair = DdlSyncPair.objects.create(
        name="e9_pair",
        source_instance=src_inst, source_db="e9_db",
        target_instance=tgt_inst, target_db="e9_db_history",
        target_group=grp, target_group_name=grp.group_name,
        sync_mode="whitelist", enabled=True, created_by=su,
    )
    return dict(src=src_inst, tgt=tgt_inst, grp=grp, su=su, pair=pair)


def _mk_wf(env, name, instance=None, db=None, status="workflow_finish"):
    wf = SqlWorkflow.objects.create(
        workflow_name=name,
        group_id=env["grp"].group_id, group_name=env["grp"].group_name,
        engineer=env["su"].username, engineer_display="e9",
        audit_auth_groups="", status=status,
        syntax_type=2, is_backup=0,
        instance=instance or env["src"], db_name=db or env["pair"].source_db,
    )
    SqlWorkflowContent.objects.create(
        workflow=wf, sql_content="select 1;", review_content="[]")
    WorkflowAudit.objects.create(
        group_id=env["grp"].group_id, group_name=env["grp"].group_name,
        workflow_id=wf.id, workflow_type=WorkflowType.SQL_REVIEW,
        workflow_title=name, workflow_remark="e9",
        audit_auth_groups=str(env["grp"].group_id),
        current_audit=str(env["grp"].group_id),
        next_audit="", current_status=WorkflowStatus.PASSED,
        create_user=env["su"].username,
        create_time=__import__("django.utils.timezone", fromlist=["x"]).now(),
        sys_time=__import__("django.utils.timezone", fromlist=["x"]).now(),
    )
    return wf


def _render(env, wf):
    """用 Django test client 打**真实路由** /detail/<id>/ 。"""
    from django.test import Client
    c = Client()
    c.force_login(env["su"])
    # pytest 下 Django 保证 'testserver' 在 ALLOWED_HOSTS 里
    r = c.get("/detail/%s/" % wf.id, HTTP_HOST="testserver")
    return r


def _block(html):
    """抠出跨库同步 alert 块; 块不存在时返回空串。"""
    i = html.find(BLOCK_TITLE)
    if i < 0:
        return ""
    start = html.rfind('<div class="alert', 0, i)
    end = html.find("</div>", i)
    return html[start:end] if start >= 0 else html[i:i + 2000]


# ====================== 1. view 层过滤 + 渲染 ======================

def test_view_filters_out_history_without_mirror_workflow(env):
    """★ 正题: 没生成镜像工单的记录不展示, 生成了的照常展示。"""
    wf = _mk_wf(env, "[e9] 混合")
    mirror = _mk_wf(env, "[镜像] [e9] 混合", instance=env["tgt"],
                    db=env["pair"].target_db, status="workflow_manreviewing")

    # 一条有镜像工单 (syncing)
    DdlSyncHistory.objects.create(
        pair=env["pair"], source_workflow=wf, target_workflow=mirror,
        table_name="t_mirror", ddl_text="delete from t_mirror where id = 1",
        sync_status="syncing",
    )
    # 三条没有镜像工单 (skipped) —— 生产 wf#5113 的形态
    for i in range(3):
        DdlSyncHistory.objects.create(
            pair=env["pair"], source_workflow=wf,
            table_name="t_skip_%d" % i,
            ddl_text="update t_skip_%d set a = 1 where id = 2" % i,
            sync_status="skipped",
            error_message="Doris 侧只同步 ADD COLUMN 与 DELETE, 该语句已跳过",
        )

    r = _render(env, wf)
    assert r.status_code == 200, "详情页 HTTP %s" % r.status_code
    html = r.content.decode("utf-8", errors="replace")
    blk = _block(html)

    assert blk, "跨库同步块应该出现 (有 1 个镜像工单)"
    assert ("wf#%s" % mirror.id) in blk, "镜像工单链接没渲染出来"
    assert "t_mirror" in blk, "镜像工单那行的表名没渲染"
    # 没生成镜像工单的三条**一条都不许出现**
    for i in range(3):
        assert "t_skip_%d" % i not in blk, "跳过的记录不该展示 (t_skip_%d)" % i
    assert "该语句已跳过" not in blk, "跳过原因不该展示"


def test_render_hides_block_when_no_mirror_workflow(env):
    """★ 一条镜像工单都没有 -> 整块不出现 (生产 wf#5113 的形态)。"""
    wf = _mk_wf(env, "[e9] 全跳过")
    for i in range(4):
        DdlSyncHistory.objects.create(
            pair=env["pair"], source_workflow=wf,
            table_name="t_skip_%d" % i,
            ddl_text="update t_skip_%d set a = 1 where id = 2" % i,
            sync_status="skipped",
            error_message="Doris 侧只同步 ADD COLUMN 与 DELETE, 该语句已跳过",
        )

    r = _render(env, wf)
    assert r.status_code == 200
    html = r.content.decode("utf-8", errors="replace")
    assert BLOCK_TITLE not in html, "0 个镜像工单时整块应该隐藏"
    assert "wf#None" not in html
    assert "未生成镜像工单" not in html


def test_render_shows_failed_mirror_workflow(env):
    """★ failed 的镜像工单**必须**继续展示 —— 不能按 sync_status 过滤。"""
    wf = _mk_wf(env, "[e9] 失败")
    mirror = _mk_wf(env, "[镜像] [e9] 失败", instance=env["tgt"],
                    db=env["pair"].target_db, status="workflow_exception")
    DdlSyncHistory.objects.create(
        pair=env["pair"], source_workflow=wf, target_workflow=mirror,
        table_name="t_failed", ddl_text="delete from t_failed where id = 1",
        sync_status="failed",
        error_message="镜像工单 #%s status=workflow_exception → 联动切 failed" % mirror.id,
    )

    r = _render(env, wf)
    assert r.status_code == 200
    html = r.content.decode("utf-8", errors="replace")
    blk = _block(html)
    assert blk, "failed 的镜像工单必须展示"
    assert ("wf#%s" % mirror.id) in blk
    assert "t_failed" in blk
    assert "异常" in blk, "徽标应是「异常」"
    assert "联动切 failed" in blk, "失败原因要显示"


def test_render_synced_row_hides_d25_legacy_noise(env):
    """★ 历史 synced 行里的 D25 前噪声文案不该以红色「原因」出现。"""
    wf = _mk_wf(env, "[e9] 历史 synced")
    mirror = _mk_wf(env, "[镜像] [e9] 历史 synced", instance=env["tgt"],
                    db=env["pair"].target_db, status="workflow_finish")
    DdlSyncHistory.objects.create(
        pair=env["pair"], source_workflow=wf, target_workflow=mirror,
        table_name="t_synced", ddl_text="delete from t_synced where id = 1",
        sync_status="synced",
        # D25 (2026-09-03) 修复之前, 成功联动也会往 error_message 写这段
        error_message="镜像工单 #%s status=workflow_finish → DdlSyncHistory 联动切 synced" % mirror.id,
    )

    r = _render(env, wf)
    assert r.status_code == 200
    html = r.content.decode("utf-8", errors="replace")
    blk = _block(html)
    assert blk, "synced 的镜像工单要展示"
    assert ("wf#%s" % mirror.id) in blk
    assert "联动切 synced" not in blk, "synced 行的 D25 噪声不该渲染"
    assert "已完成" in blk, "徽标应是「已完成」"


def test_render_badge_progress_when_mirror_still_syncing(env):
    """★ 镜像工单还在跑 -> 徽标「联动中」。"""
    wf = _mk_wf(env, "[e9] 进行中")
    mirror = _mk_wf(env, "[镜像] [e9] 进行中", instance=env["tgt"],
                    db=env["pair"].target_db, status="workflow_manreviewing")
    DdlSyncHistory.objects.create(
        pair=env["pair"], source_workflow=wf, target_workflow=mirror,
        table_name="t_syncing", ddl_text="delete from t_syncing where id = 1",
        sync_status="syncing",
    )
    r = _render(env, wf)
    html = r.content.decode("utf-8", errors="replace")
    blk = _block(html)
    assert "联动中" in blk, "徽标应是「联动中」"
    assert re.search(r"共触发 <strong>1</strong> 个镜像工单", blk) is not None, \
        re.sub(r"\s+", " ", blk)[:200]


# ====================== 2. 模板源码级断言 ======================

def _template_text():
    with io.open(TEMPLATE_PATH, encoding="utf-8") as f:
        return f.read()


def _views_text():
    with io.open(VIEWS_PATH, encoding="utf-8") as f:
        return f.read()


def test_template_has_no_not_generated_branch():
    """★ 模板不再有「未生成镜像工单」的 else 分支。"""
    t = _template_text()
    assert "未生成镜像工单" not in t, "模板里还有「未生成镜像工单」"
    assert "{% if h.target_workflow_id %}" not in t, "模板还在按 target_workflow 分支"
    # 无条件渲染 wf# 链接
    assert "wf#{{ h.target_workflow_id }}" in t


def test_template_wording_is_mirror_workflow_count():
    """★ 文案是「共触发 N 个镜像工单」(过滤后 N 就是镜像工单数)。"""
    t = _template_text()
    assert "共触发 <strong>{{ ddl_sync_as_source|length }}</strong> 个镜像工单" in t
    assert "条同步判定" not in t, "旧的「条同步判定」文案还在"
    assert "条已生成镜像工单" not in t
    assert "ddl_sync_mirror_count" not in t, "还在用已废弃的 ddl_sync_mirror_count"


def test_template_badge_has_three_states():
    """★ 徽标三态: 异常 / 联动中 / 已完成。"""
    t = _template_text()
    assert "ddl_sync_block_state" in t
    for word in ("异常", "联动中", "已完成"):
        assert word in t, "徽标缺少「%s」" % word
    assert "已判定" not in t, "旧的「已判定」徽标还在"


def test_template_error_message_guarded_by_status():
    """★ error_message 只对 failed/rolled_back/skipped 渲染。

    模板里是**嵌套 if** (Django 模板不支持 in (a, b, c), 也不支持括号表达式):
        {% if h.error_message %}
            {% if h.sync_status == 'failed' or ... %}
            · 原因 {{ h.error_message }}
            {% endif %}
        {% endif %}
    ⇒ 守卫必须夹在「取 error_message」与「渲染 error_message」之间。
    """
    t = _template_text()
    assert "h.error_message" in t
    guard = ("h.sync_status == 'failed' or h.sync_status == 'rolled_back' "
             "or h.sync_status == 'skipped'")
    assert guard in t, "error_message 没按 sync_status 守卫"
    i_if = t.index("{% if h.error_message %}")
    i_guard = t.index(guard)
    i_render = t.index("{{ h.error_message }}")
    assert i_if < i_guard < i_render, \
        "守卫必须夹在取 error_message 与渲染 error_message 之间 (if=%d guard=%d render=%d)" \
        % (i_if, i_guard, i_render)


def test_template_has_no_assertion_literal():
    """★ HTML 注释会原样输出到页面 —— 注释里别写断言要查的字符串。"""
    t = _template_text()
    for lit in ("wf#None", "(未识别)", "未生成镜像工单"):
        assert lit not in t, "模板里有 %r 字面量 (HTML 注释会原样输出到页面)" % lit


def test_view_filters_and_computes_block_state():
    """★ view 必须过滤 + 算块状态。"""
    v = _views_text()
    assert ".exclude(target_workflow_id=None)" in v, "view 没过滤掉没生成镜像工单的"
    assert "ddl_sync_block_state" in v
    assert '"ddl_sync_block_state": ddl_sync_block_state' in v
    assert "ddl_sync_mirror_count" not in v, "已废弃的 ddl_sync_mirror_count 还在"
    # 表名兜底仍在 (E8 的 D4 不能因为 E9 丢掉)
    assert "_extract_statement_table" in v
    assert "loose=True" in v


def test_sync_logic_untouched():
    """★ 同步判定零变化 —— E9 只改展示层。"""
    from sql.extensions.ddl_sync.services import sync_trigger as ST
    stmts = ST._extract_doris_statements(
        "update accesscard_cardaccount set vehicle_id = 1 where id = 2;")
    assert len(stmts) == 1
    assert stmts[0]["supported"] is False, "UPDATE 仍然 unsupported"
    assert stmts[0]["kind"] == "other"
    assert stmts[0]["reason"] == "Doris 侧只同步 ADD COLUMN 与 DELETE, 该语句已跳过"
