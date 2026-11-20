"""110 prod 只读: Doris 实例的资源组归属 (决定 Doris 镜像工单能不能被执行)。

背景: 镜像工单用 pair.target_group 建 (group_id/group_name), instance = pair.target_instance。
Archery 的「查询/执行」接口会校验「你所在组是否关联该实例」——
如果 Doris 实例 39 没挂到 "prod core for 历史库" 组, DBA 在该组里执行镜像工单会被拦。
"""
import os
import sys

sys.path.insert(0, os.getcwd())
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "archery.settings")
import django

django.setup()

from sql.models import Instance, ResourceGroup

print("=== 实例 39 (Doris) 的资源组归属 ===")
i39 = Instance.objects.get(pk=39)
print("  实例: id=%s name=%s db_type=%s %s:%s" % (
    i39.id, i39.instance_name, i39.db_type, i39.host, i39.port))
try:
    groups = list(i39.resource_group.all())
    print("  关联资源组 (%d 个):" % len(groups))
    for g in groups:
        print("    - group_id=%s name=%s" % (g.group_id, g.group_name))
    if not groups:
        print("    (无 —— 该实例没挂任何资源组)")
except Exception as exc:
    print("  读资源组失败:", exc)

print()
print("=== 对比: 实例 27 (现有历史库目标) ===")
i27 = Instance.objects.get(pk=27)
print("  实例: id=%s name=%s db_type=%s %s:%s" % (
    i27.id, i27.instance_name, i27.db_type, i27.host, i27.port))
try:
    groups27 = list(i27.resource_group.all())
    print("  关联资源组 (%d 个):" % len(groups27))
    for g in groups27:
        print("    - group_id=%s name=%s" % (g.group_id, g.group_name))
except Exception as exc:
    print("  读资源组失败:", exc)

print()
print("=== 「prod core for 历史库」组 (group_id=22) 的实例数 + 含哪些 ===")
try:
    g22 = ResourceGroup.objects.get(pk=22)
    print("  组: %s" % g22.group_name)
    insts = list(g22.instance_set.all())
    print("  组内实例 (%d 个):" % len(insts))
    for i in insts:
        print("    - id=%s name=%s db_type=%s" % (i.id, i.instance_name, i.db_type))
    print("  含 Doris 实例 39 ?", any(i.id == 39 for i in insts))
except Exception as exc:
    print("  读取失败:", exc)

print()
print("=== 库对 id=1 的 target_group 与目标实例 ===")
from sql.extensions.ddl_sync.models import DdlSyncPair
p1 = DdlSyncPair.objects.get(pk=1)
print("  target_group = %s (group_id=%s)" % (
    p1.target_group.group_name if p1.target_group else None,
    p1.target_group.group_id if p1.target_group else None))
print("  target_instance = %s (id=%s, db_type=%s)" % (
    p1.target_instance.instance_name, p1.target_instance_id,
    p1.target_instance.db_type))
