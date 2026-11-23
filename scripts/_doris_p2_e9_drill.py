"""134 dev —— E9 端到端真跑: 跨库同步块只展示真的生成了镜像工单的条目。

跑法 (134 dev):
    cd /opt/archery/prod && cat /tmp/_doris_p2_e9_drill.py \
        | PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell

真跑: 造**真实**源工单 + 镜像工单 + SqlWorkflowContent + WorkflowAudit + DdlSyncHistory,
      用 Django test client 打**真实路由** /detail/<id>/, 断言渲染出来的 HTML。

场景:
  A. 4 条全 skipped (生产 wf#5113 形态)      -> 整块不显示
  B. 1 条有镜像工单 + 1 条 skipped          -> 只显示镜像工单那条
  C. failed 的镜像工单                       -> 显示 + 徽标「异常」+ 失败原因
  D. synced 的镜像工单 (带 D25 前的噪声文案)  -> 显示 + 不渲染噪声 + 徽标「已完成」
  E. syncing 的镜像工单                      -> 徽标「联动中」
  F. 同步判定零变化
  G. 清理

不删任何库/表; 演练产物 (工单 + content + audit + history) 收尾清理干净。
"""
import re

from django.test import Client
from django.utils import timezone

from common.utils.const import WorkflowStatus, WorkflowType
from sql.models import (
    Instance, ResourceGroup, Users, SqlWorkflow, SqlWorkflowContent, WorkflowAudit,
)
from sql.extensions.ddl_sync.models import (
    DdlSyncPair, DdlSyncHistory, DdlSyncAuditLog,
)

TAG = "e9-drill"
p = print
FAILED = []
CHECKS = []
BLOCK_TITLE = "DDL 跨库同步 - 已配置"


def check(label, ok, extra=""):
    CHECKS.append((label, ok))
    p("  %s  %s%s" % ("PASS" if ok else "FAIL", label, (" — " + extra) if extra else ""))
    if not ok:
        FAILED.append(label)
    return ok


p("=" * 78)
p("E9 —— 跨库同步块只展示真的生成了镜像工单的条目 (134 dev 端到端真跑)")
p("=" * 78)

mysql_inst = Instance.objects.filter(db_type="mysql").order_by("id").first()
tgt_inst = Instance.objects.filter(db_type="mysql").order_by("id").exclude(
    id=mysql_inst.pk).first() or mysql_inst

grp, _ = ResourceGroup.objects.get_or_create(
    group_name="e9 drill group %s" % TAG, defaults=dict(group_parent_id=0))
su = Users.objects.filter(is_superuser=True).first() or Users.objects.first()

HIST_BEFORE = DdlSyncHistory.objects.count()
WF_BEFORE = SqlWorkflow.objects.count()
p("")
p("[S0] 基线: 工单 %d 条 / history %d 条" % (WF_BEFORE, HIST_BEFORE))

pair = DdlSyncPair.objects.filter(name="drill_e9").first()
if not pair:
    pair = DdlSyncPair.objects.create(
        name="drill_e9",
        source_instance=mysql_inst, source_db="archery",
        target_instance=tgt_inst, target_db="archery_history",
        target_group=grp, target_group_name=grp.group_name,
        sync_mode="whitelist", enabled=True, created_by=su,
    )
    p("  新建演练库对 id=%s name=%s" % (pair.id, pair.name))
else:
    p("  演练库对 id=%s name=%s" % (pair.id, pair.name))


def make_workflow(name, instance=None, db=None, status="workflow_finish"):
    wf = SqlWorkflow.objects.create(
        workflow_name=name,
        group_id=grp.group_id, group_name=grp.group_name,
        engineer=su.username, engineer_display="drill",
        audit_auth_groups="", status=status,
        syntax_type=2, is_backup=0,
        instance=instance or mysql_inst, db_name=db or pair.source_db,
    )
    SqlWorkflowContent.objects.create(workflow=wf, sql_content="select 1;", review_content="[]")
    WorkflowAudit.objects.create(
        group_id=grp.group_id, group_name=grp.group_name,
        workflow_id=wf.id, workflow_type=WorkflowType.SQL_REVIEW,
        workflow_title=name, workflow_remark="drill",
        audit_auth_groups=str(grp.group_id), current_audit=str(grp.group_id),
        next_audit="", current_status=WorkflowStatus.PASSED,
        create_user=su.username, create_time=timezone.now(), sys_time=timezone.now(),
    )
    return wf


def render(wf):
    client = Client()
    client.force_login(su)
    # manage.py shell 里没跑 setup_test_environment, 'testserver' 不在 ALLOWED_HOSTS
    r = client.get("/detail/%s/" % wf.id, HTTP_HOST="127.0.0.1")
    return r


