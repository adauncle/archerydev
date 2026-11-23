# -*- coding: utf-8 -*-
"""134 dev 只读 —— Phase 3 演练环境盘点。

看 134 dev 上有什么实例/业务库/Doris ods 表/审批组, 决定演练怎么做。
"""
import subprocess
import sys

HOST = "root@172.20.2.134"
ROOT = "/opt/archery/prod"

CODE = r'''
from sql.models import ResourceGroup, Users, Instance
from sql.extensions.ddl_sync.models import DdlSyncPair, DdlSyncTable
from sql.extensions.ddl_sync.services import compute_diff as CD

print("=== 134 dev 实例 ===")
for i in Instance.objects.all().order_by("id"):
    print("  id=%-3s %-28s db_type=%-8s %s:%s" % (i.id, i.instance_name, i.db_type, i.host, i.port))

print("")
print("=== 134 dev 现有库对 ===")
for p in DdlSyncPair.objects.select_related("source_instance", "target_instance").order_by("id"):
    print("  id=%-3s %-26s %s/%s -> %s/%s prefix=%s 白=%d 黑=%d enabled=%s" % (
        p.id, p.name, p.source_instance.instance_name, p.source_db,
        p.target_instance.instance_name, p.target_db, p.target_table_prefix or "-",
        DdlSyncTable.objects.filter(pair=p, sync_type="whitelist").count(),
        DdlSyncTable.objects.filter(pair=p, sync_type="blacklist").count(),
        p.enabled))

print("")
print("=== 134 dev 审批组 ===")
for g in ResourceGroup.objects.all().order_by("group_id"):
    n = Users.objects.filter(resource_group=g).count()
    print("  id=%-4s %-32s 成员=%d" % (g.group_id, g.group_name, n))

print("")
print("=== 134 dev Doris 实例的 ods 库表 ===")
for i in Instance.objects.filter(db_type="doris"):
    for db in ("ods", "archery"):
        try:
            ts = CD._fetch_tables(i, db)
        except Exception as e:
            continue
        print("  %s / %s : %d 张表" % (i.instance_name, db, len(ts)))
        pre = {}
        for t in ts:
            if t.startswith("ods_"):
                parts = t.split("_")
                if len(parts) >= 4:
                    pre[parts[1]] = pre.get(parts[1], 0) + 1
        if pre:
            print("    前缀分布: %s" % dict(sorted(pre.items(), key=lambda x: -x[1])))
'''

assert "'" not in CODE, "CODE 里不能出现单引号"

remote = "cd %s && echo '%s' | PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell" % (ROOT, CODE)

r = subprocess.run(
    ["ssh", "-o", "StrictHostKeyChecking=no", HOST, remote],
    capture_output=True, timeout=300,
)
sys.stdout.write(r.stdout.decode("utf-8", errors="replace"))
err = r.stderr.decode("utf-8", errors="replace")
if err.strip():
    sys.stderr.write(err[:3000])
print("__RC__=%d" % r.returncode)
