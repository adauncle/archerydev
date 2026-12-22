# -*- coding: utf-8 -*-
"""v0 慢查日志分析与导出 —— 新增 sql.slowquery_analyze / sql.slowquery_export 权限码

CUSTOM-MODIFIED: 慢查日志分析与导出 Phase 1 新增 2 个权限码 @ 2026-12-22 @ mavis
关联设计: docs/designs/2026-12-22_slowquery-analysis-export-design.md §8.1 / §8.3
关联变更: docs/changelogs/2026-12-22_slowquery-phase1-l1-l2-report.md

背景（这是一个容易漏的坑）:
    只在 ``sql/models.py`` 的 ``Permission.Meta.permissions`` 里加权限码是**不够**的。
    Django 的 ``post_migrate -> create_permissions`` 读的是**迁移状态里的模型**
    （``django_migrations`` 记录的那份），不是 models.py 的当前代码。
    所以只要没补迁移，``auth_permission`` 里就不会有新权限码，
    表现为: 前端 ``perms.sql.slowquery_analyze`` 恒假（按钮不显示），
            后端 ``permission_required("sql.slowquery_analyze")`` 恒 403。

    本迁移做两件事:
    1) AlterModelOptions: 把迁移状态里 permission 的 options 同步成 models.py 的现状
       （含本次新增的 2 个权限码）—— 之后 post_migrate 会自动创建 auth_permission 行；
    2) RunPython: 幂等地显式补建这 2 行（不依赖 post_migrate 的执行时机），可回滚。

    ContentType 用 ``sql | permission``，与既有 menu_* 权限码保持一致
    （admin 后台能搜到、能分配给用户/用户组）。

    注: sql app 另有 4 项**与本次无关**的既有迁移漂移
        (sqlexportworkflow.group_id/group_name、id 字段、2 个 workflow_type choices)，
        本次不动 —— 所以这里没有用整体 makemigrations 生成。
"""
from django.db import migrations

#: 本次新增的权限码 -> 权限名
NEW_PERMS = {
    "slowquery_analyze": "触发慢查日志分析",
    "slowquery_export": "导出慢查分析结果",
}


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
        migrations.AlterModelOptions(
            name="permission",
            options={
                "managed": True,
                "permissions": (
        ('menu_dashboard', '菜单 Dashboard'),
        ('menu_sqlcheck', '菜单 SQL审核'),
        ('menu_sqlworkflow', '菜单 SQL上线'),
        ('menu_sqlanalyze', '菜单 SQL分析'),
        ('menu_query', '菜单 SQL查询'),
        ('menu_sqlquery', '菜单 在线查询'),
        ('menu_queryapplylist', '菜单 权限管理'),
        ('menu_sqloptimize', '菜单 SQL优化'),
        ('menu_sqladvisor', '菜单 优化工具'),
        ('menu_slowquery', '菜单 慢查日志'),
        ('menu_instance', '菜单 实例管理'),
        ('menu_instance_list', '菜单 实例列表'),
        ('menu_dbdiagnostic', '菜单 会话管理'),
        ('menu_database', '菜单 数据库管理'),
        ('menu_instance_account', '菜单 实例账号管理'),
        ('menu_param', '菜单 参数配置'),
        ('menu_param_compare', '菜单 参数对比'),
        ('menu_data_dictionary', '菜单 数据字典'),
        ('menu_tools', '菜单 工具插件'),
        ('menu_archive', '菜单 数据归档'),
        ('menu_my2sql', '菜单 My2SQL'),
        ('menu_schemasync', '菜单 SchemaSync'),
        ('menu_system', '菜单 系统管理'),
        ('menu_document', '菜单 相关文档'),
        ('menu_openapi', '菜单 OpenAPI'),
        ('sql_submit', '提交SQL上线工单'),
        ('sql_review', '审核SQL上线工单'),
        ('sql_execute_for_resource_group', '执行SQL上线工单(资源组粒度)'),
        ('sql_execute', '执行SQL上线工单(仅自己提交的)'),
        ('sql_analyze', '执行SQL分析'),
        ('optimize_sqladvisor', '执行SQLAdvisor'),
        ('optimize_sqltuning', '执行SQLTuning'),
        ('optimize_soar', '执行SOAR'),
        ('query_applypriv', '申请查询权限'),
        ('query_mgtpriv', '管理查询权限'),
        ('query_review', '审核查询权限'),
        ('query_submit', '提交SQL查询'),
        ('query_all_instances', '可查询所有实例'),
        ('query_resource_group_instance', '可查询所在资源组内的所有实例'),
        ('process_view', '查看会话'),
        ('process_kill', '终止会话'),
        ('tablespace_view', '查看表空间'),
        ('trx_view', '查看事务信息'),
        ('trxandlocks_view', '查看锁信息'),
        ('instance_account_manage', '管理实例账号'),
        ('param_view', '查看实例参数列表'),
        ('param_edit', '修改实例参数'),
        ('data_dictionary_export', '导出数据字典'),
        ('archive_apply', '提交归档申请'),
        ('archive_review', '审核归档申请'),
        ('archive_mgt', '管理归档申请'),
        ('audit_user', '审计权限'),
        ('query_download', '在线查询下载权限'),
        ('offline_download', '离线下载权限'),
        ('menu_sqlexportworkflow', '菜单 数据导出'),
        ('sqlexport_submit', '提交数据导出'),
        ('slowquery_analyze', '触发慢查日志分析'),
        ('slowquery_export', '导出慢查分析结果'),
    ),
            },
        ),
        migrations.RunPython(create_slowquery_perms, reverse_drop_slowquery_perms),
    ]
