"""实例可见性隔离 —— 复用 Archery 上游的真实权限模型。

## CUSTOM-MODIFIED: RaccoonX 接入 Archery Phase 1 (路 2) @ 2026-10-29 @ mavis
## 关联设计: docs/designs/2026-10-28_raccoonx-integration-design-v2.md §3.8
## 关联 changelog: docs/changelogs/2026-10-29_raccoonx-phase1-implementation.md §9

## ⚠️ 设计偏差修正 (重要)
设计 v2 §3.8 写的是按 `user.instancepermission_set` 过滤 ——
**上游 Archery 根本没有 InstancePermission 这个模型** (sql/models.py 里没有)。
Archery 真实的实例可见性模型是**资源组间接关联**:

    Users.resource_group  ←M2M→  ResourceGroup  ←M2M→  Instance.resource_group

⚠️ **两段都是 ManyToManyField, 不是 FK** (sql/models.py:73 / sql/models.py:250):
  - `Instance` 上**没有 `group_id` 属性** → `getattr(instance, "group_id", None)`
    恒为 None → 任何"按实例反查资源组"的代码都会静默拿到空结果
    (2026-10-29 在批量体检上踩过, 见 changelog
     docs/changelogs/2026-10-29_sql-inspect-batch-group-m2m-fix.md)
  - 反向访问器: `group.instance_set` (实例侧) / `group.users_set` (用户侧)
  - 反向**查询名**: `ResourceGroup.objects.filter(instance=...)` / `filter(users=...)`

入口: `sql.utils.resource_group.user_instances(user)`
  - 用户属于 `sql.query_all_instances` 权限组 → 全部实例
  - 否则 → 用户所属资源组关联的实例

→ 本模块直接复用上游 `user_instances`, **不自己造一套权限模型**
(自己造 = 与 Archery 其它页面的可见性不一致, DBA 会困惑"为什么这里看得到那里看不到")。

叠加一层 DBA 白名单: DBA / DBA组长 组 → 看全量 (运维视角)。
"""

import logging

logger = logging.getLogger("default")

## 运维视角白名单 (跟 ddl_gh_ost/views.py::_is_admin_or_dba 同款)
ADMIN_GROUP_NAMES = ("DBA", "DBA组长")

## "看全部实例" 的上游 perm (Archery 自带, 有它的人本来就看全量)
QUERY_ALL_INSTANCES_PERM = "sql.query_all_instances"


def is_inspect_admin(user):
    """判定用户是否"运维视角" —— 看巡检任务与实例全量。

    True:  superuser / 持 sql.query_all_instances 权限 / 属于 DBA 或 DBA组长 组
    False: 其他用户 → 只看资源组关联的实例
    """
    if not user or not getattr(user, "is_authenticated", False):
        return False
    if user.is_superuser:
        return True
    try:
        if user.has_perm(QUERY_ALL_INSTANCES_PERM):
            return True
    except Exception as exc:  # noqa: BLE001
        logger.debug("检查 %s 失败: %s", QUERY_ALL_INSTANCES_PERM, exc)
    return user.groups.filter(name__in=ADMIN_GROUP_NAMES).exists()


def visible_instances(user):
    """返回当前用户可见的 Instance queryset。"""
    from sql.models import Instance

    if is_inspect_admin(user):
        return Instance.objects.all().order_by("instance_name")
    try:
        from sql.utils.resource_group import user_instances
        qs = user_instances(user)
    except Exception as exc:  # noqa: BLE001
        logger.warning("取用户可见实例失败, 降级为空: %s", exc)
        qs = Instance.objects.none()
    return qs.order_by("instance_name")


def can_access_instance(user, instance):
    """判定用户能否访问某个实例 (详情页越权防护)。"""
    if not instance:
        return False
    if is_inspect_admin(user):
        return True
    return visible_instances(user).filter(pk=instance.pk).exists()
