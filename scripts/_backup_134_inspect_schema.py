# -*- coding: utf-8 -*-
"""134 dev: DROP 孤儿表前的结构备份 (只写备份文件, 不动表)。

产出 (134 dev 本地):
    /opt/archery/prod/_dropped_inspect_tables_20261217/schema.sql   6 张表的 CREATE TABLE
    /opt/archery/prod/_dropped_inspect_tables_20261217/counts.txt   DROP 前的精确行数
    /opt/archery/prod/_dropped_inspect_tables_20261217/fk_map.txt    外键拓扑
"""
import os
from django.db import connection

BACKUP_DIR = "/opt/archery/prod/_dropped_inspect_tables_20261217"

TABLES = [
    "ext_inspect_metric",
    "ext_inspect_finding",
    "ext_inspect_task",
    "ext_inspect_index_advice",
    "ext_inspect_schedule",
    "ext_inspect_schedule_instances",
]


def q(sql):
    with connection.cursor() as c:
        c.execute(sql)
        return c.fetchall()


os.makedirs(BACKUP_DIR, exist_ok=True)

# ---------- schema.sql ----------
parts = [
    "-- 134 dev RaccoonX 巡检孤儿表 —— 结构备份",
    "-- 生成时间: 由 Django manage.py shell 生成 (日期见文件名)",
    "-- 用途: 表被 DROP 后, 若将来需要重建空表, 直接执行本文件",
    "-- 注意: 仅结构, 不含数据 (原表已确认废弃, 数据无保留需求)",
    "",
    "SET FOREIGN_KEY_CHECKS=0;",
    "",
]
for t in TABLES:
    rows = q("SHOW CREATE TABLE `%s`" % t)
    if not rows:
        continue
    ddl = rows[0][1]
    parts.append("DROP TABLE IF EXISTS `%s`;" % t)
    parts.append(ddl + ";")
    parts.append("")
parts.append("SET FOREIGN_KEY_CHECKS=1;")
parts.append("")

schema_path = os.path.join(BACKUP_DIR, "schema.sql")
with open(schema_path, "w", encoding="utf-8") as f:
    f.write("\n".join(parts))

# ---------- counts.txt ----------
counts = ["表名\t精确行数\t估算行数\t引擎\t大小MB"]
for t in TABLES:
    try:
        n = q("SELECT COUNT(*) FROM `%s`" % t)[0][0]
    except Exception as e:
        n = "ERR:%s" % e
    meta = q("""SELECT TABLE_ROWS, ENGINE,
                ROUND((DATA_LENGTH+INDEX_LENGTH)/1024/1024,2)
                FROM information_schema.TABLES
                WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='%s'""" % t)
    m = meta[0] if meta else ("?", "?", "?")
    counts.append("%s\t%s\t%s\t%s\t%s" % (t, n, m[0], m[1], m[2]))
counts_path = os.path.join(BACKUP_DIR, "counts.txt")
with open(counts_path, "w", encoding="utf-8") as f:
    f.write("\n".join(counts) + "\n")

# ---------- fk_map.txt ----------
fks = q("""
    SELECT TABLE_NAME, COLUMN_NAME, REFERENCED_TABLE_NAME, REFERENCED_COLUMN_NAME,
           CONSTRAINT_NAME
    FROM information_schema.KEY_COLUMN_USAGE
    WHERE TABLE_SCHEMA=DATABASE() AND REFERENCED_TABLE_NAME IS NOT NULL
      AND (LOWER(TABLE_NAME) LIKE '%%inspect%%' OR LOWER(REFERENCED_TABLE_NAME) LIKE '%%inspect%%')
    ORDER BY REFERENCED_TABLE_NAME, TABLE_NAME
""")
fk_lines = ["子表.字段 -> 父表.字段 (约束名)"]
for r in fks:
    fk_lines.append("%s.%s -> %s.%s  (%s)" % r)
fk_path = os.path.join(BACKUP_DIR, "fk_map.txt")
with open(fk_path, "w", encoding="utf-8") as f:
    f.write("\n".join(fk_lines) + "\n")

print("=" * 72)
print("备份完成")
print("=" * 72)
for p in (schema_path, counts_path, fk_path):
    print("  %-70s %d bytes" % (p, os.path.getsize(p)))
print()
print("--- counts.txt ---")
print(open(counts_path, encoding="utf-8").read())
print("--- fk_map.txt ---")
print(open(fk_path, encoding="utf-8").read())
print("--- schema.sql 前 20 行 ---")
print("\n".join(open(schema_path, encoding="utf-8").read().splitlines()[:20]))
