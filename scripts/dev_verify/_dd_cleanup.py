# -*- coding: UTF-8 -*-
"""134 dev 清理：本次真跑留下的所有现场。"""
import io
import logging

logging.disable(logging.CRITICAL)

import MySQLdb

from sql.models import Instance

OUT = io.open("/tmp/_dd_cleanup_out.txt", "w", encoding="utf-8")


def w(s=""):
    OUT.write(str(s) + "\n")


src = Instance.objects.get(id=1)
user, pwd = src.get_username_password()

conn = MySQLdb.connect(host=src.host, port=src.port, user=user, passwd=pwd, charset="utf8mb4")
cur = conn.cursor()

# 1. 删测试 schema
try:
    cur.execute("DROP DATABASE IF EXISTS ddtest")
    w("dropped schema ddtest")
except Exception as e:
    w("drop schema failed: %r" % (e,))

# 2. 删低权限账号
for hostpart in ("%", "localhost"):
    try:
        cur.execute("DROP USER IF EXISTS 'dd_limited'@'%s'" % hostpart)
        w("dropped user dd_limited@%s" % hostpart)
    except Exception as e:
        w("drop user failed: %r" % (e,))

cur.close()
conn.close()

# 3. 删低权限实例
n, _ = Instance.objects.filter(instance_name="低权限测试实例").delete()
w("deleted 低权限测试实例 rows=%s" % n)

# 4. 残留检查
w("--- 残留检查 ---")
cur2 = MySQLdb.connect(host=src.host, port=src.port, user=user, passwd=pwd, charset="utf8mb4")
c2 = cur2.cursor()
for sql in ("show databases like 'ddtest'",
            "select count(*) from mysql.user where user='dd_limited'"):
    try:
        c2.execute(sql)
        w("  %s -> %s" % (sql, c2.fetchall()))
    except Exception as e:
        w("  %s -> ERR %r" % (sql, e))
c2.execute("select count(*) from information_schema.INNODB_TRX")
w("  INNODB_TRX 行数 = %s" % (c2.fetchall(),))
c2.execute("select count(*) from performance_schema.data_lock_waits")
w("  data_lock_waits 行数 = %s" % (c2.fetchall(),))
c2.close()

w("--- 剩余实例 ---")
for i in Instance.objects.all().order_by("id"):
    w("  id=%s %r %s:%s" % (i.id, i.instance_name, i.host, i.port))

OUT.close()
print("CLEANUP DONE")
