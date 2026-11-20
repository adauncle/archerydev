# -*- coding: utf-8 -*-
"""DBA: 134 dev Doris + MySQL 全量清单 (定演练靶子用)。只读。"""
import pymysql
from sql.models import Instance

doris_inst = Instance.objects.get(id=13)
src_inst = Instance.objects.get(id=2)
du, dp = doris_inst.get_username_password()
su, sp = src_inst.get_username_password()

print("=" * 72)
print("A. 134 dev Doris 全部表 (含库)")
print("=" * 72)
conn = pymysql.connect(host=doris_inst.host, port=doris_inst.port, user=du, password=dp,
                        connect_timeout=8, autocommit=True, charset="utf8mb4")
try:
    with conn.cursor() as cur:
        cur.execute("SHOW DATABASES")
        dbs = [r[0] for r in cur.fetchall()]
        print("  库: %s" % dbs)
        cur.execute(
            "SELECT TABLE_SCHEMA, TABLE_NAME FROM information_schema.TABLES "
            "WHERE TABLE_TYPE='BASE TABLE' "
            "AND TABLE_SCHEMA NOT IN ('information_schema','__internal_schema','mysql') "
            "ORDER BY TABLE_SCHEMA, TABLE_NAME")
        for schema, tname in cur.fetchall():
            print("    %-14s %s" % (schema, tname))
finally:
    conn.close()

print("")
print("=" * 72)
print("B. 134 dev MySQL 各库表数 + hly_* 库的表名")
print("=" * 72)
conn = pymysql.connect(host=src_inst.host, port=src_inst.port, user=su, password=sp,
                        connect_timeout=8, autocommit=True, charset="utf8mb4")
try:
    with conn.cursor() as cur:
        cur.execute("SELECT TABLE_SCHEMA, COUNT(*) FROM information_schema.TABLES "
                    "WHERE TABLE_TYPE='BASE TABLE' GROUP BY TABLE_SCHEMA ORDER BY TABLE_SCHEMA")
        for schema, n in cur.fetchall():
            print("  %-28s %4d 张" % (schema, n))
        for db in ("hly_accesscard", "hly_accesscard_history"):
            try:
                cur.execute("SELECT TABLE_NAME FROM information_schema.TABLES "
                            "WHERE TABLE_SCHEMA=%s AND TABLE_TYPE='BASE TABLE' ORDER BY TABLE_NAME",
                            (db,))
                tl = [r[0] for r in cur.fetchall()]
                print("\n  %s (%d 张): %s" % (db, len(tl), tl[:25]))
            except Exception as exc:
                print("\n  %s 读取失败: %s" % (db, exc))
finally:
    conn.close()

print("")
print("=" * 72)
print("C. 134 dev 库对详情")
print("=" * 72)
from sql.extensions.ddl_sync.models import DdlSyncPair, DdlSyncTable
for p in DdlSyncPair.objects.all():
    print("  id=%s name=%s src=(%s#%s.%s) tgt=(%s#%s.%s) enabled=%s group=%s"
          % (p.id, p.name, p.source_instance.id, p.source_instance.db_type, p.source_db,
             p.target_instance.id, p.target_instance.db_type, p.target_db, p.enabled,
             getattr(p.target_group, "group_name", "(无)")))
    print("     清单: %s" % list(DdlSyncTable.objects.filter(pair=p)
                                .values_list("table_name", "sync_type"))[:20])

print("")
print("LIST_DONE")
