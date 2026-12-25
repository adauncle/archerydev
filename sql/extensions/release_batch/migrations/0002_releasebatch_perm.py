# -*- coding: utf-8 -*-
"""上线批次 —— 补建 4 个业务权限码（幂等）。

CUSTOM-MODIFIED: 上线批次 Phase 1 新增权限码 @ 2026-12-25 @ mavis
关联设计: docs/designs/2026-12-18_workflow-exec-order-design.md §7
关联变更: docs/changelogs/2026-12-25_workflow-exec-order-phase1.md

背景（与慢查那次同一个坑）:
    只在 ``sql/models.py`` 的 ``Permission.Meta.permissions`` 里加权限码是**不够**的。
    ``auth_permission`` 里要有对应的行, 前端 ``perms.sql.menu_releasebatch`` 才为真、
    后端 ``permission_required("sql.view_releasebatch")`` 才不 403。

★ 为什么这个迁移放在 ``release_batch`` app 而不是 ``sql`` app（2026-12-25 实际踩到的）:
    ``sql`` app 有**既有迁移漂移**（``sqlexportworkflow.group_id`` 等列是 10 月由手工脚本入库的,
    迁移状态里没有记录）⇒ ``makemigrations`` 会顺带给 ``sql`` app 生成
    ``0009_alter_permission_options_sqlexportworkflow_group_id_and_more``。
    这次新增权限码若也放进 ``sql`` app, 迁移文件名/内容就会与那段漂移撞车。

    ⇒ 本迁移放进 ``release_batch`` app（0002）, 依赖钉在既有的 ``sql.0008`` 上,
      **完全不碰 ``sql`` app 的迁移序列** ⇒ 漂移问题原样留给 Phase 4 单独处理。

★ 为什么只用 RunPython、**不用** AlterModelOptions:
    ``sql/migrations/0001_initial.py`` 在二次开发仓库里不是上游原版, 而是 2026-09-17
    为修 lazy reference 写的 **stub**（SeparateDatabaseAndState, 只建 5 个模型 state）。
    ⇒ **110 prod 的 sql app 迁移 state 里根本没有 ``permission`` 这个模型**
      ⇒ ``AlterModelOptions(name="permission")`` 需要 state 里已有该模型 ⇒ prod 必炸
      （``KeyError: ('sql', 'permission')``）。

    ``post_migrate`` 的 ``create_permissions`` 用的是**真实模型**的 ``_meta.permissions``
    （不是迁移 state）⇒ models.py 加了就会建; 本迁移的 RunPython 再**显式幂等**建一次 ⇒ 双保险。

ContentType 用 ``sql | permission``, 与既有 menu_* 权限码保持一致
（admin 后台能搜到、能分配给用户 / 用户组）。
"""

from django.db import migrations

#: 本次新增的权限码 -> 权限名
NEW_PERMS = {
    "menu_releasebatch": "菜单 上线批次",
    "view_releasebatch": "查看上线批次",
    "add_releasebatch": "新建上线批次",
    "change_releasebatch": "调整上线批次",
}

#: sql.models.Permission.Meta.permissions 里与之配套的四行（保持与 models.py 一致）:
#:   ("menu_releasebatch",    "菜单 上线批次"),
#:   ("view_releasebatch",    "查看上线批次"),
#:   ("add_releasebatch",     "新建上线批次"),
#:   ("change_releasebatch",  "调整上线批次"),


def create_release_batch_perms(apps, schema_editor):
    """幂等创建 4 个权限码（idempotent）"""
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
            print("  [release_batch_perm] sql.%s created (id=%s)" % (codename, perm.id))
        else:
            print(
                "  [release_batch_perm] sql.%s already exists (id=%s)"
                % (codename, perm.id)
            )


def reverse_drop_release_batch_perms(apps, schema_editor):
    """回滚: 删掉这 4 个权限码"""
    from django.contrib.auth.models import Permission

    Permission.objects.filter(codename__in=list(NEW_PERMS.keys())).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("release_batch", "0001_initial"),
        ("sql", "0008_v0_slowquery_analyzer_perm"),
    ]

    operations = [
        migrations.RunPython(
            create_release_batch_perms, reverse_drop_release_batch_perms
        ),
    ]
