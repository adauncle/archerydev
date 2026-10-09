# -*- coding: utf-8 -*-
"""v0 数据导出工单 (DBA-bug 17) SqlExportWorkflow 表 + 相关字段

CUSTOM-MODIFIED: v0 数据导出工单 (DBA-bug 17) @ 2026-10-09 @ mavis
关联: docs/changelogs/2026-10-09_v0-sql-export-workflow.md
业务: 10/9 14:52 阿达叔叔提需求, 业务方填导出 SQL -> 提交工单 -> 审批通过 -> 后台自动导出文件给申请人.
      v0-alpha 阶段: 建表 + WorkflowType 枚举 + sqlexportsubmit_create POST 端点

10/10 改用 RunSQL 兼容 MySQL 5.7 (110 prod):
   老 CreateModel 让 Django 写 instance_id bigint, 但 110 prod MySQL 5.7 sql_instance.id 是 int(11)
   FK 类型不匹配 1215 错. 134 dev MySQL 8.0 兼容 bigint->int FK (auto cast) 所以 134 dev 不报错.
   改用 RunSQL 显式 int(11) 类型, 134 dev 跟 110 prod 都 OK.
   134 dev 已经是老 CreateModel applied 状态, 新 RunSQL 不会跑 (Django 看 0003 已 applied 跳过).
"""
from django.db import migrations


CREATE_SQL = """
CREATE TABLE IF NOT EXISTS `sql_export_workflow` (
  `id` bigint AUTO_INCREMENT NOT NULL PRIMARY KEY,
  `title` varchar(50) NOT NULL,
  `db_name` varchar(64) NOT NULL,
  `sql_content` longtext NOT NULL,
  `export_format` varchar(10) NOT NULL,
  `audit_auth_groups` varchar(255) NOT NULL,
  `status` int NOT NULL,
  `file_path` varchar(500) NOT NULL,
  `file_size` bigint NOT NULL,
  `row_count` int NOT NULL,
  `error_msg` longtext NOT NULL,
  `user_name` varchar(30) NOT NULL,
  `user_display` varchar(50) NOT NULL,
  `audit_user` varchar(30) NOT NULL,
  `create_time` datetime(6) NOT NULL,
  `approved_at` datetime(6) NULL,
  `finished_at` datetime(6) NULL,
  `sys_time` datetime(6) NOT NULL,
  `instance_id` int(11) NOT NULL,
  CONSTRAINT `sql_export_workflow_instance_id_56a017e3_fk_sql_instance_id`
    FOREIGN KEY (`instance_id`) REFERENCES `sql_instance` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
"""

DROP_SQL = "DROP TABLE IF EXISTS `sql_export_workflow`;"


class Migration(migrations.Migration):

    dependencies = [
        ("sql", "0002_v0_gh_ost_smart"),
    ]

    operations = [
        migrations.RunSQL(sql=CREATE_SQL, reverse_sql=DROP_SQL),
    ]
