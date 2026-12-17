# -*- coding: utf-8 -*-
"""134 dev 只读探针: MySQL 8.0.22 的 I_S 表空间表面, 为 prod 兼容方案选型。

要回答:
  1) INNODB_TABLESPACES (5.7 风格) 在 8.0.22 上还在不在?
  2) INNODB_SYS_TABLESPACES (8.0 风格) 在 8.0.22 上在不在? 有没有 FILE_SIZE?
  3) ★ 关键: INNODB_SYS_TABLESPACES 里 **同名 NAME 会不会出现多行** (分区表)
     —— 如果会, 直接换表名会把分区表 JOIN 成重复行。
只读, 不写任何东西。
"""
import pymysql
from django.conf import settings

DB = settings.DATABASES["default"]
conn = pymysql.connect(host=DB["HOST"], port=int(DB["PORT"] or 3306),
                       user=DB["USER"], password=DB["PASSWORD"], connect_timeout=10)
cur = conn.cursor()
fails = []


def q(label, sql, show=8):
    try:
        cur.execute(sql)
        rows = cur.fetchall()
        print("  ✔ %-46s -> %s" % (label, rows[:show]))
        return rows
    except Exception as exc:  # noqa: BLE001
        print("  ❌ %-46s -> %s: %s" % (label, type(exc).__name__, exc))
        return None


print("=== 版本 ===")
q("@@version", "SELECT @@version")

print()
print("=== I_S 里有哪些 tablespace 表 ===")
rows = q("SHOW TABLES LIKE '%TABLESPACE%'",
         "SHOW TABLES FROM INFORMATION_SCHEMA LIKE '%TABLESPACE%'")
q("SHOW TABLES LIKE '%TABLESTATS%'",
  "SHOW TABLES FROM INFORMATION_SCHEMA LIKE '%TABLESTATS%'")

print()
print("=== 5.7 风格 INNODB_TABLESPACES ===")
cols = q("DESCRIBE INNODB_TABLESPACES",
         "DESCRIBE INFORMATION_SCHEMA.INNODB_TABLESPACES")
if cols:
    print("   列: %s" % [c[0] for c in cols])

print()
print("=== 8.0 风格 INNODB_SYS_TABLESPACES ===")
cols2 = q("DESCRIBE INNODB_SYS_TABLESPACES",
          "DESCRIBE INFORMATION_SCHEMA.INNODB_SYS_TABLESPACES")
if cols2:
    names = [c[0] for c in cols2]
    print("   列: %s" % names)
    print("   有 FILE_SIZE? %s" % ("FILE_SIZE" in names))

print()
print("=== ★ 同名 NAME 是否多行 (分区表会 JOIN 出重复行) ===")
dups = q("INNODB_SYS_TABLESPACES 里 NAME 重复的组数",
         "SELECT COUNT(*) FROM (SELECT NAME FROM INFORMATION_SCHEMA.INNODB_SYS_TABLESPACES "
         "WHERE NAME IS NOT NULL GROUP BY NAME HAVING COUNT(*) > 1) x")
dups2 = q("INNODB_TABLESPACES 里 NAME 重复的组数",
          "SELECT COUNT(*) FROM (SELECT NAME FROM INFORMATION_SCHEMA.INNODB_TABLESPACES "
          "WHERE NAME IS NOT NULL GROUP BY NAME HAVING COUNT(*) > 1) x")
if dups:
    q("重复样例 (NAME / 次数)",
      "SELECT NAME, COUNT(*) c FROM INFORMATION_SCHEMA.INNODB_SYS_TABLESPACES "
      "GROUP BY NAME HAVING c > 1 LIMIT 5")

print()
print("=== 两张表 JOIN 出来的行数是否一致 (分区表会不会翻倍) ===")
q("旧 JOIN 行数",
  "SELECT COUNT(*) FROM INFORMATION_SCHEMA.TABLES t "
  "LEFT JOIN INFORMATION_SCHEMA.INNODB_TABLESPACES its "
  "ON its.NAME = CONCAT(t.TABLE_SCHEMA, '/', t.TABLE_NAME) "
  "WHERE t.ENGINE='InnoDB' AND t.TABLE_SCHEMA NOT IN "
  "('mysql','information_schema','performance_schema','sys') AND t.TABLE_TYPE='BASE TABLE'")
q("新 JOIN 行数 (INNODB_SYS_TABLESPACES)",
  "SELECT COUNT(*) FROM INFORMATION_SCHEMA.TABLES t "
  "LEFT JOIN INFORMATION_SCHEMA.INNODB_SYS_TABLESPACES its "
  "ON its.NAME = CONCAT(t.TABLE_SCHEMA, '/', t.TABLE_NAME) "
  "WHERE t.ENGINE='InnoDB' AND t.TABLE_SCHEMA NOT IN "
  "('mysql','information_schema','performance_schema','sys') AND t.TABLE_TYPE='BASE TABLE'")
q("基线 (不带 JOIN)",
  "SELECT COUNT(*) FROM INFORMATION_SCHEMA.TABLES t "
  "WHERE t.ENGINE='InnoDB' AND t.TABLE_SCHEMA NOT IN "
  "('mysql','information_schema','performance_schema','sys') AND t.TABLE_TYPE='BASE TABLE'")

print()
print("=== 8.0 风格表里的 FILE_SIZE 与旧表是否一致 (同一批表对比) ===")
q("同一批表, 两种 FILE_SIZE 的差异条数",
  "SELECT COUNT(*) FROM INFORMATION_SCHEMA.TABLES t "
  "LEFT JOIN INFORMATION_SCHEMA.INNODB_TABLESPACES a "
  "ON a.NAME = CONCAT(t.TABLE_SCHEMA, '/', t.TABLE_NAME) "
  "LEFT JOIN INFORMATION_SCHEMA.INNODB_SYS_TABLESPACES b "
  "ON b.NAME = CONCAT(t.TABLE_SCHEMA, '/', t.TABLE_NAME) "
  "WHERE t.ENGINE='InnoDB' AND t.TABLE_SCHEMA NOT IN "
  "('mysql','information_schema','performance_schema','sys') AND t.TABLE_TYPE='BASE TABLE' "
  "AND COALESCE(a.FILE_SIZE,0) <> COALESCE(b.FILE_SIZE,0)")

cur.close()
conn.close()
print("PROBE_OK")