def block_of(html):
    i = html.find(BLOCK_TITLE)
    if i < 0:
        return ""
    start = html.rfind('<div class="alert', 0, i)
    end = html.find("</div>", i)
    return html[start:end] if start >= 0 else html[i:i + 2000]


def dump(label, blk):
    p("  --- %s ---" % label)
    for line in (blk.splitlines() or ["(块不存在 —— 整块没渲染)"]):
        if line.strip():
            p("    %s" % line.strip()[:150])


# ---------- A. 4 条全 skipped (生产 wf#5113 形态) ----------
p("")
p("[S1] 场景 A: 4 条全 skipped (target_workflow=None) —— 生产 wf#5113 的形态")
wf_a = make_workflow("[e9-drill-A] 全部跳过")
for i in range(4):
    DdlSyncHistory.objects.create(
        pair=pair, source_workflow=wf_a,
        table_name="(未识别)",
        ddl_text="update accesscard_x set a = 1 where id = %d" % i,
        sync_status="skipped",
        error_message="Doris 侧只同步 ADD COLUMN 与 DELETE, 该语句已跳过",
        finished_at=timezone.now(),
    )
r = render(wf_a)
html = r.content.decode("utf-8", errors="replace")
blk = block_of(html)
check("场景A: 详情页 HTTP 200", r.status_code == 200, "status=%s" % r.status_code)
dump("场景A 的跨库同步块", blk)
check("场景A: 整块不显示 (一条镜像工单都没有)", BLOCK_TITLE not in html,
      "块还在页面上")
check("场景A: 跳过原因不渲染", "该语句已跳过" not in html)
check("场景A: 不出现 wf#None", "wf#None" not in html)

# ---------- B. 1 条有镜像工单 + 1 条 skipped ----------
p("")
p("[S2] 场景 B: 1 条 syncing (有镜像工单) + 1 条 skipped")
wf_b = make_workflow("[e9-drill-B] 有镜像工单")
mirror_b = make_workflow("[镜像] [e9-drill-B] 有镜像工单", instance=tgt_inst,
                         db=pair.target_db, status="workflow_manreviewing")
DdlSyncHistory.objects.create(
    pair=pair, source_workflow=wf_b, target_workflow=mirror_b,
    table_name="accesscard_cardaccount",
    ddl_text="delete from accesscard_cardaccount where id = 1",
    sync_status="syncing", transformed_ddl_text="DELETE FROM t WHERE id = 1;",
)
DdlSyncHistory.objects.create(
    pair=pair, source_workflow=wf_b,
    table_name="accesscard_obuinfo",
    ddl_text="update accesscard_obuinfo set a = 1 where id = 2",
    sync_status="skipped",
    error_message="Doris 侧只同步 ADD COLUMN 与 DELETE, 该语句已跳过",
    finished_at=timezone.now(),
)
r = render(wf_b)
html = r.content.decode("utf-8", errors="replace")
blk = block_of(html)
check("场景B: 详情页 HTTP 200", r.status_code == 200, "status=%s" % r.status_code)
dump("场景B 的跨库同步块", blk)
check("场景B: 块显示了", bool(blk))
check("场景B: 显示镜像工单链接", ("wf#%s" % mirror_b.id) in blk)
check("场景B: 显示目标实例/库", tgt_inst.instance_name in blk and pair.target_db in blk)
check("场景B: 跳过的那条**不展示**", "accesscard_obuinfo" not in blk)
check("场景B: 跳过原因不渲染", "该语句已跳过" not in blk)
check("场景B: 文案是「共触发 1 个镜像工单」",
      re.search(r"共触发 <strong>1</strong> 个镜像工单", blk) is not None,
      re.sub(r"\s+", " ", blk)[:200])
check("场景B: 徽标是「联动中」", "联动中" in blk)

# ---------- C. failed 的镜像工单 ----------
p("")
p("[S3] 场景 C: failed 的镜像工单 —— 必须展示")
wf_c = make_workflow("[e9-drill-C] 失败")
mirror_c = make_workflow("[镜像] [e9-drill-C] 失败", instance=tgt_inst,
                         db=pair.target_db, status="workflow_exception")
