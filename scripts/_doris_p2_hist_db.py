"""134 dev: 查 MySQL 历史库靶表是否存在 (决定双路线演练能否真跑出 2 个镜像工单)。"""
import os
import sys

sys.path.insert(0, os.getcwd())
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "archery.settings")
import django

django.setup()

import pymysql
from sql.models import Instance

inst = Instance.objects.get(pk=2)
u, pw = inst.get_username_password()
conn = pymysql.connect(
    host=inst.host, port=inst.port, user=u, password=pw,
    connect_timeout=8, charset="utf8mb4",
)
with conn.cursor() as cur:
    cur.execute("SHOW DATABASES")
    dbs = [r[0] for r in cur.fetchall()]
    print("134 dev MySQL 库清单:", dbs)
    for db in dbs:
        if "accesscard" in db:
            cur.execute("SHOW TABLES FROM `%s`" % db)
            print("  %s 的表:" % db, [r[0] for r in cur.fetchall()])
conn.close()
