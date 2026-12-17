# -*- coding: utf-8 -*-
"""110 prod 只读探查: MySQL 5.7 上 INFORMATION_SCHEMA 的可用性。

回答 3 个问题:
  1) INNODB_TABLESPACES 这个 I_S 表在 prod 的 MySQL 5.7.44 上到底存不存在?
  2) 它有没有 FILE_SIZE 列?
  3) 不 JOIN 它的话, 还有没有别的办法拿到 ibd 实际大小 (ibd_file_per_table 目录 / 引擎)?
只读, 不写任何东西。
"""
import pymysql
from django.conf import settings

DB = settings.DATABASES["default"]
conn = pymysql.connect(host=DB["HOST"], port=int(DB["PORT"] or 3306),
                       user=DB["USER"], password=DB["PASSWORD"], connect_timeout=10)
cur = conn.cursor()


def q(label, sql):
    try:
        cur.execute(sql)
        rows = cur.fetchall()
        print("  ✔ %-46s -> %s" % (label, rows[:6]))
        return rows
    except Exception as exc:  # noqa: BLE001
        print("  ❌ %-46s -> %s: %s" % (label, type(exc).__name__, exc))
        return None


print("=== INFORMATION_SCHEMA 里带 TABLESPACE 的表 ===")
q("SHOW TABLES FROM INFORMATION_SCHEMA LIKE '%TABLESPACE%'",
  "SHOW TABLES FROM INFORMATION_SCHEMA LIKE '%TABLESPACE%'")
q("SHOW TABLES FROM INFORMATION_SCHEMA LIKE '%SPACE%'",
  "SHOW TABLES FROM INFORMATION_SCHEMA LIKE '%SPACE%'")
q("SELECT VERSION()", "SELECT VERSION()")
q("@@innodb_file_per_table", "SELECT @@innodb_file_per_table")

print()
print("=== 直接查 INNODB_TABLESPACES ===")
q("SELECT COUNT(*) FROM INFORMATION_SCHEMA.INNODB_TABLESPACES",
  "SELECT COUNT(*) FROM INFORMATION_SCHEMA.INNODB_TABLESPACES")

print()
print("=== 别的取 ibd 大小的路子 ===")
q("INNODB_SYS_TABLESPACES", "SELECT COUNT(*) FROM INFORMATION_SCHEMA.INNODB_SYS_TABLESPACES")
q("INNODB_TABLESTATS", "SELECT COUNT(*) FROM INFORMATION_SCHEMA.INNODB_TABLESTATS")
q("INNODB_INDEXES", "SELECT COUNT(*) FROM INFORMATION_SCHEMA.INNODB_INDEXES")

print()
print("=== I_S.TABLES 在本机的可用性 (Data_length/Index_length/Data_free) ===")
q("TABLES 表行数",
  "SELECT COUNT(*) FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_SCHEMA NOT IN "
  "('mysql','information_schema','performance_schema','sys')")
q("样例 3 行",
  "SELECT TABLE_SCHEMA, TABLE_NAME, DATA_LENGTH, INDEX_LENGTH, DATA_FREE "
  "FROM INFORMATION_SCHEMA.TABLES WHERE ENGINE='InnoDB' LIMIT 3")

cur.close()
conn.close()
print("PROBE_OK")
