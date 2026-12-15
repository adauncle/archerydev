# -*- coding: utf-8 -*-
"""110 prod: 只读拉 wf#5218 当前 SQL + 镜像工单 #5275 现状 (零写库)。"""
import re

from sql.extensions.ddl_sync.models import DdlSyncHistory
from sql.models import SqlWorkflow, SqlWorkflowContent

for wf_id, tag in ((5218, "源工单"), (5275, "镜像工单")):
    print("=========== %s #%s ===========" % (tag, wf_id))
    try:
        wf = SqlWorkflow.objects.get(id=wf_id)
        print("### name=%s status=%s instance=%s db=%s"
              % (wf.workflow_name, wf.status, wf.instance_id, wf.db_name))
    except Exception as exc:  # noqa: BLE001
        print("### 取 workflow 失败: %s" % exc)
        continue
    try:
        text = SqlWorkflowContent.objects.get(workflow_id=wf_id).sql_content or ""
    except Exception as exc:  # noqa: BLE001
        print("### 取 SQL 失败: %s" % exc)
        continue
    stmts = [s.strip() for s in re.split(r";\s*\n|\n\s*\n", text) if s.strip()]
    for i, s in enumerate(stmts, 1):
        print("--- 语句 %d ---" % i)
        print(s)

print("=========== DdlSyncHistory 最近 5 条 ===========")
for h in DdlSyncHistory.objects.order_by("-id")[:5]:
    print("--- id=%s src=%s tgt=%s table=%s created=%s"
          % (h.id, getattr(h, "source_workflow_id", "?"),
             getattr(h, "target_workflow_id", "?"), getattr(h, "table_name", "?"),
             h.created_at))
    for attr in ("detail", "reason", "transformed_ddl_text"):
        v = getattr(h, attr, None)
        if v:
            print("    %s = %s" % (attr, str(v)[:400]))
