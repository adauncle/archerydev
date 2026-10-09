# -*- coding: utf-8 -*-
"""v0.1 (DBA-bug 18) SqlExportWorkflow 加 max_rows 字段

CUSTOM-MODIFIED: v0.1 数据导出工单新增最大行数字段 @ 2026-10-09 @ mavis
关联: docs/changelogs/2026-10-09_v0-sql-export-v0.1-query-export-button.md
业务: 10/9 18:25 阿达叔叔拍板按用户查询权限申请返回行数 (从 SQL 查询页 limit 继承)
       v0-beta 走 SysConfig.max_export_rows 全局配置, v0.1 改用每工单 max_rows 字段
       do_sql_export 用这个值给 SQL 加 LIMIT N 截断
       默认 10000 兜底 (历史数据迁移用)

10/10 改用 RunSQL 兼容 0003 改版:
   0003 改成 RunSQL 不 CreateModel, Django state 不知道 sqlexportworkflow model
   AddField 在 state 找不到, 报 KeyError. 改 RunSQL 直接 ALTER TABLE OK.
"""
from django.db import migrations


ADD_SQL = "ALTER TABLE `sql_export_workflow` ADD COLUMN `max_rows` int NOT NULL DEFAULT 10000;"
DROP_SQL = "ALTER TABLE `sql_export_workflow` DROP COLUMN `max_rows`;"


class Migration(migrations.Migration):

    dependencies = [
        ("sql", "0004_v0_sql_export_fix_perm_ct"),
    ]

    operations = [
        migrations.RunSQL(sql=ADD_SQL, reverse_sql=DROP_SQL),
    ]
