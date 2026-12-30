# -*- coding: utf-8 -*-
"""v0 慢查日志采集 —— 新增 sql.slowquery_collect 权限码

CUSTOM-MODIFIED: 慢查日志采集手动触发新增权限码 @ 2026-12-30 @ mavis
关联设计: docs/designs/2026-12-30_slowquery-collect-now-design.md §3.2
关联变更: docs/changelogs/2026-12-30_slowquery-collect-now.md

背景（与 0008 同一个坑）:
    只在 ``sql/models.py`` 的 ``Permission.Meta.permissions`` 里加权限码是**不够**的 ——
    ``auth_permission`` 里要有对应的行, 前端 ``perms.sql.slowquery_collect`` 才为真、
    后端 ``permission_required("sql.slowquery_collect")`` 才不 403。

写法与 ``0008_v0_slowquery_analyzer_perm.py`` 保持一致:
    只用 RunPython（**不用** AlterModelOptions）——
    prod 的 sql app 迁移 state 里没有 ``permission`` 这个模型（0001 是 stub），
    AlterModelOptions 在 prod 会 ``KeyError: ('sql', 'permission')``。
    详见 0008 的文件头说明。

★ 权限粒度说明:
    ``slowquery_collect`` 与 ``slowquery_analyze`` **分开**——
    采集会动生产的 MySQL 慢日志开关（封口切割），危险程度比"读慢日志出报告"高一个量级。
"""

from django.db import migrations

#: 本次新增的权限码 -> 权限名
NEW_PERMS = {
    "slowquery_collect": "手动触发慢查日志采集",
}


def create_slowquery_collect_perms(apps, schema_editor):
    """幂等创建权限码（idempotent）"""
    from django.contrib.auth.models import Permission
    from django.contrib.contenttypes.models import ContentType

    ct, _ = ContentType.objects.get_or_create(app_label="sql", model="permission")
    for codename, name in NEW_PERMS.items():
        perm, created = Permission.objects.get_or_create(
            codename=codename,
            content_type=ct,
            defaults={"name": name},
        )
        if created:
            print("  [slowquery_collect_perm] sql.%s created (id=%s)" % (codename, perm.id))
        else:
            print("  [slowquery_collect_perm] sql.%s already exists (id=%s)" % (codename, perm.id))


def reverse_drop_slowquery_collect_perms(apps, schema_editor):
    """回滚: 删掉这批权限码"""
    from django.contrib.auth.models import Permission
    from django.contrib.contenttypes.models import ContentType

    ct, _ = ContentType.objects.get_or_create(app_label="sql", model="permission")
    Permission.objects.filter(content_type=ct, codename__in=list(NEW_PERMS.keys())).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("sql", "0008_v0_slowquery_analyzer_perm"),
    ]

    operations = [
        migrations.RunPython(
            create_slowquery_collect_perms, reverse_drop_slowquery_collect_perms
        ),
    ]
