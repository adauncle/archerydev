"""110 prod 一次性回填: 把 DdlSyncHistory 的「联动说明」搬进 sync_note, error_message 改写真实原因

背景: docs/changelogs/2026-12-10_ddl-sync-error-message-real-reason.md
      修复前写入的 error_message 装的是「联动动作说明」, 不是失败原因。

用法 (110 prod, 产品负责人 2026-12-10 当轮授权):
    python scripts/_probe_run.py 110 scripts/_backfill_sync_note_110.py 600

纪律:
- **幂等**: 只处理 sync_note 为空 且 error_message 命中旧文案格式的行
- **只 UPDATE**: 不 INSERT / 不 DELETE 任何行
- **可回滚**: 改之前把原值完整打出来 (old_error_message), 出问题能照着改回去
"""
import json

from django.db import transaction

from sql.extensions.ddl_sync.models import DdlSyncHistory
from sql.extensions.ddl_sync.services.sync_trigger import _extract_target_failure_reason

DRY_RUN = False  # 改成 False 才真正落库

OLD_PREFIX = "镜像工单 #"
OLD_SUFFIX = "→ DdlSyncHistory 联动切 "

out = {"dry_run": DRY_RUN}

candidates = []
for h in DdlSyncHistory.objects.filter(sync_status="failed").order_by("id"):
    msg = (h.error_message or "").strip()
    if not msg:
        continue
    if not (msg.startswith(OLD_PREFIX) and OLD_SUFFIX in msg):
        continue
    if h.sync_note:
        continue  # 已回填过
    candidates.append(h)

out["candidate_count"] = len(candidates)
out["total_before"] = DdlSyncHistory.objects.count()

plan = []
for h in candidates:
    reason = ""
    if h.target_workflow_id:
        reason = _extract_target_failure_reason(h.target_workflow)
    plan.append({
        "id": h.id,
        "pair_id": h.pair_id,
        "source_workflow_id": h.source_workflow_id,
        "target_workflow_id": h.target_workflow_id,
        "table_name": h.table_name,
        "old_error_message": (h.error_message or "")[:300],
        "new_error_message": reason[:300],
        "new_sync_note": (h.error_message or "")[:300],
    })
out["plan"] = plan

if DRY_RUN:
    out["changed"] = []
else:
    changed = []
    with transaction.atomic():
        for h in candidates:
            reason = ""
            if h.target_workflow_id:
                reason = _extract_target_failure_reason(h.target_workflow)
            old_msg = h.error_message or ""
            h.error_message = reason or old_msg
            h.sync_note = old_msg
            h.save(update_fields=["error_message", "sync_note"])
            changed.append({
                "id": h.id,
                "new_error_message": (h.error_message or "")[:300],
                "new_sync_note": (h.sync_note or "")[:300],
            })
    out["changed"] = changed

out["total_after"] = DdlSyncHistory.objects.count()

print("###JSON###")
print(json.dumps(out, ensure_ascii=False, separators=(",", ":"), default=str))
