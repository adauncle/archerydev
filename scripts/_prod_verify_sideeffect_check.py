"""110 prod 只读核对: 部署窗口内新增工单归属 (确认演练数据零残留)"""
import json

from sql.models import SqlWorkflow
from sql.extensions.ddl_gh_ost.models import DdlGhostTask

out = {}
out["latest_workflows"] = [
    {"id": w.id, "name": w.workflow_name, "engineer": w.engineer,
     "status": w.status, "create_time": str(w.create_time)}
    for w in SqlWorkflow.objects.order_by("-id")[:8]
]
out["pdv_leftover_wf"] = list(
    SqlWorkflow.objects.filter(workflow_name__startswith="pdv").values_list("id", "workflow_name")
)
out["pdv_leftover_task"] = list(
    DdlGhostTask.objects.filter(table_name__contains="prod_verify").values_list("id", "status")
)
out["ghost_task_total"] = DdlGhostTask.objects.count()
out["ghost_status_dist"] = {
    s: DdlGhostTask.objects.filter(status=s).count()
    for s in ("queued", "running", "cut_over", "precheck_failed", "success", "failed", "cancelled")
}
out["wf5156_native_status"] = [
    (i.get("table"), i.get("status"))
    for i in (SqlWorkflow.objects.get(pk=5156).native_alter_results or [])
]

print("###JSON###")
print(json.dumps(out, ensure_ascii=False, default=str, indent=1))
