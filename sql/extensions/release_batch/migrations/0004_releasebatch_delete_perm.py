"""上线批次 Phase 7 —— 幂等创建「删除上线批次」权限码。

CUSTOM-MODIFIED: 2026-12-29 新增 @ mavis
关联设计: docs/designs/2026-12-18_workflow-exec-order-design.md §7
关联变更: docs/changelogs/2026-12-29_release-batch-delete.md §2.4

为什么要有第 5 个权限码（而不是复用 ``change_releasebatch``）:
    删除不可逆, 而且会抹掉批次的全部历史（工单本身与执行历史仍在, 但
    "这几张单曾经是一批、顺序是什么" 没了）。
    能改顺序的人已经能改变上线计划, 但"抹掉历史"是另一类风险
    ⇒ 单独授权, 只给 DBA / 管理员。

★ 沿用 0002 的做法: 只用 RunPython、**不用** AlterModelOptions
  （``sql`` app 的迁移 state 里没有 ``permission`` 模型, AlterModelOptions 会炸）。
★ 本迁移放在 ``release_batch`` app（0004）, **不碰** ``sql`` app 的迁移序列。
★ ``post_migrate`` 的 ``create_permissions`` 用的是**真实模型**的
  ``_meta.permissions`` ⇒ models.py 加了就会建; 本迁移再**显式幂等**建一次 ⇒ 双保险。

上线到 110 prod 后需要额外做一步:
    在 admin 后台给 DBA 所在用户组勾上「删除上线批次」（权限码 ``delete_releasebatch``）。
    没勾 ⇒ 按钮不显示（不是 403）。
"""

from django.db import migrations

#: 本次新增的权限码 -> 权限名
NEW_PERMS = {
    "delete_releasebatch": "删除上线批次",
}

#: sql.models.Permission.Meta.permissions 里与之配套的一行（保持与 models.py 一致）:
#:   ("delete_releasebatch", "删除上线批次"),


def create_release_batch_delete_perm(apps, schema_editor):
    """幂等创建 delete_releasebatch 权限码（idempotent）"""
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
            print(
                "  [release_batch_delete_perm] sql.%s created (id=%s)"
                % (codename, perm.id)
            )
        else:
            print(
                "  [release_batch_delete_perm] sql.%s already exists (id=%s)"
                % (codename, perm.id)
            )


def reverse_drop_release_batch_delete_perm(apps, schema_editor):
    """回滚: 删掉这个权限码"""
    from django.contrib.auth.models import Permission

    Permission.objects.filter(codename__in=list(NEW_PERMS.keys())).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("release_batch", "0003_releasebatchlog_delete_trace"),
        ("sql", "0008_v0_slowquery_analyzer_perm"),
    ]

    operations = [
        migrations.RunPython(
            create_release_batch_delete_perm,
            reverse_drop_release_batch_delete_perm,
        ),
    ]
