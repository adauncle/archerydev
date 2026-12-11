# -*- coding: utf-8 -*-
"""110 prod: DdlSyncHistory 新增行的 created_at / target_workflow 来源确认"""
from sql.extensions.ddl_sync.models import DdlSyncHistory as H

for r in H.objects.order_by("-id")[:12]:
    print(
        "  id=%s created_at=%s target_wf=%s source_wf=%s table=%s status=%s"
        % (
            r.id,
            r.created_at,
            r.target_workflow,
            r.source_workflow,
            r.table_name,
            r.sync_status,
        )
    )
print("--- 今日(12-11)新增 ---")
print("  count =", H.objects.filter(created_at__date="2026-12-11").count())
print("--- 12-10 新增 ---")
print("  count =", H.objects.filter(created_at__date="2026-12-10").count())
