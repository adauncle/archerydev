# -*- coding: utf-8 -*-
"""v0 慢查日志分析与导出 —— 新增 sql.slowquery_analyze / sql.slowquery_export 权限码

CUSTOM-MODIFIED: 慢查日志分析与导出 Phase 1 新增 2 个权限码 @ 2026-12-22 @ mavis
关联设计: docs/designs/2026-12-22_slowquery-analysis-export-design.md §8.1 / §8.3
关联变更: docs/changelogs/2026-12-22_slowquery-phase1-l1-l2-report.md
          docs/changelogs/2026-12-24_slowquery-deploy-110prod.md §3.1

背景（这是一个容易漏的坑）:
    只在 ``sql/models.py`` 的 ``Permission.Meta.permissions`` 里加权限码是**不够**的。
    ``auth_permission`` 里要有对应的行, 前端 ``perms.sql.slowquery_analyze`` 才为真、
    后端 ``permission_required("sql.slowquery_analyze")`` 才不 403。

本迁移做一件事:
    按 ContentType ``sql | permission`` **幂等**补建这 2 个权限码（可回滚）。
    与既有 ``0003~0007`` 的写法一致（都只 RunPython、不动 state）。

★ 为什么只用 RunPython、**不用** AlterModelOptions（2026-12-24 上 110 prod 时踩到）:
    ``sql/migrations/0001_initial.py`` 在二次开发仓库里不是上游原版, 而是 2026-09-17
    为修 lazy reference 写的 **stub**（SeparateDatabaseAndState, 只建 5 个模型 state:
    ResourceGroup / Users / Instance / SqlWorkflow / WorkflowAudit）。

    ⇒ **110 prod 的 sql app 迁移 state 里根本没有 ``permission`` 这个模型**
      （134 dev 运行目录里放的是上游完整版 0001_initial.py, state 里有 33 个模型 ⇒
        同一个迁移文件在 dev 跑得通、在 prod 报
        ``KeyError: ('sql', 'permission')``）。

    ``AlterModelOptions(name="permission")`` 需要 state 里已有该模型 ⇒ prod 必炸。
    而它想达到的效果（让 ``post_migrate`` 建权限码）:
      - ``post_migrate`` 的 ``create_permissions`` 用的是**真实模型**的
        ``_meta.permissions``（不是迁移 state）⇒ models.py 加了就会建;
      - 本迁移的 RunPython 也会**显式幂等**建 ⇒ 双保险, 不依赖 post_migrate 时机。

    ★ 不改成"把 stub 换成上游完整版": 0001 在两台机器的库里都已记录为已应用（不会重跑）,
      但它决定后续迁移算出来的 state ⇒ 换完整版会让已应用的 0002~0007 在新 state 上重算,
      触发 FieldDoesNotExist / "Model already exists" 等一串状态不一致;
      且同一份文件还要在 dev（state 完整）与 prod（state 残缺）**两边都跑得通** ⇒ 走最小改动。

ContentType 用 ``sql | permission``, 与既有 menu_* 权限码保持一致
（admin 后台能搜到、能分配给用户/用户组）。

注: sql app 另有若干项**与本次无关**的既有迁移漂移
    (sqlexportworkflow.group_id/group_name、id 字段、2 个 workflow_type choices、
     以及 stub 0001_initial 造成的 state 缺 28 个模型), 本次不动。
"""
from django.db import migrations

#: 本次新增的权限码 -> 权限名
NEW_PERMS = {
    "slowquery_analyze": "触发慢查日志分析",
    "slowquery_export": "导出慢查分析结果",
}

#: sql.models.Permission.Meta.permissions 里与之配套的两行（保持与 models.py 一致）
#:   ("slowquery_analyze", "触发慢查日志分析"),
#:   ("slowquery_export",  "导出慢查分析结果"),


def create_slowquery_perms(apps, schema_editor):
    """幂等创建 2 个权限码（idempotent）"""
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
            print("  [slowquery_perm] sql.%s created (id=%s)" % (codename, perm.id))
        else:
            print("  [slowquery_perm] sql.%s already exists (id=%s)" % (codename, perm.id))


def reverse_drop_slowquery_perms(apps, schema_editor):
    """回滚: 删掉这 2 个权限码"""
    from django.contrib.auth.models import Permission

    Permission.objects.filter(codename__in=list(NEW_PERMS.keys())).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("sql", "0007_v0_sql_export_view_all_perm"),
    ]

    operations = [
        migrations.RunPython(create_slowquery_perms, reverse_drop_slowquery_perms),
    ]
