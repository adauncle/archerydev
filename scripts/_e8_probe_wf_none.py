"""134 dev 只读探针: 定位详情页 HTML 里 'wf#None' 出现在哪。"""
from django.test import Client
from django.utils import timezone

from common.utils.const import WorkflowStatus, WorkflowType
from sql.models import (
    Instance, ResourceGroup, Users, SqlWorkflow, SqlWorkflowContent, WorkflowAudit,
)
from sql.extensions.ddl_sync.models import DdlSyncPair, DdlSyncHistory

p = print
TAG = "e8-probe"

mysql_inst = Instance.objects.filter(db_type="mysql").order_by("id").first()
doris_inst = Instance.objects.filter(db_type="doris").order_by("id").first()
grp, _ = ResourceGroup.objects.get_or_create(
    group_name="e8 probe group %s" % TAG, defaults=dict(group_parent_id=0))
su = Users.objects.filter(is_superuser=True).first() or Users.objects.first()

pair = DdlSyncPair.objects.filter(target_instance__db_type="doris").first()
CREATED_PAIR = False
if not pair:
    from sql.extensions.ddl_sync.services import compute_diff as _CD
    src_db = None
    for cand in ("hly_accesscard", "archery"):
        try:
            t = _CD._fetch_tables(mysql_inst, cand)
        except Exception:
            t = []
        if len(t) >= 2:
            src_db = cand
            break
    tgt_db = "ods"
    try:
        _CD._fetch_tables(doris_inst, tgt_db)
    except Exception:
        tgt_db = "archery"
        _CD._fetch_tables(doris_inst, tgt_db)
    tt = _CD._fetch_tables(doris_inst, tgt_db)
    pfx = sorted({t.split("_")[1] for t in tt
                  if t.startswith("ods_") and len(t.split("_")) >= 4})
    pair = DdlSyncPair.objects.create(
        name="probe_e8_doris",
        source_instance=mysql_inst, source_db=src_db,
        target_instance=doris_inst, target_db=tgt_db,
        target_group=grp, target_group_name=grp.group_name,
        sync_mode="whitelist", enabled=True, created_by=su,
        target_table_prefix=(pfx[0] if pfx else "accard"),
        target_table_suffixes="df,di",
    )
    CREATED_PAIR = True
    p("新建探针库对 id=%s" % pair.id)

wf = SqlWorkflow.objects.create(
    workflow_name="[e8-probe] 定位 wf#None",
    group_id=grp.group_id, group_name=grp.group_name,
    engineer=su.username, engineer_display="probe",
    audit_auth_groups="", status="workflow_finish",
    syntax_type=2, is_backup=0,
    instance=mysql_inst, db_name=pair.source_db,
)
SqlWorkflowContent.objects.create(workflow=wf, sql_content="select 1;", review_content="[]")
WorkflowAudit.objects.create(
    group_id=grp.group_id, group_name=grp.group_name,
    workflow_id=wf.id, workflow_type=WorkflowType.SQL_REVIEW,
    workflow_title="probe", workflow_remark="probe",
    audit_auth_groups=str(grp.group_id), current_audit=str(grp.group_id),
    next_audit="", current_status=WorkflowStatus.PASSED,
    create_user=su.username, create_time=timezone.now(), sys_time=timezone.now(),
)
DdlSyncHistory.objects.create(
    pair=pair, source_workflow=wf, table_name="(未识别)",
    ddl_text="update accesscard_x set a = 1 where id = 1",
    sync_status="skipped",
    error_message="Doris 侧只同步 ADD COLUMN 与 DELETE, 该语句已跳过",
    finished_at=timezone.now(),
)

client = Client()
client.force_login(su)
r = client.get("/detail/%s/" % wf.id, HTTP_HOST="127.0.0.1")
html = r.content.decode("utf-8", errors="replace")
p("HTTP %s, 长度 %d" % (r.status_code, len(html)))

p("")
p("=== 'wf#None' 出现次数 = %d ===" % html.count("wf#None"))
start = 0
while True:
    i = html.find("wf#None", start)
    if i < 0:
        break
    p("--- 位置 %d ---" % i)
    p(html[max(0, i - 700):i + 200])
    start = i + 1

p("")
p("=== 'None' 相关可疑片段计数 ===")
for pat in ("wf#None", "/detail/None/", "None ("):
    p("  %-16s %d 次" % (pat, html.count(pat)))

# 清理
wf_ids = [wf.id]
DdlSyncHistory.objects.filter(source_workflow_id__in=wf_ids).delete()
WorkflowAudit.objects.filter(workflow_id__in=wf_ids).delete()
SqlWorkflowContent.objects.filter(workflow_id__in=wf_ids).delete()
SqlWorkflow.objects.filter(id__in=wf_ids).delete()
if CREATED_PAIR:
    DdlSyncHistory.objects.filter(pair=pair).delete()
    DdlSyncPair.objects.filter(name="probe_e8_doris").delete()
ResourceGroup.objects.filter(group_name="e8 probe group %s" % TAG).delete()
p("")
p("探针产物已清理")
