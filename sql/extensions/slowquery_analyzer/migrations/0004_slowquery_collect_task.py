# -*- coding: utf-8 -*-
"""慢查日志 —— 采集任务表（手动触发 DB 侧的封口 + 分析）

CUSTOM-MODIFIED: 慢查日志采集手动触发 @ 2026-12-30 @ mavis
关联设计: docs/designs/2026-12-30_slowquery-collect-now-design.md §5.2
关联变更: docs/changelogs/2026-12-30_slowquery-collect-now.md

落点说明:
    与「慢查分析批次」表是**两件事**：
        本表 = 把慢日志**采集**进 Archery（跑 DB 主机的 pt-query-digest 管道）；
        批次表 = 对已入库的慢日志**出分析报告**。
    两段原始输出都留档 —— 采集脚本自带三重对账（事件数 / 指纹落库数 / pipeline 错误），
    出问题时原始输出是唯一的现场。
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("slowquery_analyzer", "0003_export_log"),
    ]

    operations = [
        migrations.CreateModel(
            name="SlowQueryCollectTask",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "status",
                    models.CharField(
                        choices=[
                            ("running", "执行中"),
                            ("success", "成功"),
                            ("failed", "失败"),
                        ],
                        default="running",
                        max_length=20,
                        verbose_name="状态",
                    ),
                ),
                (
                    "host",
                    models.CharField(
                        blank=True, default="", max_length=100, verbose_name="执行目标主机"
                    ),
                ),
                (
                    "cut_output",
                    models.TextField(blank=True, default="", verbose_name="封口脚本输出"),
                ),
                (
                    "analyze_output",
                    models.TextField(blank=True, default="", verbose_name="分析脚本输出"),
                ),
                (
                    "files_analyzed",
                    models.IntegerField(default=0, verbose_name="本次分析的归档数"),
                ),
                (
                    "fingerprints",
                    models.IntegerField(default=0, verbose_name="本次入库的指纹数"),
                ),
                (
                    "events",
                    models.IntegerField(default=0, verbose_name="本次解析的事件数"),
                ),
                (
                    "skipped",
                    models.IntegerField(default=0, verbose_name="已处理跳过的归档数"),
                ),
                (
                    "failed_files",
                    models.IntegerField(default=0, verbose_name="失败的归档数"),
                ),
                (
                    "degraded",
                    models.IntegerField(default=0, verbose_name="降级（截断）写入的归档数"),
                ),
                (
                    "created_by",
                    models.CharField(blank=True, default="", max_length=100, verbose_name="触发人"),
                ),
                (
                    "created_by_display",
                    models.CharField(
                        blank=True, default="", max_length=100, verbose_name="触发人显示名"
                    ),
                ),
                ("create_time", models.DateTimeField(auto_now_add=True, verbose_name="创建时间")),
                (
                    "finish_time",
                    models.DateTimeField(blank=True, null=True, verbose_name="完成时间"),
                ),
                (
                    "error_message",
                    models.TextField(blank=True, default="", verbose_name="失败原因"),
                ),
            ],
            options={
                "verbose_name": "慢查采集任务",
                "verbose_name_plural": "慢查采集任务",
                "db_table": "slowquery_collect_task",
                "ordering": ("-create_time",),
            },
        ),
    ]
