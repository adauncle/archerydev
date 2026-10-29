"""数据库巡检 —— 模板上下文。

## CUSTOM-MODIFIED: RaccoonX 接入 Archery Phase 1 (路 2) @ 2026-10-29 @ mavis
## 关联 changelog: docs/changelogs/2026-10-29_raccoonx-phase1-implementation.md

## 为什么需要它 (踩坑预防)
`CUSTOM_SQL_INSPECT_ENABLED` 默认 False → app 不在 INSTALLED_APPS →
`perms.sql_inspect.view_inspecttask` 在模板里解析成空串。

若菜单写成 `{% if user.is_superuser or perms.sql_inspect.view_inspecttask %}`,
**超级管理员会因为 `user.is_superuser` 短路为真而看到菜单**, 然后
`{% url 'sql_inspect:task_list' %}` 找不到 namespace → **NoReverseMatch 500**。

项目里已经踩过同款坑 (DBA-bug D11: ddl_sync namespace 500, 见
docs/changelogs/2026-09-02_ddl-sync-w2-d11-namespace-fix.md)。

→ 这里把"功能是否启用"和"用户有没有权限"在**后端**合成**一个布尔量**,
模板里只有一个条件, 不存在短路问题, 也永远不会 500。

⚠️ 本模块**不需要** app 注册到 INSTALLED_APPS —— context processor 是普通 Python
模块路径, 只要文件在就能 import。这样功能关闭时菜单干净地消失。
"""


def sql_inspect_info(request):
    """给模板补 sql_inspect_menu_visible 布尔量。"""
    from django.conf import settings

    enabled = bool(getattr(settings, "CUSTOM_SQL_INSPECT_ENABLED", False))
    visible = False
    user = getattr(request, "user", None)
    if enabled and user is not None and getattr(user, "is_authenticated", False):
        visible = user.is_superuser or user.has_perm(
            "sql_inspect.view_inspecttask",
        )

    ## CUSTOM-MODIFIED: Phase 1.5 新增 sql_inspect_can_manage_schedule @ 2026-10-29 @ mavis
    ## 关联: docs/changelogs/2026-10-29_sql-inspect-phase15-capability-gap-fill.md
    ## 定时巡检配置页只给运维视角的人 (超管 / DBA 白名单), 跟 views._require_schedule_admin
    ## 用**同一个**判据 (is_inspect_admin) —— 不另造一套, 避免"菜单看得见但点进去 403"。
    can_manage_schedule = False
    if visible:
        try:
            from sql.extensions.sql_inspect.services.perm_guard import is_inspect_admin

            can_manage_schedule = is_inspect_admin(user)
        except Exception:  # noqa: BLE001
            can_manage_schedule = False

    return {
        "sql_inspect_menu_visible": visible,
        "sql_inspect_can_manage_schedule": can_manage_schedule,
    }
