"""Phase 1-E2 探查: 134 dev 现状 —— 库对 / 实例 / MySQL 源表 / Doris ods 表。

用法(远端):
    cat /tmp/_doris_p1e_probe.py | cd /opt/archery/prod && PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell
"""
import os
import sys

sys.path.insert(0, os.getcwd())
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "archery.settings")
import django

django.setup()

from sql.models import Instance, ResourceGroup
from sql.extensions.ddl_sync.models import DdlSyncPair, DdlSyncTable, DdlSyncHistory

print("=== Instances (134 dev) ===")
for i in Instance.objects.all().order_by("id"):
    print(
        "  id=%-3s name=%-28s db_type=%-8s type=%-7s host=%-16s port=%-6s"
        % (i.id, i.instance_name, i.db_type, i.type, i.host, i.port)
    )

print()
print("=== ResourceGroup ===")
for g in ResourceGroup.objects.all().order_by("group_id"):
    print("  group_id=%-4s name=%s" % (g.group_id, g.group_name))

print()
print("=== DdlSyncPair ===")
for p in DdlSyncPair.objects.all().order_by("id"):
    print(
        "  id=%s name=%s enabled=%s mode=%s" % (p.id, p.name, p.enabled, p.sync_mode)
    )
    print(
        "     src: inst=%s(%s) db=%s"
        % (p.source_instance_id, p.source_instance.instance_name, p.source_db)
    )
    print(
        "     tgt: inst=%s(%s) db=%s db_type=%s"
        % (
            p.target_instance_id,
            p.target_instance.instance_name,
            p.target_db,
            p.target_instance.db_type,
        )
    )
    print(
        "     target_group=%s prefix=%r suffixes=%r"
        % (
            p.target_group.group_name if p.target_group else None,
            p.target_table_prefix,
            p.target_table_suffixes,
        )
    )
    tabs = list(p.tables.all().values("table_name", "sync_type", "target_table_name"))
    print("     DdlSyncTable(%d): %s" % (len(tabs), tabs))
    print("     History count = %d" % p.history.count())

print()
print("=== 134 dev MySQL hly_accesscard 表 ===")
import pymysql

inst = Instance.objects.get(pk=2)
u, pw = inst.get_username_password()
conn = pymysql.connect(
    host=inst.host, port=inst.port, user=u, password=pw,
    database="hly_accesscard", connect_timeout=5, charset="utf8mb4",
)
with conn.cursor() as cur:
    cur.execute("SHOW TABLES")
    mysql_tables = [r[0] for r in cur.fetchall()]
conn.close()
print("  count=%d" % len(mysql_tables))
for t in mysql_tables:
    print("   -", t)

print()
print("=== 134 dev Doris ods 库表 ===")
inst13 = Instance.objects.get(pk=13)
u13, pw13 = inst13.get_username_password()
print("  instance: %s %s:%s db_type=%s" % (inst13.instance_name, inst13.host, inst13.port, inst13.db_type))
conn13 = pymysql.connect(
    host=inst13.host, port=inst13.port, user=u13, password=pw13,
    connect_timeout=5, charset="utf8mb4",
)
with conn13.cursor() as cur:
    cur.execute("SHOW DATABASES")
    dbs = [r[0] for r in cur.fetchall()]
    print("  databases:", dbs)
    cur.execute("USE ods")
    cur.execute("SHOW TABLES")
    doris_tables = [r[0] for r in cur.fetchall()]
conn13.close()
print("  ods tables count=%d" % len(doris_tables))
for t in doris_tables:
    print("   -", t)
