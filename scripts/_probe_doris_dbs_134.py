# -*- coding: utf-8 -*-
"""134 dev: 看 Doris 实例有哪些库/表 (只读)。"""
import pymysql

from sql.models import Instance

inst = Instance.objects.filter(db_type="doris").order_by("id").first()
user, password = inst.get_username_password()
conn = pymysql.connect(host=inst.host, port=inst.port, user=user, password=password,
                       charset="utf8mb4", connect_timeout=10, read_timeout=60)
try:
    with conn.cursor() as cur:
        cur.execute("SHOW DATABASES")
        dbs = [r[0] for r in cur.fetchall()]
        print("### 库列表 = %s" % dbs)
        for db in dbs:
            if db.lower() in ("information_schema",):
                continue
            try:
                cur.execute("USE `%s`" % db)
                cur.execute("SHOW TABLES")
                tbls = [r[0] for r in cur.fetchall()]
                print("### %s: %d 张表 (前 10: %s)" % (db, len(tbls), tbls[:10]))
            except Exception as exc:  # noqa: BLE001
                print("### %s: 查表失败 %s" % (db, str(exc)[:120]))
finally:
    conn.close()
