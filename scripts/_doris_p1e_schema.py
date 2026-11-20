"""取 134 dev MySQL hly_accesscard 两张源表的结构 (造 Doris 靶表用)。

走 Archery 的 Instance 凭据, 不写死口令。
"""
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
    database="hly_accesscard", connect_timeout=5, charset="utf8mb4",
)
with conn.cursor() as cur:
    for t in ("accesscard_groupuser", "accesscard_account"):
        cur.execute("SHOW CREATE TABLE `%s`" % t)
        row = cur.fetchone()
        print("=" * 70)
        print("TABLE:", t)
        print(row[1])
        cur.execute("SELECT COUNT(*) FROM `%s`" % t)
        print("--rows:", cur.fetchone()[0])
        cur.execute("SHOW INDEX FROM `%s`" % t)
        print("--indexes:")
        for r in cur.fetchall():
            print("   ", r[2], "col=", r[4], "non_unique=", r[1])
conn.close()
