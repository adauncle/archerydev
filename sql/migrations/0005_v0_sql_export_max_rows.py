# -*- coding: utf-8 -*-
"""v0.1 (DBA-bug 18) SqlExportWorkflow 加 max_rows 字段

## CUSTOM-MODIFIED: 2026-12-31 换回 ORM 版（原本 10/10 被降级成 RunSQL）@ mavis
## 降级原因: 0003 改成 RunSQL 不建 ModelState ⇒ Django 状态里没有 sqlexportworkflow
##       ⇒ AddField 在 state 里找不到, 报 KeyError ⇒ 当时只能改用 RunSQL 直接 ALTER TABLE
## 换回原因: 0003 已换回 ORM 版 (state 里重新有了 SqlExportWorkflow) ⇒ AddField 可用
## 影响: 本迁移在 134 dev / 110 prod 均已 applied ⇒ 只影响将来的迁移状态, 不重跑、不改库
##       (prod 的 sql_export_workflow.max_rows 列是 10/10 RunSQL 加的, 保持不动)
## 关联: docs/changelogs/2026-12-31_mysql57-fk-baseline-fix.md
"""
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("sql", "0004_v0_sql_export_fix_perm_ct"),
    ]

    operations = [
        migrations.AddField(
            model_name="sqlexportworkflow",
            name="max_rows",
            field=models.IntegerField(
                verbose_name="最大行数 (按用户查询权限)",
                default=10000,
            ),
        ),
    ]
