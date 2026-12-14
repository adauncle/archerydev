# -*- coding: utf-8 -*-
"""134 dev 只读探查: MySQL 源实例信息 + 建表权限 (E2E 需要真实源表来取「改动前注释」)

用法: python scripts/_probe_run.py 134 scripts/_probe_src_mysql_134.py 300
"""
from sql.models import Instance

print("### ==== 所有实例 ====")
for i in Instance.objects.all().order_by("id"):
    print("### inst id=%s name=%s db_type=%s host=%s port=%s db_name=%s" % (
        i.id, i.instance_name, i.db_type, i.host, i.port, i.db_name))

inst = Instance.objects.filter(id=1).first()
if not inst:
    print("### 没有 id=1 的实例")
    raise SystemExit(0)

user, pwd = inst.get_username_password()
print("### 源实例 id=1 user=%s db_name=%r" % (user, inst.db_name))

import pymysql
conn = pymysql.connect(
    host=inst.host, port=inst.port, user=user, password=pwd,
    connect_timeout=5, autocommit=True, charset="utf8mb4",
)
with conn.cursor() as cur:
    cur.execute("SELECT VERSION()")
    print("### MySQL 版本: %s" % (cur.fetchone(),))
    cur.execute("SHOW GRANTS")
    for row in cur.fetchall():
        print("### GRANT: %s" % (row[0],))
    cur.execute("SHOW DATABASES")
    print("### 库清单: %s" % ([r[0] for r in cur.fetchall()],))
    cur.execute("SELECT @@hostname, @@port, CURRENT_USER()")
    print("### 身份: %s" % (cur.fetchone(),))
conn.close()

# 能不能在 app 库里建表?
db = inst.db_name or "archery"
conn = pymysql.connect(
    host=inst.host, port=inst.port, user=user, password=pwd,
    database=db, connect_timeout=5, autocommit=True, charset="utf8mb4",
)
with conn.cursor() as cur:
    cur.execute("SELECT DATABASE()")
    print("### 当前库: %s" % (cur.fetchone(),))
    cur.execute("SHOW TABLES LIKE 't1'")
    print("### 是否已有 t1: %s" % (cur.fetchall(),))
    try:
        cur.execute(
            "CREATE TABLE IF NOT EXISTS `t1` ("
            "`id` bigint NOT NULL, "
            "`settle_status` tinyint NULL COMMENT 'probe', "
            "`c1` int NULL) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
        )
        print("### 建表权限: OK")
        cur.execute("SHOW CREATE TABLE `t1`")
        print("### DDL: %s" % (cur.fetchone()[1],))
        cur.execute(
            "SELECT COLUMN_NAME, COLUMN_COMMENT FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA=%s AND TABLE_NAME='t1'", (db,))
        print("### information_schema 取注释: %s" % (cur.fetchall(),))
    except Exception as exc:
        print("### 建表失败: %s" % exc)
conn.close()
