# -*- coding: utf-8 -*-
"""v0.2 (DBA-bug 19) SqlExportWorkflow 加 group_id + group_name 字段

CUSTOM-MODIFIED: v0.2 数据导出工单加资源组字段 (走 AuditV2 自动审批流) @ 2026-10-10 @ mavis
关联: docs/changelogs/2026-10-10_v0.2-audit-auditor-v2-integration.md
业务: 10/10 阿达叔叔指出审批组不合理, 应该跟 SQL workflow 一样由后端按 (workflow_type, group_id)
       从 WorkflowAuditSetting 表自动查 audit_auth_groups
       SqlExportWorkflow 必须有 group_id + group_name 字段给 AuditV2.__post_init__ + create_audit 用
       跟 SqlWorkflow / QueryPrivilegesApply / ArchiveConfig 字段一致

10/10 改用 RunSQL 兼容 110 prod MySQL 5.7 (跟 0003/0005 一致)
"""
from django.db import migrations


ADD_SQL = """
ALTER TABLE `sql_export_workflow`
  ADD COLUMN `group_id` int NOT NULL DEFAULT 0 AFTER `instance_id`,
  ADD COLUMN `group_name` varchar(100) NOT NULL DEFAULT '' AFTER `group_id`;
"""

DROP_SQL = """
ALTER TABLE `sql_export_workflow`
  DROP COLUMN `group_name`,
  DROP COLUMN `group_id`;
"""


class Migration(migrations.Migration):

    dependencies = [
        ("sql", "0005_v0_sql_export_max_rows"),
    ]

    operations = [
        migrations.RunSQL(sql=ADD_SQL, reverse_sql=DROP_SQL),
    ]
