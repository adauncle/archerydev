# -*- coding: utf-8 -*-
"""只读: 导出 3 条生产工单的完整 sql_content, 作为单测的回归锚点原文。"""
from sql.models import SqlWorkflowContent

for wf_id in (4608, 5040, 5111):
    c = SqlWorkflowContent.objects.filter(workflow_id=wf_id).first()
    print("<<<WF%d>>>" % wf_id)
    print(c.sql_content if c else "(none)")
    print("<<<END%d>>>" % wf_id)
