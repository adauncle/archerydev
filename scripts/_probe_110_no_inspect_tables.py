# -*- coding: utf-8 -*-
"""110 prod 只读核对: 确认 prod 上没有任何 ext_inspect_* 孤儿表 (本次 DROP 未碰 prod)。"""
from django.db import connection


def q(sql):
    with connection.cursor() as c:
        c.execute(sql)
        return c.fetchall()


print("=" * 72)
print("[1] prod MySQL 位置")
print("=" * 72)
print("  host =", q("SELECT @@hostname")[0][0], " port =", q("SELECT @@port")[0][0])
print("  DATABASE() =", q("SELECT DATABASE()")[0][0])
print("  VERSION =", q("SELECT VERSION()")[0][0])

print()
print("=" * 72)
print("[2] prod 上所有含 inspect 的表")
print("=" * 72)
rows = q("""SELECT TABLE_NAME, TABLE_ROWS FROM information_schema.TABLES
             WHERE TABLE_SCHEMA=DATABASE() AND LOWER(TABLE_NAME) LIKE '%%inspect%%'""")
if rows:
    for r in rows:
        print("  ", r)
else:
    print("  0 张 —— prod 本来就没有这些表 ✅")

print()
print("=" * 72)
print("[3] prod 上所有含 ext_ 前缀的表")
print("=" * 72)
rows2 = q("""SELECT TABLE_NAME FROM information_schema.TABLES
              WHERE TABLE_SCHEMA=DATABASE() AND LOWER(TABLE_NAME) LIKE 'ext_%%'""")
print("  ", [r[0] for r in rows2] if rows2 else "0 张 ✅")

print()
print("=" * 72)
print("[4] prod 指向 inspect 表的外键")
print("=" * 72)
fk = q("""SELECT TABLE_NAME, REFERENCED_TABLE_NAME FROM information_schema.KEY_COLUMN_USAGE
          WHERE TABLE_SCHEMA=DATABASE() AND REFERENCED_TABLE_NAME IS NOT NULL
            AND LOWER(REFERENCED_TABLE_NAME) LIKE '%%inspect%%'""")
print("  ", fk if fk else "0 条 ✅")

print()
print("=" * 72)
print("[5] prod django_migrations 的 sql_inspect 记录")
print("=" * 72)
m = q("""SELECT app, name FROM django_migrations WHERE app LIKE '%%sql_inspect%%'""")
print("  ", m if m else "0 条 (prod 从未部署过该 app) ✅")
