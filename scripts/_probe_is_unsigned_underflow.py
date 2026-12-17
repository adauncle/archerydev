# -*- coding: utf-8 -*-
"""复现并定位 1690 (BIGINT UNSIGNED out of range) —— 排序键把减法搬进 SQL 引入的回归。

背景 (2026-12-17 推 110 prod 后, prod instance 5 报 500):
    pymysql.err.InternalError: (1690, "BIGINT UNSIGNED value is out of range in
      '(coalesce(`its`.`FILE_SIZE`, ...) ...")

根因: 新 ORDER BY 里的真实 free 表达式
    GREATEST(COALESCE(its.FILE_SIZE, D+I) - D - I, 0)
三个参与减法的列都是 BIGINT UNSIGNED => 当某张表 **FILE_SIZE < DATA_LENGTH+INDEX_LENGTH**
时无符号减法下溢 => 1690。旧代码这个减法在 Python 侧做 (max(0, ...) 不会溢出), 所以正常。

本探针:
  A. 找出本地 MySQL 里 FILE_SIZE < D+I 的表 (能在受控环境复现的样本)
  B. 用**旧写法**跑 => 期望复现 1690
  C. 用**新写法**(全部 CAST AS SIGNED) 跑 => 期望正常返回 0
只读, 不写任何东西。
"""
import pymysql
from django.conf import settings

DB = settings.DATABASES["default"]
conn = pymysql.connect(host=DB["HOST"], port=int(DB["PORT"] or 3306),
                       user=DB["USER"], password=DB["PASSWORD"], connect_timeout=10)
cur = conn.cursor()

TS_TABLE = "INNODB_TABLESPACES"
try:
    cur.execute("SELECT FILE_SIZE FROM INFORMATION_SCHEMA.%s LIMIT 1" % TS_TABLE)
    cur.fetchall()
except Exception as exc:  # noqa: BLE001
    TS_TABLE = "INNODB_SYS_TABLESPACES"
    print("改用表: %s" % TS_TABLE)

print()
print("=== A. FILE_SIZE < DATA_LENGTH+INDEX_LENGTH 的表 (下溢样本) ===")
cur.execute(
    "SELECT t.TABLE_SCHEMA, t.TABLE_NAME, its.FILE_SIZE, t.DATA_LENGTH, t.INDEX_LENGTH "
    "FROM INFORMATION_SCHEMA.TABLES t "
    "LEFT JOIN INFORMATION_SCHEMA.%s its "
    "  ON its.NAME = CONCAT(t.TABLE_SCHEMA, '/', t.TABLE_NAME) "
    "WHERE t.ENGINE='InnoDB' "
    "AND t.TABLE_SCHEMA NOT IN ('mysql','information_schema','performance_schema','sys') "
    "AND t.TABLE_TYPE='BASE TABLE' "
    "AND its.FILE_SIZE IS NOT NULL "
    "AND its.FILE_SIZE < (t.DATA_LENGTH + t.INDEX_LENGTH) "
    "ORDER BY (t.DATA_LENGTH + t.INDEX_LENGTH) - its.FILE_SIZE DESC LIMIT 10" % TS_TABLE)
bad = cur.fetchall()
print("  下溢样本数(前 10): %d" % len(bad))
for r in bad:
    print("    %s.%s FILE_SIZE=%s D=%s I=%s (D+I=%s)"
          % (r[0], r[1], r[2], r[3], r[4], (r[3] or 0) + (r[4] or 0)))

print()
print("=== B. 旧写法 (无符号减法) —— 期望复现 1690 ===")
OLD = """
SELECT GREATEST(COALESCE(its.FILE_SIZE, t.DATA_LENGTH + t.INDEX_LENGTH)
                 - t.DATA_LENGTH - t.INDEX_LENGTH, 0)
FROM INFORMATION_SCHEMA.TABLES t
LEFT JOIN INFORMATION_SCHEMA.%s its
  ON its.NAME = CONCAT(t.TABLE_SCHEMA, '/', t.TABLE_NAME)
WHERE t.ENGINE='InnoDB'
  AND t.TABLE_SCHEMA NOT IN ('mysql','information_schema','performance_schema','sys')
  AND t.TABLE_TYPE='BASE TABLE'
ORDER BY 1 DESC LIMIT 200
""" % TS_TABLE
try:
    cur.execute(OLD)
    rows = cur.fetchall()
    print("  ✔ 旧写法跑通了 (前 5: %s) —— 本机没有下溢样本, 复现不了" % [r[0] for r in rows[:5]])
except Exception as exc:  # noqa: BLE001
    print("  ✔✔ 旧写法复现成功: %s: %s" % (type(exc).__name__, exc))

print()
print("=== B2. 旧写法的最小复现 (纯类型语义, 不依赖真实表) ===")
try:
    cur.execute("SELECT GREATEST(COALESCE(CAST(5 AS UNSIGNED), CAST(0 AS UNSIGNED)) "
                "- CAST(10 AS UNSIGNED) - CAST(0 AS UNSIGNED), 0)")
    print("  ✔ 跑通了: %s (本机 sql_mode 含 NO_UNSIGNED_SUBTRACTION?)" % (cur.fetchone()[0],))
except Exception as exc:  # noqa: BLE001
    print("  ✔✔ 复现成功: %s: %s" % (type(exc).__name__, exc))

print()
print("=== C. 新写法 (全部 CAST AS SIGNED) —— 期望不报错 ===")
NEW = """
SELECT GREATEST(COALESCE(CAST(its.FILE_SIZE AS SIGNED),
                          CAST(t.DATA_LENGTH AS SIGNED) + CAST(t.INDEX_LENGTH AS SIGNED))
                 - CAST(t.DATA_LENGTH AS SIGNED) - CAST(t.INDEX_LENGTH AS SIGNED), 0)
FROM INFORMATION_SCHEMA.TABLES t
LEFT JOIN INFORMATION_SCHEMA.%s its
  ON its.NAME = CONCAT(t.TABLE_SCHEMA, '/', t.TABLE_NAME)
WHERE t.ENGINE='InnoDB'
  AND t.TABLE_SCHEMA NOT IN ('mysql','information_schema','performance_schema','sys')
  AND t.TABLE_TYPE='BASE TABLE'
ORDER BY 1 DESC LIMIT 200
""" % TS_TABLE
try:
    cur.execute(NEW)
    rows = cur.fetchall()
    print("  ✔ 新写法跑通 (前 5: %s)" % [r[0] for r in rows[:5]])
except Exception as exc:  # noqa: BLE001
    print("  ❌ 新写法仍报错: %s: %s" % (type(exc).__name__, exc))

print()
print("=== C2. 新写法的最小复现 (同样的类型语义) ===")
cur.execute("SELECT GREATEST(COALESCE(CAST(5 AS SIGNED), CAST(0 AS SIGNED) + CAST(0 AS SIGNED)) "
            "- CAST(10 AS SIGNED) - CAST(0 AS SIGNED), 0)")
print("  ✔ 新写法返回: %s (期望 0, 不报错)" % (cur.fetchone()[0],))

print()
print("=== D. sql_mode (确认有没有 NO_UNSIGNED_SUBTRACTION) ===")
cur.execute("SELECT @@sql_mode")
print("  %s" % (cur.fetchone()[0],))

cur.close()
conn.close()
print("PROBE_OK")
