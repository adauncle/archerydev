# -*- coding: utf-8 -*-
"""134 dev 清理: 删掉刚才探查建的 t1 探针表

用法: python scripts/_probe_run.py 134 scripts/_cleanup_probe_t1_134.py 300
"""
from sql.models import Instance

inst = Instance.objects.filter(id=1).first()
user, pwd = inst.get_username_password()
import pymysql
conn = pymysql.connect(
    host=inst.host, port=inst.port, user=user, password=pwd,
    database="archery", connect_timeout=5, autocommit=True, charset="utf8mb4",
)
with conn.cursor() as cur:
    cur.execute("DROP TABLE IF EXISTS `t1`")
    cur.execute("SHOW TABLES LIKE 't1'")
    print("### 残留 t1: %s" % (cur.fetchall(),))
conn.close()
