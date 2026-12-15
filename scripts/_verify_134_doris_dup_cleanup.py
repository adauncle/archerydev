# -*- coding: utf-8 -*-
"""134 dev: 残留复查 —— Doris 测试表 + 应用侧文件。"""
import glob

import pymysql

from sql.models import Instance

inst = Instance.objects.filter(db_type="doris").order_by("id").first()
user, password = inst.get_username_password()
conn = pymysql.connect(host=inst.host, port=inst.port, user=user, password=password,
                       charset="utf8mb4", connect_timeout=10, read_timeout=60)
hits = []
try:
    with conn.cursor() as cur:
        cur.execute("SHOW DATABASES")
        dbs = [r[0] for r in cur.fetchall()]
        for db in dbs:
            if db.lower() in ("information_schema", "mysql", "__internal_schema"):
                continue
            try:
                cur.execute("USE `%s`" % db)
                cur.execute("SHOW TABLES")
                for (t,) in cur.fetchall():
                    if t.lower().startswith(("e2e_", "tmp_", "_ab_")):
                        hits.append("%s.%s" % (db, t))
            except Exception:  # noqa: BLE001, S110
                pass
finally:
    conn.close()
print("### Doris 残留测试表 = %s" % (hits or "无"))

files = []
for pat in ("/opt/archery/prod/sql/extensions/ddl_sync/services/_ab_*.py",
            "/opt/archery/prod/static/e2e_*.html",
            "/opt/archery/prod/tests/_ab_*.py"):
    files.extend(glob.glob(pat))
print("### 应用侧残留文件 = %s" % (files or "无"))
