"""110 prod 发布前/后基线快照 (只读)

抓: 各类工单/审计总数 + 最新 id + pair 26 的同步历史明细
用法: python scripts/_probe_run.py 110 scripts/_prod_baseline_110.py 300
"""
import json

from sql.models import SqlWorkflow, SqlWorkflowContent
from sql.extensions.ddl_sync.models import DdlSyncHistory, DdlSyncAuditLog, DdlSyncPair

out = {}

out["sql_workflow_total"] = SqlWorkflow.objects.count()
out["sql_workflow_content_total"] = SqlWorkflowContent.objects.count()
out["ddl_sync_history_total"] = DdlSyncHistory.objects.count()
out["ddl_sync_auditlog_total"] = DdlSyncAuditLog.objects.count()
out["ddl_sync_pair_total"] = DdlSyncPair.objects.count()

wf = SqlWorkflow.objects.order_by("-id").first()
out["latest_workflow"] = {"id": wf.id, "status": wf.status,
                           "create_time": str(wf.create_time)} if wf else None

h = DdlSyncHistory.objects.order_by("-id").first()
out["latest_history"] = {"id": h.id, "sync_status": h.sync_status,
                         "created_at": str(h.created_at)} if h else None

# pair 26 (Doris ODS) 与源工单 5226 的同步历史明细
out["pair26_histories"] = []
for h in DdlSyncHistory.objects.filter(pair_id=26).order_by("id"):
    out["pair26_histories"].append({
        "id": h.id,
        "source_workflow_id": h.source_workflow_id,
        "target_workflow_id": h.target_workflow_id,
        "table_name": h.table_name,
        "sync_status": h.sync_status,
        "error_message": (h.error_message or "")[:300],
        "sync_note": (getattr(h, "sync_note", "") or "")[:300],
    })

# 所有 failed 且 error_message 命中旧联动文案格式的行 (回填候选)
out["backfill_candidates"] = []
for h in DdlSyncHistory.objects.filter(sync_status="failed").order_by("id"):
    msg = (h.error_message or "").strip()
    if msg.startswith("镜像工单 #") and "→ DdlSyncHistory 联动切 " in msg:
        out["backfill_candidates"].append({
            "id": h.id,
            "pair_id": h.pair_id,
            "source_workflow_id": h.source_workflow_id,
            "target_workflow_id": h.target_workflow_id,
            "table_name": h.table_name,
            "error_message": msg[:300],
        })

print("###JSON###")
print(json.dumps(out, ensure_ascii=False, separators=(",", ":"), default=str))
