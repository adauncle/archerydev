# -*- coding: utf-8 -*-
"""110 prod 只读诊断: I_S 表兼容性与「改前 SQL 是否本来就坏」。

回答:
  1) prod 的 MySQL 到底是什么 flavor (version_comment)?
  2) INNODB_SYS_TABLESPACES 有没有 FILE_SIZE / NAME 是不是 'db/table' 格式?
  3) **改前** 的 SQL (8/25 那版, 已随 12-16 发布上线) 在 prod 上是不是本来就报 1109?
  4) 换成 INNODB_SYS_TABLESPACES 后, 新 ORDER BY 能不能跑通?
只读, 零写入, 不碰业务库 (落点是 prod 本机 Archery 元数据库)。
"""
import pymysql
from django.conf import settings

DB = settings.DATABASES["default"]
conn = pymysql.connect(host=DB["HOST"], port=int(DB["PORT"] or 3306),
                       user=DB["USER"], password=DB["PASSWORD"], connect_timeout=10)
cur = conn.cursor()
fails = []


def q(label, sql, show=6):
    try:
        cur.execute(sql)
        rows = cur.fetchall()
        print("  ✔ %-44s -> %s" % (label, rows[:show]))
        return rows
    except Exception as exc:  # noqa: BLE001
        print("  ❌ %-44s -> %s: %s" % (label, type(exc).__name__, exc))
        return None


print("=== 1. flavor ===")
q("@@version", "SELECT @@version")
q("@@version_comment", "SELECT @@version_comment")
q("SHOW ENGINES", "SHOW ENGINES", show=3)

print()
print("=== 2. INNODB_SYS_TABLESPACES 的列 ===")
cols = q("DESCRIBE INNODB_SYS_TABLESPACES", "DESCRIBE INFORMATION_SCHEMA.INNODB_SYS_TABLESPACES", show=30)
colnames = [c[0] for c in (cols or [])]
print("   列: %s" % colnames)
print("   有 FILE_SIZE? %s" % ("FILE_SIZE" in colnames))
print("   有 NAME?      %s" % ("NAME" in colnames))
if "FILE_SIZE" in colnames:
    q("样例 3 行 (NAME/FILE_SIZE)",
      "SELECT NAME, FILE_SIZE FROM INFORMATION_SCHEMA.INNODB_SYS_TABLESPACES "
      "WHERE FILE_SIZE IS NOT NULL LIMIT 3")

print()
print("=== 3. 改前 SQL (12-16 已上线那版) 在 prod 上跑不跑得通 ===")
OLD_SQL = '''
    SELECT t.TABLE_SCHEMA, t.TABLE_NAME,
           t.DATA_FREE, t.DATA_LENGTH, t.INDEX_LENGTH,
           COALESCE(its.FILE_SIZE, t.DATA_LENGTH + t.INDEX_LENGTH) AS ibd_size
    FROM INFORMATION_SCHEMA.TABLES t
    LEFT JOIN INFORMATION_SCHEMA.INNODB_TABLESPACES its
      ON its.NAME = CONCAT(t.TABLE_SCHEMA, '/', t.TABLE_NAME)
    WHERE t.ENGINE = 'InnoDB'
      AND t.TABLE_SCHEMA NOT IN ('mysql', 'information_schema',
                                  'performance_schema', 'sys')
      AND t.TABLE_TYPE = 'BASE TABLE'
    ORDER BY t.DATA_FREE DESC
    LIMIT 200
'''
old_rows = q("改前 SQL (JOIN INNODB_TABLESPACES)", OLD_SQL, show=3)
if old_rows is None:
    print("   ⇒ 改前 SQL 在 prod 上就是坏的 (既有 prod 专属故障, 非本次引入)")
else:
    print("   ⇒ 改前 SQL 能跑, 需要重新判断")

print()
print("=== 4. 换成 INNODB_SYS_TABLESPACES + 新 ORDER BY ===")
NEW_SQL = '''
    SELECT t.TABLE_SCHEMA, t.TABLE_NAME,
           t.DATA_FREE, t.DATA_LENGTH, t.INDEX_LENGTH,
           GREATEST(COALESCE(its.FILE_SIZE, t.DATA_LENGTH + t.INDEX_LENGTH)
                    - t.DATA_LENGTH - t.INDEX_LENGTH, 0) AS real_free
    FROM INFORMATION_SCHEMA.TABLES t
    LEFT JOIN INFORMATION_SCHEMA.INNODB_SYS_TABLESPACES its
      ON its.NAME = CONCAT(t.TABLE_SCHEMA, '/', t.TABLE_NAME)
    WHERE t.ENGINE = 'InnoDB'
      AND t.TABLE_SCHEMA NOT IN ('mysql', 'information_schema',
                                  'performance_schema', 'sys')
      AND t.TABLE_TYPE = 'BASE TABLE'
    ORDER BY GREATEST(COALESCE(its.FILE_SIZE, t.DATA_LENGTH + t.INDEX_LENGTH)
                      - t.DATA_LENGTH - t.INDEX_LENGTH, 0) DESC
    LIMIT 200
'''
new_rows = q("新 SQL (JOIN INNODB_SYS_TABLESPACES + 新 ORDER BY)", NEW_SQL, show=3)
if new_rows:
    real = [r[5] for r in new_rows]
    print("   real_free 前 5: %s" % [round(x / 1024 / 1024, 2) for x in real[:5]])
    print("   是否倒序: %s" % all(real[i] >= real[i + 1] for i in range(len(real) - 1)))
    joined = sum(1 for r in new_rows if r[5] != (r[3] or 0) + (r[4] or 0))
    print("   命中 FILE_SIZE (real_free != data+index) 的行数: %d / %d" % (joined, len(new_rows)))

cur.close()
conn.close()
print("PROBE_OK")
