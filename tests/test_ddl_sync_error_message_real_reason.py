# -*- coding: utf-8 -*-
"""同步历史 —— error_message 写真实失败原因, 联动说明挪到 sync_note

关联: docs/changelogs/2026-12-10_ddl-sync-error-message-real-reason.md

触发工单: 生产 wf#5233。

根因:
    D23 联动 handler 写进 error_message 的是「联动动作说明」
    ("镜像工单 #5233 status=workflow_exception → DdlSyncHistory 联动切 failed"),
    不是真正的失败原因。D25 (2026-09-03) 只解决了「成功时别写」,
    没解决「失败时写对了」——
    DBA 看到的红字是平台自己干了什么, 真正的 Doris 报错藏在执行记录里。

修法 (产品负责人 2026-12-10 拍板):
    error_message = 引擎原始报错 (从镜像工单 execute_result 里抽);
    联动说明挪到新字段 sync_note; 页面两者分开显示。

覆盖:
    A. `_extract_target_failure_reason()` —— 抽取规则 + 三种退路
    B. 联动 handler —— error_message / sync_note 各写各的
    C. 详情页 —— 「错误信息」与「联动说明」分开显示, 不串位
"""
import io
import json
import os

import pytest

from common.utils.const import WorkflowStatus, WorkflowType
from sql.extensions.ddl_sync.models import DdlSyncHistory, DdlSyncPair
from sql.extensions.ddl_sync.services.sync_trigger import (
    _extract_target_failure_reason,
    target_workflow_status_handler,
)
from sql.models import (
    Instance, ResourceGroup, SqlWorkflow, SqlWorkflowContent, Users, WorkflowAudit,
)

pytestmark = pytest.mark.django_db

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEMPLATE_PATH = os.path.join(ROOT, "sql", "templates", "detail.html")

# 生产 wf#5233 的真实报错 (Doris 引擎原始报错)
DORIS_REAL_ERROR = (
    "异常信息：(1105, 'errCode = 2, detailMessage = "
    "Can not change from nullable to non-nullable')"
)


# ===========================================================================
# 夹具
# ===========================================================================
@pytest.fixture
def env():
    src_inst = Instance.objects.create(
        instance_name="er_src_mysql", type="master", db_type="mysql",
        host="127.0.0.1", port=3306, user="u", password="p",
    )
    tgt_inst = Instance.objects.create(
        instance_name="er_tgt_doris", type="master", db_type="doris",
        host="127.0.0.2", port=9030, user="u", password="p",
    )
    grp = ResourceGroup.objects.create(group_name="er_grp")
    su = Users.objects.create(username="er_user", display="er", is_superuser=True)
    pair = DdlSyncPair.objects.create(
        name="er_pair",
        source_instance=src_inst, source_db="er_db",
        target_instance=tgt_inst, target_db="er_db_history",
        target_group=grp, target_group_name=grp.group_name,
        sync_mode="whitelist", enabled=True, created_by=su,
    )
    return dict(src=src_inst, tgt=tgt_inst, grp=grp, su=su, pair=pair)


def _mk_wf(env, name, instance=None, db=None, status="workflow_finish", execute_result=""):
    wf = SqlWorkflow.objects.create(
        workflow_name=name,
        group_id=env["grp"].group_id, group_name=env["grp"].group_name,
        engineer=env["su"].username, engineer_display="er",
        audit_auth_groups="", status=status,
        syntax_type=2, is_backup=0,
        instance=instance or env["src"], db_name=db or env["pair"].source_db,
    )
    SqlWorkflowContent.objects.create(
        workflow=wf, sql_content="select 1;", review_content="[]",
        execute_result=execute_result,
    )
    WorkflowAudit.objects.create(
        group_id=env["grp"].group_id, group_name=env["grp"].group_name,
        workflow_id=wf.id, workflow_type=WorkflowType.SQL_REVIEW,
        workflow_title=name, workflow_remark="er",
        audit_auth_groups=str(env["grp"].group_id),
        current_audit=str(env["grp"].group_id),
        next_audit="", current_status=WorkflowStatus.PASSED,
        create_user=env["su"].username,
    )
    return wf


def _render(env, wf):
    from django.test import Client
    c = Client()
    c.force_login(env["su"])
    return c.get("/detail/%s/" % wf.id, HTTP_HOST="testserver")


def _set_execute_result(wf, execute_result):
    SqlWorkflowContent.objects.filter(workflow=wf).update(execute_result=execute_result)


