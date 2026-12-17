# -*- coding: utf-8 -*-
"""110 prod 只读探针: INNODB_SYS_TABLESPACES 的 NAME 是否唯一 (JOIN 会不会翻倍)。

另外补一个「能力探测」语句的可行性验证: 用 SELECT ... LIMIT 1 去试某张 I_S 表
存不存在, 靠捕获异常判断 —— 这是修复方案的核心机制。
只读, 不写任何东西。
"""
import pymysql
from django.conf import settings

DB = settings.DATABASES["default"]
conn = pymysql.connect(host=DB["HOST"], port=int(DB["PORT"] or 3306),
                       user=DB["USER"], password=DB["PASSWORD"], connect_timeout=10)
cur = conn.cursor()

print("=== NAME 唯一性 (同名多行 => JOIN 出重复行) ===")
cur.execute("SELECT COUNT(*) FROM (SELECT NAME FROM INFORMATION_SCHEMA.INNODB_SYS_TABLESPACES "
            "WHERE NAME IS NOT NULL GROUP BY NAME HAVING COUNT(*) > 1) x")
print("  NAME 重复的组数: %s" % (cur.fetchone()[0],))
cur.execute("SELECT NAME, COUNT(*) c FROM INFORMATION_SCHEMA.INNODB_SYS_TABLESPACES "
            "GROUP BY NAME HAVING c > 1 LIMIT 5")
print("  重复样例: %s" % (cur.fetchall(),))

print()
print("=== JOIN 行数对照 (基线 / 旧 JOIN / 新 JOIN) ===")
BASE = ("FROM INFORMATION_SCHEMA.TABLES t WHERE t.ENGINE='InnoDB' "
        "AND t.TABLE_SCHEMA NOT IN ('mysql','information_schema','performance_schema','sys') "
        "AND t.TABLE_TYPE='BASE TABLE'")
cur.execute("SELECT COUNT(*) " + BASE)
print("  基线(不带 JOIN)            : %s" % (cur.fetchone()[0],))
cur.execute("SELECT COUNT(*) FROM INFORMATION_SCHEMA.TABLES t "
            "LEFT JOIN INFORMATION_SCHEMA.INNODB_SYS_TABLESPACES its "
            "ON its.NAME = CONCAT(t.TABLE_SCHEMA, '/', t.TABLE_NAME) "
            "WHERE t.ENGINE='InnoDB' "
            "AND t.TABLE_SCHEMA NOT IN ('mysql','information_schema','performance_schema','sys') "
            "AND t.TABLE_TYPE='BASE TABLE'")
print("  新 JOIN (INNODB_SYS_...)    : %s" % (cur.fetchone()[0],))

print()
print("=== 能力探测机制可行性 (SELECT ... LIMIT 1 + 捕获异常) ===")
for cand in ("INNODB_TABLESPACES", "INNODB_SYS_TABLESPACES"):
    try:
        cur.execute("SELECT FILE_SIZE FROM INFORMATION_SCHEMA.%s LIMIT 1" % cand)
        print("  ✔ %-24s 可用 (探测成功)" % cand)
    except Exception as exc:  # noqa: BLE001
        print("  ❌ %-24s 不可用: %s" % (cand, exc))

print()
print("=== 生产库里分区表多不多 (决定 INNODB_SYS_TABLESPACES 会不会翻倍) ===")
cur.execute("SELECT COUNT(*) FROM INFORMATION_SCHEMA.PARTITIONS p "
            "JOIN INFORMATION_SCHEMA.TABLES t ON t.TABLE_SCHEMA=p.TABLE_SCHEMA "
            "AND t.TABLE_NAME=p.TABLE_NAME "
            "WHERE t.TABLE_SCHEMA NOT IN ('mysql','information_schema','performance_schema','sys') "
            "AND p.PARTITION_NAME IS NOT NULL")
print("  非系统库里的分区行数: %s" % (cur.fetchone()[0],))

cur.close()
conn.close()
print("PROBE_OK")
