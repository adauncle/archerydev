"""只读核对: active / precheck_failed 的 ghost task 分布 (用于判断同类死锁是否真实存在)"""
import json

from django.utils import timezone

from sql.models import SqlWorkflow
from sql.extensions.ddl_gh_ost.models import DdlGhostTask

out = {}
now = timezone.now()
rows = []
for t in DdlGhostTask.objects.filter(
    status__in=("queued", "running", "cut_over", "precheck_failed")
).order_by("id"):
    wf = t.workflow
    rows.append({
        "task_id": t.id,
        "status": t.status,
        "table": t.table_name,
        "wf_id": wf.id if wf else None,
        "wf_status": wf.status if wf else None,
        "created_at": str(t.created_at),
        "started_at": str(t.started_at),
        "ghost_pid": t.ghost_pid,
    })
out["active_or_precheck_failed"] = rows
out["counts"] = {
    s: DdlGhostTask.objects.filter(status=s).count()
    for s in ("queued", "running", "cut_over", "precheck_failed", "success", "failed", "cancelled")
}
# 有 ghost task 但工单还在审核通过态的 -> 这些工单页「立即执行」被挡住
blocked = []
for t in DdlGhostTask.objects.filter(status__in=("queued", "running", "cut_over")):
    wf = t.workflow
    if wf and wf.status in ("workflow_review_pass", "workflow_timingtask"):
        blocked.append({"task_id": t.id, "status": t.status, "wf_id": wf.id,
                        "wf_status": wf.status, "table": t.table_name})
out["blocked_execute_workflows"] = blocked

print("###JSON###")
print(json.dumps(out, ensure_ascii=False, indent=1, default=str))
