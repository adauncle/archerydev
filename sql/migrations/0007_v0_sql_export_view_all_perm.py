# -*- coding: utf-8 -*-
"""v0.9 (DBA-bug 33) 数据导出工单列表新增 sqlexport_view_all perm

CUSTOM-MODIFIED: v0.9 数据导出工单 (DBA-bug 33) 列表细粒度权限 @ 2026-10-12 @ mavis
关联: docs/changelogs/2026-10-12_v0.9-list-view-perm.md
业务: 10/12 15:36 阿达叔叔反馈数据导出列表用户能看到全量 (dhy 看到 11 条别人的工单),
       需要细粒度管控: 默认只看自己, 想看全量通过权限菜单分配

实战: v0.6 当年跟 SQL workflow 走 4 档, sql_review perm 触发"全看",
       但研发组长 (dhy) 有 sql_review perm, 走 1 档"全看"看到所有工单
       数据导出是敏感操作, 不能让审批人随便看全, 必拆 perm

修法:
1. 新增 Perm: sql.sqlexport_view_all (codename=sqlexport_view_all)
   - admin 后台可分配给审计组 / DBA / 业务总监
   - 跟 menu_sqlexportworkflow 一样的 ContentType (sqlexportworkflow)
2. v0.9 列表/详情/下载 3 档:
   (1) superuser 全看
   (2) 有 sql.sqlexport_view_all perm 全看
   (3) 默认只看自己
3. 铃铛 Audit.todo() 不动 (跨 wf_type 通用, 不影响审批人铃铛通知)
"""
from django.db import migrations


def create_view_all_perm(apps, schema_editor):
    """新增 sql.sqlexport_view_all perm (idempotent)"""
    from django.contrib.auth.models import Permission
    from django.contrib.contenttypes.models import ContentType
    ct, _ = ContentType.objects.get_or_create(
        app_label="sql", model="sqlexportworkflow"
    )
    perm, created = Permission.objects.get_or_create(
        codename="sqlexport_view_all",
        content_type=ct,
        defaults={
            "name": "可以查看所有数据导出工单 (细粒度管控)",
        },
    )
    if created:
        print(f"  [v0.9 create_perm] sql.sqlexport_view_all created (id={perm.id})")
    else:
        print(f"  [v0.9 create_perm] sql.sqlexport_view_all already exists (id={perm.id})")


def reverse_drop_perm(apps, schema_editor):
    """回滚: 删 sql.sqlexport_view_all perm"""
    from django.contrib.auth.models import Permission
    Permission.objects.filter(codename="sqlexport_view_all").delete()


class Migration(migrations.Migration):

    dependencies = [
        ("sql", "0006_v0_sql_export_group"),
    ]

    operations = [
        migrations.RunPython(create_view_all_perm, reverse_drop_perm),
    ]
