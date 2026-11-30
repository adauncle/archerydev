"""134 dev 收尾核对: 服务状态 + 演练残留 (只读)"""
import json
import subprocess

from sql.models import SqlWorkflow
from sql.extensions.ddl_gh_ost.models import DdlGhostTask

out = {}
out["services"] = subprocess.run(
    ["systemctl", "is-active", "archery-prod-gunicorn", "archery-prod-qcluster"],
    capture_output=True, text=True,
).stdout.strip().split("\n")

out["test_leftover_wf"] = list(
    SqlWorkflow.objects.filter(workflow_name__startswith="[e2e-precheck-deadlock]")
    .values_list("id", "workflow_name")
)
out["test_leftover_task"] = list(
    DdlGhostTask.objects.filter(table_name="t_precheck_deadlock_e2e")
    .values_list("id", "status")
)
out["total_wf"] = SqlWorkflow.objects.count()
out["total_task"] = DdlGhostTask.objects.count()
out["active_task"] = list(
    DdlGhostTask.objects.filter(status__in=("queued", "running", "cut_over"))
    .values_list("id", "status")
)
out["precheck_failed_task"] = list(
    DdlGhostTask.objects.filter(status="precheck_failed").values_list("id", "status")
)
out["native_pending_wf"] = list(
    SqlWorkflow.objects.filter(native_alter_results__icontains="pending")
    .values_list("id", "native_alter_results")[:10]
)

print("###JSON###")
print(json.dumps(out, ensure_ascii=False, indent=1, default=str))
