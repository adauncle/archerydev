# -*- coding: utf-8 -*-
"""Phase 4 —— 批次表新增 export_log（导出留痕）

CUSTOM-MODIFIED: 慢查分析 Phase 4 导出留痕 @ 2026-12-24 @ mavis
关联设计: docs/designs/2026-12-22_slowquery-analysis-export-design.md §7.3
关联变更: docs/changelogs/2026-12-24_slowquery-phase4-export.md

落点说明:
    留痕**逐次追加**在批次上（同一个批次可导出多次），
    字段是 JSONField（default=list）⇒ 老批次读出来是 []，不需要回填。
    ★ 留痕**不含 SQL 原文**，只有文件名与计数。
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("slowquery_analyzer", "0002_explain_plan"),
    ]

    operations = [
        migrations.AddField(
            model_name="slowqueryanalysisbatch",
            name="export_log",
            field=models.JSONField(blank=True, default=list, verbose_name="导出留痕"),
        ),
    ]
