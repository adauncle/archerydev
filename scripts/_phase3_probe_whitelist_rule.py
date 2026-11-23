# -*- coding: utf-8 -*-
"""110 prod 只读 —— 验证「白名单 = 该前缀 Doris 表反解出的源表名」这条规则。

反解规则: ods_<简称>_<源表名>_<后缀>  ->  源表名 (剥掉 ods_<简称>_ 前缀和 _<后缀> 后缀)

若 pair 22 / pair 23 的白名单与反解结果**完全相等**, 则 Phase 3 的 11 个库对
可以用同一规则批量生成 161 行白名单。
"""
import subprocess
import sys

HOST = "root@172.20.2.110"
ROOT = "/dbdata/archery_v114_c9236a0"

CODE = r'''
from sql.extensions.ddl_sync.models import DdlSyncPair, DdlSyncTable
from sql.extensions.ddl_sync.services import compute_diff as CD

dp = DdlSyncPair.objects.filter(target_instance__db_type="doris").first()
doris_inst = dp.target_instance
target_db = dp.target_db
tables = CD._fetch_tables(doris_inst, target_db)

for p in DdlSyncPair.objects.filter(target_instance__db_type="doris").order_by("id"):
    pref = p.target_table_prefix
    suf = [s for s in (p.target_table_suffixes or "").split(",") if s]
    doris_tbls = [t for t in tables if t.startswith("ods_" + pref + "_")]
    # 反解源表名
    derived = set()
    for t in doris_tbls:
        body = t[len("ods_" + pref + "_"):]
        for s in suf:
            if body.endswith("_" + s):
                body = body[:-(len(s) + 1)]
                break
        derived.add(body)
    wl = set(DdlSyncTable.objects.filter(pair=p, sync_type="whitelist").values_list("table_name", flat=True))
    bl = set(DdlSyncTable.objects.filter(pair=p, sync_type="blacklist").values_list("table_name", flat=True))
    print("=== pair %s %s (prefix=%s) ===" % (p.id, p.name, pref))
    print("  Doris 该前缀表数: %d   反解出源表名: %d" % (len(doris_tbls), len(derived)))
    print("  白名单 %d 行" % len(wl))
    print("  白名单 == 反解结果 ? %s" % (wl == derived))
    if wl != derived:
        print("    只在白名单: %s" % sorted(wl - derived)[:8])
        print("    只在反解  : %s" % sorted(derived - wl)[:8])
    print("  黑名单 %d 行, 与白名单交集 %d, 与反解交集 %d" % (
        len(bl), len(wl & bl), len(bl & derived)))
    print("  黑名单样本(源库有/Doris无的表): %s" % sorted(bl)[:5])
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