# ===========================================================================
# A. 抽取规则
# ===========================================================================
def test_extract_reason_from_execute_result(env):
    """★ 正题: 从执行记录里抽出引擎原始报错。"""
    mirror = _mk_wf(env, "[镜像] er", instance=env["tgt"], db=env["pair"].target_db,
                    status="workflow_exception")
    _set_execute_result(mirror, json.dumps([
        {"id": 1, "stage": "", "errlevel": 2, "stagestatus": "Execute Failed",
         "errormessage": DORIS_REAL_ERROR,
         "sql": "ALTER TABLE `ods_x_df` ADD COLUMN `c1` INT;"},
    ]))
    reason = _extract_target_failure_reason(mirror)
    assert "Can not change from nullable to non-nullable" in reason
    assert "errCode = 2" in reason


def test_extract_reason_prefers_errlevel_row(env):
    """有多行时优先取 errlevel 非 0 的那行。"""
    mirror = _mk_wf(env, "[镜像] er2", instance=env["tgt"], db=env["pair"].target_db,
                    status="workflow_exception")
    _set_execute_result(mirror, json.dumps([
        {"id": 1, "errlevel": 0, "stagestatus": "Audit completed",
         "errormessage": ""},
        {"id": 2, "errlevel": 2, "stagestatus": "Execute Failed",
         "errormessage": DORIS_REAL_ERROR},
    ]))
    reason = _extract_target_failure_reason(mirror)
    assert "Can not change from nullable to non-nullable" in reason


def test_extract_reason_falls_back_to_any_message(env):
    """没有 errlevel 非 0 的行时, 取任何一条带报错文案的行。"""
    mirror = _mk_wf(env, "[镜像] er3", instance=env["tgt"], db=env["pair"].target_db,
                    status="workflow_exception")
    _set_execute_result(mirror, json.dumps([
        {"id": 1, "errlevel": 0, "stagestatus": "Execute Failed",
         "errormessage": DORIS_REAL_ERROR},
    ]))
    reason = _extract_target_failure_reason(mirror)
    assert "Can not change from nullable to non-nullable" in reason


def test_extract_reason_empty_execute_result(env):
    """没有执行记录 -> 按状态给一句人话 (不能是空串, 空串页面什么都不显示)。"""
    mirror = _mk_wf(env, "[镜像] er4", instance=env["tgt"], db=env["pair"].target_db,
                    status="workflow_exception")
    reason = _extract_target_failure_reason(mirror)
    assert reason
    assert "异常" in reason


def test_extract_reason_broken_json(env):
    """执行记录不是合法 JSON -> 退路, 不能抛异常。"""
    mirror = _mk_wf(env, "[镜像] er5", instance=env["tgt"], db=env["pair"].target_db,
                    status="workflow_exception")
    _set_execute_result(mirror, "{not json")
    reason = _extract_target_failure_reason(mirror)
    assert reason


def test_extract_reason_not_a_list(env):
    mirror = _mk_wf(env, "[镜像] er6", instance=env["tgt"], db=env["pair"].target_db,
                    status="workflow_exception")
    _set_execute_result(mirror, json.dumps({"a": 1}))
    reason = _extract_target_failure_reason(mirror)
    assert reason


def test_extract_reason_rejected(env):
    """被拒绝的镜像工单 -> 「被拒绝」。"""
    mirror = _mk_wf(env, "[镜像] er7", instance=env["tgt"], db=env["pair"].target_db,
                    status="workflow_reject")
    reason = _extract_target_failure_reason(mirror)
    assert "拒绝" in reason


def test_extract_reason_aborted(env):
    mirror = _mk_wf(env, "[镜像] er8", instance=env["tgt"], db=env["pair"].target_db,
                    status="workflow_abort")
    reason = _extract_target_failure_reason(mirror)
    assert "中止" in reason


# ===========================================================================
# B. 联动 handler
# ===========================================================================
def test_handler_writes_real_reason_and_sync_note(env):
    """★ 正题: error_message = 真实原因, sync_note = 联动说明。"""
    src = _mk_wf(env, "er src")
    mirror = _mk_wf(env, "[镜像] er src", instance=env["tgt"],
                    db=env["pair"].target_db, status="workflow_exception",
                    execute_result=json.dumps([
                        {"id": 1, "errlevel": 2, "stagestatus": "Execute Failed",
                         "errormessage": DORIS_REAL_ERROR},
                    ]))
    hist = DdlSyncHistory.objects.create(
        pair=env["pair"], source_workflow=src, target_workflow=mirror,
        table_name="t_x", ddl_text="ALTER TABLE t_x ADD COLUMN c1 INT;",
        sync_status="syncing",
    )

    mirror.status = "workflow_exception"
    mirror.save()

    hist.refresh_from_db()
    assert hist.sync_status == "failed"
    assert "Can not change from nullable to non-nullable" in hist.error_message
    assert "→ DdlSyncHistory 联动切 failed" in hist.sync_note
    assert "联动切 failed" not in hist.error_message, "联动说明不许再塞进 error_message"


