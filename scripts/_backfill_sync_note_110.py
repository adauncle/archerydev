"""110 prod 一次性回填: 把 DdlSyncHistory 的「联动说明」搬进 sync_note, error_message 改写真实原因

背景: docs/changelogs/2026-12-10_ddl-sync-error-message-real-reason.md
      修复前写入的 error_message 装的是「联动动作说明」, 不是失败原因。
      历史行 (如生产 #5233 对应的 #452/#453/#454) 需要一次性改正。

用法 (110 prod, **需产品负责人当轮明确授权**):
    python scripts/_probe_run.py 110 scripts/_backfill_sync_note_110.py 600

纪律:
- **幂等**: 只处理 sync_note 为空 且 error_message 命中旧文案格式的行
- **不删任何行**: 只 UPDATE
- **先 dry-run**: 加 --dry-run 参数只统计不落库 (改脚本里的 DRY_RUN 常量)
"""
import json

from django.db import transaction

from sql.models import SqlWorkflowContent
from sql.extensions.ddl_sync.models import DdlSyncHistory
from sql.extensions.ddl_sync.services.sync_trigger import (
    _extract_target_failure_reason,
)

DRY_RUN = False  # 先跑 True 看清楚要改什么, 再改 False 落库

# 旧文案格式: "镜像工单 #<id> status=<status> → DdlSyncHistory 联动切 <status2>"
OLD_PREFIX = "镜像工单 #"
OLD_SUFFIX = "→ DdlSyncHistory 联动切 "

out = {"dry_run": DRY_RUN}
rows = DdlSyncHistory.objects.filter(
    sync_status__in=("failed", "skipped"),
).exclude(sync_note="").count() if False else None

candidates = []
for h in DdlSyncHistory.objects.filter(sync_status="failed").order_by("id"):
    msg = (h.error_message or "").strip()
    if not msg:
        continue
    if not (msg.startswith(OLD_PREFIX) and OLD_SUFFIX in msg):
        continue
    if h.sync_note:
        continue  # 已经回填过
    candidates.append(h)

out["candidate_count"] = len(candidates)
out["candidates"] = [
    {
        "id": h.id,
        "pair_id": h.pair_id,
        "source_workflow_id": h.source_workflow_id,
        "target_workflow_id": h.target_workflow_id,
        "table_name": h.table_name,
        "old_error_message": (h.error_message or "")[:200],
    }
    for h in candidates
]

if not DRY_RUN:
    changed = []
    with transaction.atomic():
        for h in candidates:
            reason = ""
            if h.target_workflow_id:
                mirror = h.target_workflow
                reason = _extract_target_failure_reason(mirror)
            old_msg = h.error_message or ""
            h.error_message = reason or old_msg
            h.sync_note = old_msg
            h.save(update_fields=["error_message", "sync_note"])
            changed.append({
                "id": h.id,
                "new_error_message": (h.error_message or "")[:200],
                "new_sync_note": (h.sync_note or "")[:200],
            })
    out["changed"] = changed
else:
    out["changed"] = []

# 复核
out["after"] = {
    "failed_rows_with_sync_note": DdlSyncHistory.objects.filter(
        sync_status="failed").exclude(sync_note="").count(),
    "total": DdlSyncHistory.objects.count(),
}

print("###JSON###")
print(json.dumps(out, ensure_ascii=False, separators=(",", ":"), default=str))
