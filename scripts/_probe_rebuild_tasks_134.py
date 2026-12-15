# -*- coding: utf-8 -*-
"""134 dev: 查最近创建的 rebuild task + 本次 E2E 的 start 调用是否落库。"""
from sql.extensions.ddl_gh_ost.models import DdlGhostTask

qs = DdlGhostTask.objects.filter(task_type="rebuild").order_by("-id")[:5]
print("### 最近 5 条 rebuild task:")
for t in qs:
    print("    id=%s status=%s table=%s created_by=%s created_at=%s"
          % (t.id, t.status, t.target_table, t.created_by, t.created_at))
    print("        db_name=%s table_name=%s instance=%s progress=%s%% err=%s"
          % (t.db_name, t.table_name, t.instance_id, t.progress_percent,
             (t.error_message or "")[:120]))
