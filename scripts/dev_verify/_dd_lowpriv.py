# -*- coding: UTF-8 -*-
"""134 dev：造一个「权限不足」的实例，用于验证「查不了 ≠ 真没有」。

做法：新建一个只有 USAGE 的 MySQL 账号 + 一个 Archery 实例指向它。
先看 dbops 能不能 CREATE USER，不能就退回报错。
"""
import io
import logging

logging.disable(logging.CRITICAL)

import MySQLdb

from sql.models import Instance

OUT = io.open("/tmp/_dd_priv_out.txt", "w", encoding="utf-8")


def w(s=""):
    OUT.write(str(s) + "\n")


src = Instance.objects.get(id=1)
user, pwd = src.get_username_password()
host, port = src.host, src.port

conn = MySQLdb.connect(host=host, port=port, user=user, passwd=pwd, charset="utf8mb4")
cur = conn.cursor()

cur.execute("SHOW GRANTS FOR CURRENT_USER()")
w("dbops grants = %s" % (cur.fetchall(),))
cur.execute("SELECT CURRENT_USER()")
w("current user = %s" % (cur.fetchall(),))

LOW_USER = "dd_limited"
LOW_PWD = "Dd_limited_2026!"

created = False
try:
    cur.execute("DROP USER IF EXISTS '%s'@'%%'" % LOW_USER)
    cur.execute("CREATE USER '%s'@'%%' IDENTIFIED BY '%s'" % (LOW_USER, LOW_PWD))
    cur.execute("GRANT SELECT ON archery_prod.* TO '%s'@'%%'" % LOW_USER)
    conn.commit()
    created = True
    w("created low-priv user %s" % LOW_USER)
except Exception as e:
    w("CREATE USER failed: %r" % (e,))

if created:
    cur.execute("DROP USER IF EXISTS '%s'@'localhost'" % LOW_USER)
    cur.execute("CREATE USER '%s'@'localhost' IDENTIFIED BY '%s'" % (LOW_USER, LOW_PWD))
    cur.execute("GRANT SELECT ON archery_prod.* TO '%s'@'localhost'" % LOW_USER)
    conn.commit()
    w("created low-priv user %s@localhost" % LOW_USER)

    # 建 Archery 实例
    name = "低权限测试实例"
    Instance.objects.filter(instance_name=name).delete()
    inst = Instance.objects.create(
        instance_name=name,
        type="slave",
        db_type="mysql",
        host="127.0.0.1",
        port=3306,
        user=LOW_USER,
        password=LOW_PWD,
    )
    w("created archery instance id=%s name=%r" % (inst.id, inst.instance_name))

    # 验证它确实查不了
    cur2 = MySQLdb.connect(host="127.0.0.1", port=3306, user=LOW_USER,
                           passwd=LOW_PWD, charset="utf8mb4")
    c2 = cur2.cursor()
    for sql in ("select count(*) from information_schema.INNODB_TRX",
                "select count(*) from performance_schema.data_locks"):
        try:
            c2.execute(sql)
            w("  [ OK ] %s -> %s" % (sql, c2.fetchall()))
        except Exception as e:
            w("  [FAIL] %s -> %r" % (sql, e))
    cur2.close()

cur.close()
conn.close()
OUT.close()
print("PRIV DONE")
