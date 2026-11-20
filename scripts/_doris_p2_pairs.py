"""110 prod 库对现状详查（只读）。

回答: 试点库对要用的 (source_instance, source_db) 到底被哪个库对占了?
"""
import os
import sys

sys.path.insert(0, os.getcwd())
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "archery.settings")
import django

django.setup()

from sql.extensions.ddl_sync.models import DdlSyncPair, DdlSyncTable
from sql.models import Instance

print("=== 19 个库对全清单 ===")
print("%-4s %-30s %-8s %-26s %-8s %-24s %-8s %-6s %s" % (
    "id", "name", "srcInst", "srcDb", "tgtInst", "tgtDb", "tgtType", "mode", "enabled"))
for p in DdlSyncPair.objects.all().order_by("id"):
    print("%-4s %-30s %-8s %-26s %-8s %-24s %-8s %-6s %s" % (
        p.id, p.name[:30], p.source_instance_id, p.source_db[:26],
        p.target_instance_id, p.target_db[:24], p.target_instance.db_type,
        p.sync_mode, p.enabled))

print()
print("=== (source_instance, source_db) 组合唯一性核对 ===")
from collections import Counter
c = Counter((p.source_instance_id, p.source_db) for p in DdlSyncPair.objects.all())
dups = {k: v for k, v in c.items() if v > 1}
print("  唯一组合数 = %d, 库对总数 = %d, 重复组合 = %s" % (
    len(c), DdlSyncPair.objects.count(), dups or "无"))

print()
print("=== 生产上叫 hly_accesscard 的业务库（试点源库候选）===")
hits = DdlSyncPair.objects.filter(source_db__icontains="accesscard")
for p in hits:
    print("  库对 id=%s name=%s src=(inst=%s, %s) tgt=(inst=%s %s, %s)" % (
        p.id, p.name, p.source_instance_id, p.source_db,
        p.target_instance_id, p.target_instance.instance_name, p.target_db))
if not hits:
    print("  (无)")

print()
print("=== 生产 Doris 实例 ===")
for i in Instance.objects.filter(db_type="doris"):
    print("  id=%s name=%s %s:%s type=%s" % (i.id, i.instance_name, i.host, i.port, i.type))
    for p in DdlSyncPair.objects.filter(target_instance=i):
        print("    ^ 已有库对指向它: id=%s %s (src=%s)" % (
            p.id, p.name, p.source_db))

print()
print("=== 该源库的 MySQL 历史库对细节（若上面有命中）===")
for p in DdlSyncPair.objects.filter(source_db__icontains="accesscard"):
    print("  库对 id=%s" % p.id)
    print("    目标实例: id=%s name=%s db_type=%s %s:%s" % (
        p.target_instance_id, p.target_instance.instance_name,
        p.target_instance.db_type, p.target_instance.host, p.target_instance.port))
    print("    目标库名: %s" % p.target_db)
    print("    目标审批组: %s" % (p.target_group.group_name if p.target_group else None))
    print("    DdlSyncTable 条数: %d (白 %d / 黑 %d)" % (
        p.tables.count(),
        p.tables.filter(sync_type="whitelist").count(),
        p.tables.filter(sync_type="blacklist").count()))
    print("    history 条数: %d" % p.history.count())
    wh = list(p.tables.filter(sync_type="whitelist")
              .values_list("table_name", flat=True)[:12])
    print("    白名单样例: %s" % wh)
