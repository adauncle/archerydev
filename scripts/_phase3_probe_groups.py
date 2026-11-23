# -*- coding: utf-8 -*-
"""110 prod 只读 —— Phase 3 决策所需的最后两个数据: 审批组 + 各库在 Doris 的表数。

不传任何文件, 代码经 echo 管道进 manage.py shell。
"""
import subprocess
import sys

HOST = "root@172.20.2.110"
ROOT = "/dbdata/archery_v114_c9236a0"

CODE = r'''
from sql.extensions.ddl_sync.models import DdlSyncPair, DdlSyncTable
from sql.extensions.ddl_sync.services import compute_diff as CD

print("=== 各库对的镜像工单审批组 (target_group) ===")
for p in DdlSyncPair.objects.select_related("target_group").order_by("id"):
    g = p.target_group
    print("  id=%-3s %-26s group=%s name=%s" % (
        p.id, p.name, (g.group_id if g else "None"), (g.group_name if g else "None")))

print("")
print("=== pair 23 (doris_ods_hly_billing) 白/黑名单交集 ===")
p23 = DdlSyncPair.objects.get(id=23)
wl = set(DdlSyncTable.objects.filter(pair=p23, sync_type="whitelist").values_list("table_name", flat=True))
bl = set(DdlSyncTable.objects.filter(pair=p23, sync_type="blacklist").values_list("table_name", flat=True))
print("  白 %d / 黑 %d / 交集 %d" % (len(wl), len(bl), len(wl & bl)))
print("  白名单样本: %s" % sorted(wl)[:6])
print("  黑名单样本: %s" % sorted(bl)[:6])

print("")
print("=== 各库在 Doris ods 里的表数 (前缀映射现网核对) ===")
doris_inst = None
for p in DdlSyncPair.objects.filter(target_instance__db_type="doris"):
    doris_inst = p.target_instance
    break
target_db = DdlSyncPair.objects.filter(target_instance__db_type="doris").first().target_db
tables = CD._fetch_tables(doris_inst, target_db)
print("  Doris %s / %s 共 %d 张表" % (doris_inst.instance_name, target_db, len(tables)))
prefixes = {}
for t in tables:
    parts = t.split("_")
    if len(parts) >= 4 and parts[0] == "ods":
        prefixes.setdefault(parts[1], []).append(t)
print("  %-10s %-6s %s" % ("前缀", "表数", "后缀分布"))
for k in sorted(prefixes, key=lambda x: -len(prefixes[x])):
    ts = prefixes[k]
    sfx = {}
    for t in ts:
        s = t.rsplit("_", 1)[-1]
        sfx[s] = sfx.get(s, 0) + 1
    print("  %-10s %-6d %s" % (k, len(ts), sfx))
print("")
print("  全部 ods_ 前缀 (含不足 4 段的): %s"
      % sorted({t.split("_")[1] for t in tables if t.startswith("ods_")}))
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
