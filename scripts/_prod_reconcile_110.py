"""110 prod 发布后终局对账 (只读)

- 补数工单只有 1 个 (没重复提)
- 各类总数对比部署前基线
- pair 26 的同步历史终态
"""
import json

from sql.models import SqlWorkflow, SqlWorkflowContent
from sql.extensions.ddl_sync.models import DdlSyncHistory, DdlSyncAuditLog, DdlSyncPair

out = {}

name = "[补数] wf#5226 跨库同步补齐 Doris 侧 12 个新列"
wfs = SqlWorkflow.objects.filter(workflow_name=name)
out["backfill_workflow_count"] = wfs.count()
out["backfill_workflow_ids"] = list(wfs.values_list("id", flat=True))

out["sql_workflow_total"] = SqlWorkflow.objects.count()
out["sql_workflow_content_total"] = SqlWorkflowContent.objects.count()
out["ddl_sync_history_total"] = DdlSyncHistory.objects.count()
out["ddl_sync_auditlog_total"] = DdlSyncAuditLog.objects.count()
out["ddl_sync_pair_total"] = DdlSyncPair.objects.count()

wf = SqlWorkflow.objects.order_by("-id").first()
out["latest_workflow"] = {"id": wf.id, "status": wf.status,
                           "name": wf.workflow_name,
                           "create_time": str(wf.create_time)} if wf else None

out["pair26_failed_rows"] = [
    {"id": h.id, "table_name": h.table_name, "sync_status": h.sync_status,
     "error_message": (h.error_message or "")[:160],
     "sync_note": (h.sync_note or "")[:160]}
    for h in DdlSyncHistory.objects.filter(pair_id=26, sync_status="failed").order_by("id")
]

out["remaining_old_style_failed_rows"] = [
    h.id for h in DdlSyncHistory.objects.filter(sync_status="failed")
    if (h.error_message or "").startswith("镜像工单 #")
    and not h.sync_note
]

print("###JSON###")
print(json.dumps(out, ensure_ascii=False, separators=(",", ":"), default=str))
