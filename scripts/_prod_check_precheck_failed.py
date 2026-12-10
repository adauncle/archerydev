"""110 prod 只读核对: precheck_failed task #80 对应的工单状态 (修复前后对比用)"""
import json

from sql.models import SqlWorkflow
from sql.extensions.ddl_gh_ost.models import DdlGhostTask

out = {}
for t in DdlGhostTask.objects.filter(status="precheck_failed"):
    wf = t.workflow
    out.setdefault("precheck_failed", []).append({
        "task_id": t.id, "created_at": str(t.created_at),
        "db": t.db_name, "table": t.table_name,
        "precheck_passed": t.precheck_passed,
        "error_message": (t.error_message or "")[:200],
        "failed_checks": [
            {"name": c.get("name"), "message": (c.get("message") or "")[:120]}
            for c in ((t.precheck_report or {}).get("checks") or [])
            if not c.get("passed")
        ],
        "wf_id": wf.id if wf else None,
        "wf_status": wf.status if wf else None,
        "wf_name": wf.workflow_name if wf else None,
        "wf_engineer": wf.engineer if wf else None,
        "wf_group": wf.group_name if wf else None,
    })

out["all_status_dist"] = {
    s: DdlGhostTask.objects.filter(status=s).count()
    for s in ("queued", "running", "cut_over", "precheck_failed", "success", "failed", "cancelled")
}
print("###JSON###")
print(json.dumps(out, ensure_ascii=False, indent=1, default=str))
