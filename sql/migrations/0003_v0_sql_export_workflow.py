# -*- coding: utf-8 -*-
"""v0 数据导出工单 SqlExportWorkflow 新 model migration.

## CUSTOM-MODIFIED: 2026-12-31 换回 ORM 版（原本 10/10 被降级成 RunSQL）@ mavis
## 降级原因: 10/10 当时 sql app 的迁移基线(sql/0001_initial)是残缺 stub, 主键写成 BigAutoField
##       ⇒ Django 建 instance 外键列会建成 bigint(20), 而 110 prod 的 sql_instance.id 是 int(11)
##       ⇒ MySQL 5.7 拒绝 (1215); 134 dev 是 8.0 兼容 bigint->int 所以不报错
##       ⇒ 当时只能改用 RunSQL 显式建表/加列, 代价是【迁移状态里永远没有 SqlExportWorkflow】
##       ⇒ prod 的 makemigrations 于是想 "Create model SqlExportWorkflow", 而那张表早已存在
##          (prod 90 行 / dev 7 行业务数据) ⇒ 在 prod 跑 migrate 会 Table already exists
## 换回原因: 2026-12-31 把 sql/0001_initial 换成 AutoField 完整基线后, FK 列会建成 int(11),
##       与 prod 实表 sql_instance.id int(11) 一致 ⇒ 5.7 上建库级外键也能过 ⇒ RunSQL 降级不再必要
## 影响: 本迁移在 134 dev / 110 prod 的 django_migrations 里都已记录为 applied
##       ⇒ 只影响【将来的迁移状态】, 不会重跑、不改库、不动 sql_export_workflow 表
## 遗留: 110 prod 的 sql_export_workflow.instance_id 物理类型仍是 bigint(20)
##       (10/9 用 ORM 版建的, 当时基线是 BigAutoField), 与本 state 的 int 不一致
##       ⇒ prod 上禁止跑会 ALTER 这张表的迁移
## 关联: docs/changelogs/2026-12-31_mysql57-fk-baseline-fix.md
##       docs/changelogs/2026-12-31_mysql57-fk-scan.md
"""
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("sql", "0002_v0_gh_ost_smart"),
    ]

    operations = [
        migrations.CreateModel(
            name="SqlExportWorkflow",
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
                ("title", models.CharField(max_length=50, verbose_name="导出工单名称")),
                ("db_name", models.CharField(max_length=64, verbose_name="源数据库")),
                (
                    "sql_content",
                    models.TextField(verbose_name="导出 SQL (SELECT only)"),
                ),
                (
                    "export_format",
                    models.CharField(
                        choices=[("csv", "CSV"), ("xlsx", "XLSX")],
                        default="csv",
                        max_length=10,
                        verbose_name="导出格式",
                    ),
                ),
                (
                    "audit_auth_groups",
                    models.CharField(
                        blank=True,
                        default="",
                        max_length=255,
                        verbose_name="审批权限组列表",
                    ),
                ),
                (
                    "status",
                    models.IntegerField(
                        choices=[
                            (0, "待审核"),
                            (1, "审核中"),
                            (2, "审批通过"),
                            (3, "驳回"),
                            (4, "导出中"),
                            (5, "导出完成"),
                            (6, "导出失败"),
                        ],
                        default=0,
                        verbose_name="工单状态",
                    ),
                ),
                (
                    "file_path",
                    models.CharField(
                        blank=True,
                        default="",
                        max_length=500,
                        verbose_name="导出文件路径",
                    ),
                ),
                (
                    "file_size",
                    models.BigIntegerField(
                        default=0, verbose_name="导出文件大小 (bytes)"
                    ),
                ),
                ("row_count", models.IntegerField(default=0, verbose_name="导出行数")),
                (
                    "error_msg",
                    models.TextField(
                        blank=True, default="", verbose_name="错误信息"
                    ),
                ),
                ("user_name", models.CharField(max_length=30, verbose_name="申请人")),
                (
                    "user_display",
                    models.CharField(
                        blank=True,
                        default="",
                        max_length=50,
                        verbose_name="申请人中文名",
                    ),
                ),
                (
                    "audit_user",
                    models.CharField(
                        blank=True,
                        default="",
                        max_length=30,
                        verbose_name="最后审批人",
                    ),
                ),
                ("create_time", models.DateTimeField(auto_now_add=True, verbose_name="创建时间")),
                ("approved_at", models.DateTimeField(blank=True, null=True, verbose_name="审批通过时间")),
                ("finished_at", models.DateTimeField(blank=True, null=True, verbose_name="完成时间")),
                ("sys_time", models.DateTimeField(auto_now=True, verbose_name="系统时间")),
                (
                    "instance",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        to="sql.instance",
                    ),
                ),
            ],
            options={
                "db_table": "sql_export_workflow",
                "managed": True,
                "verbose_name": "数据导出工单",
                "verbose_name_plural": "数据导出工单",
                "ordering": ["-create_time"],
            },
        ),
    ]