DdlSyncHistory.objects.create(
    pair=pair, source_workflow=wf_c, target_workflow=mirror_c,
    table_name="accesscard_failed",
    ddl_text="delete from accesscard_failed where id = 1",
    sync_status="failed",
    error_message="镜像工单 #%s status=workflow_exception → 联动切 failed" % mirror_c.id,
)
r = render(wf_c)
html = r.content.decode("utf-8", errors="replace")
blk = block_of(html)
check("场景C: 详情页 HTTP 200", r.status_code == 200)
dump("场景C 的跨库同步块", blk)
check("场景C: failed 的镜像工单显示了", ("wf#%s" % mirror_c.id) in blk)
check("场景C: 表名显示了", "accesscard_failed" in blk)
check("场景C: 失败原因显示了", "联动切 failed" in blk)
check("场景C: 徽标是「异常」", "异常" in blk)

# ---------- D. synced + D25 前的噪声 error_message ----------
p("")
p("[S4] 场景 D: synced 的镜像工单, error_message 里带 D25 修复前的噪声")
wf_d = make_workflow("[e9-drill-D] 已同步")
mirror_d = make_workflow("[镜像] [e9-drill-D] 已同步", instance=tgt_inst,
                         db=pair.target_db, status="workflow_finish")
DdlSyncHistory.objects.create(
    pair=pair, source_workflow=wf_d, target_workflow=mirror_d,
    table_name="accesscard_synced",
    ddl_text="delete from accesscard_synced where id = 1",
    sync_status="synced",
    error_message=("镜像工单 #%s status=workflow_finish → "
                   "DdlSyncHistory 联动切 synced" % mirror_d.id),
)
r = render(wf_d)
html = r.content.decode("utf-8", errors="replace")
blk = block_of(html)
check("场景D: 详情页 HTTP 200", r.status_code == 200)
dump("场景D 的跨库同步块", blk)
check("场景D: synced 的镜像工单显示了", ("wf#%s" % mirror_d.id) in blk)
check("场景D: D25 噪声没渲染成「原因」", "联动切 synced" not in blk)
check("场景D: 徽标是「已完成」", "已完成" in blk)

# ---------- E. 其它工单页不能被改坏 ----------
p("")
p("[S5] 场景 E: 抽查其它工单页")
for wid in list(SqlWorkflow.objects.exclude(
        workflow_name__contains="[e9-drill-").values_list("id", flat=True)[:3]):
    code = render(SqlWorkflow.objects.get(id=wid)).status_code
    check("场景E: /detail/%s/ HTTP 200" % wid, code == 200, "status=%s" % code)

# ---------- F. 同步判定零变化 ----------
p("")
p("[S6] 同步判定零变化")
from sql.extensions.ddl_sync.services import sync_trigger as ST
stmts = ST._extract_doris_statements(
    "update accesscard_cardaccount set vehicle_id = 1 where id = 2;")
check("UPDATE 仍然 unsupported (放行矩阵没动)", all(s["supported"] is False for s in stmts))
check("UPDATE 的跳过原因没变",
      all(s["reason"] == "Doris 侧只同步 ADD COLUMN 与 DELETE, 该语句已跳过" for s in stmts))
check("补表名后 kind 仍是 other", all(s["kind"] == "other" for s in stmts))

# ---------- G. 清理 ----------
p("")
p("[S7] 清理演练产物")
wf_ids = list(SqlWorkflow.objects.filter(workflow_name__contains="[e9-drill-")
              .values_list("id", flat=True))
DdlSyncHistory.objects.filter(source_workflow_id__in=wf_ids).delete()
DdlSyncHistory.objects.filter(target_workflow_id__in=wf_ids).delete()
WorkflowAudit.objects.filter(workflow_id__in=wf_ids).delete()
SqlWorkflowContent.objects.filter(workflow_id__in=wf_ids).delete()
SqlWorkflow.objects.filter(id__in=wf_ids).delete()
DdlSyncAuditLog.objects.filter(pair=pair).delete()
DdlSyncPair.objects.filter(name="drill_e9").delete()
ResourceGroup.objects.filter(group_name="e9 drill group %s" % TAG).delete()

check("演练工单已删", not SqlWorkflow.objects.filter(
    workflow_name__contains="[e9-drill-").exists())
check("history 回到基线", DdlSyncHistory.objects.count() == HIST_BEFORE,
      "基线 %d / 现在 %d" % (HIST_BEFORE, DdlSyncHistory.objects.count()))
check("工单数回到基线", SqlWorkflow.objects.count() == WF_BEFORE,
      "基线 %d / 现在 %d" % (WF_BEFORE, SqlWorkflow.objects.count()))

p()
p("=" * 78)
passed = len([c for c in CHECKS if c[1]])
p("通过 %d / %d" % (passed, len(CHECKS)))
if FAILED:
    p("DRILL_FAILED: %s" % FAILED)
    import sys
    sys.exit(2)
p("DRILL_OK —— 跨库同步块只展示真的生成了镜像工单的条目")
