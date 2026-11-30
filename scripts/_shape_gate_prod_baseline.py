import json
from sql.models import SqlWorkflow
from sql.extensions.ddl_gh_ost.models import DdlGhostTask

out = {}
out["workflow_count"] = SqlWorkflow.objects.count()
out["ghost_task_count"] = DdlGhostTask.objects.count()
out["ghost_queued"] = DdlGhostTask.objects.filter(status="queued").count()
out["ghost_active"] = DdlGhostTask.objects.filter(
    status__in=("pending", "precheck_failed", "queued", "running",
                "cut_over", "connecting", "copying")).count()
for name in ("DdlSyncHistory", "DdlSyncAuditLog"):
    try:
        mod = __import__("sql.extensions.ddl_sync.models", fromlist=[name])
        out["count_" + name] = getattr(mod, name).objects.count()
    except Exception as exc:
        out["err_" + name] = str(exc)[:120]
try:
    from sql.models import SqlWorkflowAudit
    out["workflow_audit_count"] = SqlWorkflowAudit.objects.count()
except Exception as exc:
    out["err_audit"] = str(exc)[:120]

w = SqlWorkflow.objects.order_by("-id").first()
out["latest_workflow"] = {"id": w.id, "create_time": str(w.create_time)}
t = DdlGhostTask.objects.order_by("-id").first()
out["latest_task"] = {"id": t.id, "created_at": str(t.created_at),
                      "status": t.status, "finished_at": str(t.finished_at)}
wf = SqlWorkflow.objects.get(pk=5156)
out["wf5156"] = {"status": wf.status,
                 "native": [(i.get("table"), i.get("status"))
                            for i in (wf.native_alter_results or [])]}
print("###JSON###")
print(json.dumps(out, ensure_ascii=False, default=str, indent=1))
