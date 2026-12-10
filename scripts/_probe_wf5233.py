"""110 prod 只读诊断: 镜像工单 #5233 失败的真实原因 + 联动状态"""
import json

from sql.models import SqlWorkflow, SqlWorkflowContent
from sql.extensions.ddl_sync.models import DdlSyncHistory, DdlSyncAuditLog

out = {}
wf = SqlWorkflow.objects.get(pk=5233)
out["wf"] = {
    "id": wf.id, "name": wf.workflow_name, "status": wf.status,
    "engineer": wf.engineer, "group": wf.group_name,
    "instance": wf.instance.instance_name if wf.instance else None,
    "instance_type": wf.instance.type if wf.instance else None,
    "db_name": wf.db_name, "syntax_type": wf.syntax_type,
    "create_time": str(wf.create_time), "finish_time": str(wf.finish_time),
}
try:
    content = SqlWorkflowContent.objects.get(workflow=wf)
    out["sql"] = content.sql_content
    out["execute_result"] = (content.execute_result or "")[:3000]
except Exception as exc:
    out["sql_err"] = str(exc)[:200]

# 关联的 DdlSyncHistory
out["sync_histories"] = []
for h in DdlSyncHistory.objects.all().order_by("-id")[:8]:
    out["sync_histories"].append({
        "id": h.id,
        "source_workflow_id": getattr(h, "source_workflow_id", None),
        "target_workflow_id": getattr(h, "target_workflow_id", None),
        "sync_status": h.sync_status,
        "error_message": (h.error_message or "")[:400],
        "created_at": str(getattr(h, "created_at", None)),
        "finished_at": str(getattr(h, "finished_at", None)),
        "pair_id": getattr(h, "pair_id", None),
    })

# 源工单 (Doris 路由: 源是 MySQL 工单, 目标是 Doris 镜像工单)
src_ids = [h.source_workflow_id for h in DdlSyncHistory.objects.filter(
    target_workflow_id=5233)] if DdlSyncHistory.objects.filter(
        target_workflow_id=5233).exists() else []
out["related_source_workflows"] = []
for sid in set([x for x in src_ids if x]):
    w = SqlWorkflow.objects.filter(pk=sid).first()
    if w:
        out["related_source_workflows"].append({
            "id": w.id, "name": w.workflow_name, "status": w.status,
            "instance": w.instance.instance_name if w.instance else None,
            "db_name": w.db_name, "engineer": w.engineer,
            "finish_time": str(w.finish_time),
        })

out["sync_audit_tail"] = []
for a in DdlSyncAuditLog.objects.all().order_by("-id")[:10]:
    out["sync_audit_tail"].append({
        "id": a.id, "action": getattr(a, "action", None),
        "detail": str(getattr(a, "detail", ""))[:200],
        "created_at": str(getattr(a, "created_at", None)),
    })

print("###JSON###")
print(json.dumps(out, ensure_ascii=False, indent=1, default=str))
