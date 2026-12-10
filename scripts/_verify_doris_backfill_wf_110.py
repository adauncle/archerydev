"""110 prod: 核验 Doris 补数工单 #5238 (只读)"""
import json

from django.test.utils import setup_test_environment

from sql.models import SqlWorkflow, SqlWorkflowContent, WorkflowAudit, Users
from sql.extensions.ddl_sync.models import DdlSyncHistory

setup_test_environment()

out = {}
results = []


def check(name, ok, detail=""):
    results.append({"name": name, "ok": bool(ok), "detail": str(detail)[:400]})
    print("### %s %s :: %s" % ("PASS" if ok else "FAIL", name, str(detail)[:250]))


wf = SqlWorkflow.objects.get(pk=5238)
content = SqlWorkflowContent.objects.get(workflow=wf)

out["workflow"] = {
    "id": wf.id, "name": wf.workflow_name, "status": wf.status,
    "group_id": wf.group_id, "group_name": wf.group_name,
    "engineer": wf.engineer, "engineer_display": wf.engineer_display,
    "syntax_type": wf.syntax_type, "is_backup": wf.is_backup,
    "enable_gh_ost": wf.enable_gh_ost,
    "instance": wf.instance.instance_name, "instance_type": wf.instance.type,
    "db_name": wf.db_name,
    "audit_auth_groups": wf.audit_auth_groups,
    "create_time": str(wf.create_time),
}

check("W1 状态 = workflow_manreviewing (等 DBA 审核)",
      wf.status == "workflow_manreviewing", wf.status)
check("W2 目标实例 = prod for doris (type=master)",
      wf.instance.instance_name == "prod for doris" and wf.instance.type == "master",
      "%s / %s" % (wf.instance.instance_name, wf.instance.type))
check("W3 目标库 = ods", wf.db_name == "ods", wf.db_name)
check("W4 审批组 = prod core for Doris (25)",
      wf.group_id == 25 and wf.group_name == "prod core for Doris",
      "%s / %s" % (wf.group_id, wf.group_name))
check("W5 syntax_type=1 (DDL) 且 enable_gh_ost=False (Doris 禁用 gh-ost)",
      wf.syntax_type == 1 and not wf.enable_gh_ost,
      "syntax=%s gh_ost=%s" % (wf.syntax_type, wf.enable_gh_ost))

sql = content.sql_content or ""
check("W6 SQL 里有 3 条 ALTER", sql.upper().count("ALTER TABLE") == 3,
      sql.upper().count("ALTER TABLE"))
for t in ("ods_agcy_agency_commission_detail_new_df",
          "ods_agcy_agency_reward_detail_new_df",
          "ods_agcy_agency_advance_commission_df"):
    check("W7 SQL 覆盖目标表 %s" % t, ("`%s`" % t) in sql)
check("W8 SQL 里**不含** MODIFY (Doris 同步不了 NOT NULL)",
      "MODIFY" not in sql.upper(), "MODIFY" in sql.upper())
check("W9 SQL 里**不含** ADD INDEX (Doris 建的是 inverted index)",
      "ADD INDEX" not in sql.upper(), "ADD INDEX" in sql.upper())
n_cols = sql.upper().count("ADD COLUMN")
check("W10 SQL 里有 12 个 ADD COLUMN", n_cols == 12, n_cols)

audits = list(WorkflowAudit.objects.filter(workflow_id=wf.id))
out["audits"] = [
    {"group_id": a.group_id, "group_name": a.group_name,
     "audit_auth_groups": a.audit_auth_groups,
     "current_audit": a.current_audit, "next_audit": a.next_audit,
     "current_status": a.current_status, "workflow_type": a.workflow_type}
    for a in audits
]
check("W11 审批流已生成 (%d 个节点)" % len(audits), len(audits) >= 1,
      [a.audit_auth_groups for a in audits])

# 详情页能打开
try:
    from django.test import Client
    su = Users.objects.filter(is_superuser=True).order_by("id").first()
    c = Client()
    c.force_login(su)
    r = c.get("/detail/5238/")
    html = r.content.decode("utf-8", errors="replace")
    check("W12 /detail/5238/ HTTP 200", r.status_code == 200, r.status_code)
    check("W13 页面显示工单名", "补齐 Doris 侧 12 个新列" in html)
    check("W14 页面显示实例/库", "prod for doris" in html and "ods" in html)
except Exception as exc:
    import traceback
    check("W12 详情页渲染异常", False, traceback.format_exc()[:300])

# 补数工单**没有**生成 DdlSyncHistory (它不是跨库同步触发的)
check("W15 补数工单没生成跨库同步审计行 (预期 0)",
      DdlSyncHistory.objects.filter(target_workflow_id=5238).count() == 0,
      DdlSyncHistory.objects.filter(target_workflow_id=5238).count())

print("###JSON###")
print(json.dumps({
    "passed": sum(1 for r in results if r["ok"]),
    "total": len(results),
    "results": results,
}, ensure_ascii=False, separators=(",", ":"), default=str))
