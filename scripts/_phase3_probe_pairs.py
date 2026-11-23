# -*- coding: utf-8 -*-
"""110 prod 只读 —— Phase 3 到底要做什么: 现网库对全景 + Doris 表前缀映射 + 缺口。

不传任何文件, 代码经 echo 管道进 manage.py shell。
"""
import subprocess
import sys

HOST = "root@172.20.2.110"
ROOT = "/dbdata/archery_v114_c9236a0"

CODE = r'''
from sql.extensions.ddl_sync.models import DdlSyncPair, DdlSyncTable
from sql.models import Instance

pairs = DdlSyncPair.objects.select_related(
    "source_instance", "target_instance").order_by("id")

print("=== 现网 21 个库对 ===")
print("%-3s %-26s %-22s %-22s %-6s %-9s %-5s %-5s %-4s" % (
    "id", "配对名", "源库(实例/库)", "目标库(实例/库)", "简称", "模式", "白", "黑", "启用"))
for p in pairs:
    print("%-3s %-26s %-22s %-22s %-6s %-9s %-5s %-5s %-4s" % (
        p.id, p.name,
        "%s/%s" % (p.source_instance.instance_name, p.source_db),
        "%s/%s" % (p.target_instance.instance_name, p.target_db),
        p.target_table_prefix or "-", p.sync_mode,
        DdlSyncTable.objects.filter(pair=p, sync_type="whitelist").count(),
        DdlSyncTable.objects.filter(pair=p, sync_type="blacklist").count(),
        "Y" if p.enabled else "N"))

print("")
print("=== Doris 实例 ===")
for i in Instance.objects.filter(db_type="doris"):
    print("  id=%s name=%s host=%s:%s" % (i.id, i.instance_name, i.host, i.port))

print("")
print("=== 业务库侧汇总: 哪些还没配 Doris 库对 ===")
doris_srcs = set(pairs.filter(target_instance__db_type="doris").values_list("source_db", flat=True))
mysql_pairs = [p for p in pairs if p.source_instance.db_type == "mysql"]
for p in mysql_pairs:
    mark = "已配" if p.source_db in doris_srcs else "待配"
    print("  %-24s %s" % (p.source_db, mark))
print("")
print("  MySQL 业务库 %d 个 / 已配 Doris %d 个 / 待配 %d 个"
      % (len(mysql_pairs), len(doris_srcs), len(mysql_pairs) - len(doris_srcs)))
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