def test_handler_synced_does_not_write_reason(env):
    """★ D25 语义保留: synced 成功联动不污染 error_message。"""
    src = _mk_wf(env, "er src2")
    mirror = _mk_wf(env, "[镜像] er src2", instance=env["tgt"],
                    db=env["pair"].target_db, status="workflow_finish")
    hist = DdlSyncHistory.objects.create(
        pair=env["pair"], source_workflow=src, target_workflow=mirror,
        table_name="t_y", ddl_text="ALTER TABLE t_y ADD COLUMN c1 INT;",
        sync_status="syncing",
    )

    mirror.status = "workflow_finish"
    mirror.save()

    hist.refresh_from_db()
    assert hist.sync_status == "synced"
    assert not hist.error_message
    assert not hist.sync_note


def test_handler_reject_maps_to_skipped(env):
    """被拒绝 -> skipped + 真实原因。"""
    src = _mk_wf(env, "er src3")
    mirror = _mk_wf(env, "[镜像] er src3", instance=env["tgt"],
                    db=env["pair"].target_db, status="workflow_manreviewing")
    hist = DdlSyncHistory.objects.create(
        pair=env["pair"], source_workflow=src, target_workflow=mirror,
        table_name="t_z", ddl_text="ALTER TABLE t_z ADD COLUMN c1 INT;",
        sync_status="syncing",
    )

    mirror.status = "workflow_reject"
    mirror.save()

    hist.refresh_from_db()
    assert hist.sync_status == "skipped"
    assert "拒绝" in hist.error_message
    assert "联动切 skipped" in hist.sync_note


def test_model_has_sync_note_field():
    """模型上必须有 sync_note 字段 (否则模板渲染不了)。"""
    field = DdlSyncHistory._meta.get_field("sync_note")
    assert field is not None
    assert field.get_default() == ""


# ===========================================================================
# C. 详情页
# ===========================================================================
def test_mirror_page_shows_real_reason_and_sync_note(env):
    """★ 镜像工单页: 「错误信息」是真实原因, 「联动说明」是联动说明。"""
    src = _mk_wf(env, "er src4")
    mirror = _mk_wf(env, "[镜像] er src4", instance=env["tgt"],
                    db=env["pair"].target_db, status="workflow_exception")
    DdlSyncHistory.objects.create(
        pair=env["pair"], source_workflow=src, target_workflow=mirror,
        table_name="t_m", ddl_text="ALTER TABLE t_m ADD COLUMN c1 INT;",
        sync_status="failed",
        error_message=DORIS_REAL_ERROR,
        sync_note="镜像工单 #%s status=workflow_exception → DdlSyncHistory 联动切 failed" % mirror.id,
    )

    r = _render(env, mirror)
    assert r.status_code == 200
    html = r.content.decode("utf-8", errors="replace")

    assert "错误信息:" in html
    assert "联动说明:" in html
    i_err = html.index("错误信息:")
    i_note = html.index("联动说明:")
    assert i_err < i_note
    seg = html[i_err:i_note]
    assert "Can not change from nullable to non-nullable" in seg, "真实原因要显示在「错误信息」后面"
    assert "联动切 failed" not in seg, "联动说明不许串到「错误信息」位置"


def test_source_page_shows_real_reason_and_sync_note(env):
    """★ 源工单页的「已配置」块: 原因与联动说明分开。"""
    src = _mk_wf(env, "er src5")
    mirror = _mk_wf(env, "[镜像] er src5", instance=env["tgt"],
                    db=env["pair"].target_db, status="workflow_exception")
    DdlSyncHistory.objects.create(
        pair=env["pair"], source_workflow=src, target_workflow=mirror,
        table_name="t_s", ddl_text="ALTER TABLE t_s ADD COLUMN c1 INT;",
        sync_status="failed",
        error_message=DORIS_REAL_ERROR,
        sync_note="镜像工单 #%s status=workflow_exception → DdlSyncHistory 联动切 failed" % mirror.id,
    )

    r = _render(env, src)
    assert r.status_code == 200
    html = r.content.decode("utf-8", errors="replace")

    assert "· 原因" in html
    assert "· 联动说明" in html
    i_reason = html.index("· 原因")
    i_note = html.index("· 联动说明")
    assert i_reason < i_note
    seg = html[i_reason:i_note]
    assert "Can not change from nullable to non-nullable" in seg
    assert "联动切 failed" not in seg


def test_template_has_both_labels():
    """模板层护栏: 两个标签各自渲染各自的字段。"""
    with io.open(TEMPLATE_PATH, encoding="utf-8") as f:
        t = f.read()
    assert "{{ ddl_sync_as_target.error_message }}" in t
    assert "{{ ddl_sync_as_target.sync_note }}" in t
    assert "{{ h.error_message }}" in t
    assert "{{ h.sync_note }}" in t
