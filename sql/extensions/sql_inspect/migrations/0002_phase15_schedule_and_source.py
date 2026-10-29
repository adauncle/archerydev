"""Phase 1.5 · 定时巡检与批量体检的字段补齐。

## CUSTOM-MODIFIED: RaccoonX 接入 Archery Phase 1.5 @ 2026-10-29 @ mavis
## 关联 changelog: docs/changelogs/2026-10-29_sql-inspect-phase15-capability-gap-fill.md

新增:
- InspectTask.source        —— manual / batch / schedule, 区分任务来源
- InspectSchedule.q_schedule_name —— 对应的 django-q2 Schedule.name

⚠️ 不加任何唯一约束 (DBA-bug 51 教训)
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("sql_inspect", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="inspecttask",
            name="source",
            field=models.CharField(
                choices=[("manual", "手动"), ("batch", "批量"), ("schedule", "定时")],
                default="manual",
                max_length=16,
                verbose_name="来源",
            ),
        ),
        migrations.AddField(
            model_name="inspectschedule",
            name="q_schedule_name",
            field=models.CharField(
                blank=True,
                default="",
                max_length=128,
                verbose_name="django-q2 任务名",
            ),
        ),
    ]
