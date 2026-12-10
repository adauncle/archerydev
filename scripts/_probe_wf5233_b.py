"""110 prod 只读诊断 (补充): 源工单 SQL + Doris 侧语句分类判定 + 转换结果"""
import json

from sql.models import SqlWorkflow, SqlWorkflowContent
from sql.extensions.ddl_sync.models import DdlSyncHistory
from sql.extensions.ddl_sync.services import sync_trigger as st

out = {}

for wid in (5226, 5233):
    wf = SqlWorkflow.objects.filter(pk=wid).first()
    if not wf:
        out["wf_%s" % wid] = "NOT FOUND"
        continue
    info = {
        "id": wf.id, "name": wf.workflow_name, "status": wf.status,
        "instance": wf.instance.instance_name if wf.instance else None,
        "db_name": wf.db_name, "engineer": wf.engineer,
        "create_time": str(wf.create_time), "finish_time": str(wf.finish_time),
    }
    c = SqlWorkflowContent.objects.filter(workflow=wf).first()
    if c:
        info["sql_content"] = c.sql_content
        info["execute_result"] = (c.execute_result or "")[:1500]
    out["wf_%s" % wid] = info

# Doris 侧对该源 SQL 的分类判定 + 转换结果
src = out.get("wf_5226", {})
sql_content = src.get("sql_content", "") if isinstance(src, dict) else ""
out["classify"] = st._extract_doris_statements(sql_content)

target_table = "ods_agcy_agency_commission_detail_new_df"
for item in out["classify"]:
    if item.get("kind") == "add_column" and item.get("supported"):
        sql, note = st._to_doris_add_column(item["coldef"], target_table)
        out["to_doris_add_column"] = {"sql": sql, "note": note,
                                       "coldef": item["coldef"]}

# 同步历史里与 pair 相关的行
out["histories"] = []
for h in DdlSyncHistory.objects.filter(
        source_workflow_id=5226).order_by("id"):
    out["histories"].append({
        "id": h.id, "pair_id": getattr(h, "pair_id", None),
        "source_workflow_id": getattr(h, "source_workflow_id", None),
        "target_workflow_id": getattr(h, "target_workflow_id", None),
        "sync_status": h.sync_status,
        "error_message": (h.error_message or "")[:500],
    })

print("###JSON###")
print(json.dumps(out, ensure_ascii=False, indent=1, default=str))
