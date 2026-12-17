# -*- coding: utf-8 -*-
"""134 dev: DROP RaccoonX 巡检孤儿表 (6 张 ext_inspect_*)。

执行前强制校验:
  1. 连的是 134 dev 自己的 MySQL (不是 prod)
  2. 表名全部以 ext_inspect_ 开头, 且不含别的表
  3. 按外键依赖顺序 (先子表后父表) DROP, 不关 FOREIGN_KEY_CHECKS
执行后校验:
  4. 6 张表全部消失, 且库里再无任何含 inspect 的表
  5. 被引用的正常业务表 (sql_instance / sql_users) 行数不变
  6. django_migrations 的 sql_inspect 记录不动
"""
from django.db import connection

# 子表 -> 父表, 按依赖反序 DROP
DROP_ORDER = [
    "ext_inspect_schedule_instances",   # -> ext_inspect_schedule
    "ext_inspect_finding",              # -> ext_inspect_task
    "ext_inspect_index_advice",         # -> ext_inspect_task
    "ext_inspect_metric",               # -> ext_inspect_task
    "ext_inspect_schedule",             # -> ext_inspect_task
    "ext_inspect_task",                 # 父表, 最后
]

WATCH_TABLES = ["sql_instance", "sql_users"]


def q(sql):
    with connection.cursor() as c:
        c.execute(sql)
        try:
            return c.fetchall()
        except Exception:
            return []


def one(sql):
    r = q(sql)
    return r[0][0] if r else None


print("=" * 72)
print("[0] 环境校验")
print("=" * 72)
host = one("SELECT @@hostname")
port = one("SELECT @@port")
db = one("SELECT DATABASE()")
ver = one("SELECT VERSION()")
print("  MySQL host =", host, " port =", port)
print("  DATABASE() =", db)
print("  VERSION    =", ver)
assert db == "archery_prod", "库名不对, 中止"
assert host != "dbdata", "主机不对, 中止"

print()
print("=" * 72)
print("[1] DROP 前的表清单 (必须全部以 ext_inspect_ 开头)")
print("=" * 72)
existing = [r[0] for r in q("""SELECT TABLE_NAME FROM information_schema.TABLES
                              WHERE TABLE_SCHEMA=DATABASE()
                                AND LOWER(TABLE_NAME) LIKE '%%inspect%%'""")]
for t in sorted(existing):
    print("  ", t)
assert set(existing) == set(DROP_ORDER), "表清单与预期不符, 中止: %s" % existing

watch_before = {}
for t in WATCH_TABLES:
    watch_before[t] = one("SELECT COUNT(*) FROM `%s`" % t)
    print("  基线 %-14s = %s" % (t, watch_before[t]))

print()
print("=" * 72)
print("[2] 执行 DROP (子表 -> 父表)")
print("=" * 72)
with connection.cursor() as c:
    for t in DROP_ORDER:
        c.execute("DROP TABLE IF EXISTS `%s`" % t)
        print("  DROP TABLE `%s`  -> OK" % t)

print()
print("=" * 72)
print("[3] 校验: 表是否真的没了")
print("=" * 72)
left = [r[0] for r in q("""SELECT TABLE_NAME FROM information_schema.TABLES
                            WHERE TABLE_SCHEMA=DATABASE()
                              AND LOWER(TABLE_NAME) LIKE '%%inspect%%'""")]
print("  库里剩余含 inspect 的表 =", left if left else "0 张 ✅")
assert not left, "还有表没删干净"

print()
print("=" * 72)
print("[4] 校验: 业务表行数不变")
print("=" * 72)
for t in WATCH_TABLES:
    after = one("SELECT COUNT(*) FROM `%s`" % t)
    same = (after == watch_before[t])
    print("  %-14s 前=%s 后=%s  %s" % (t, watch_before[t], after, "✅" if same else "❌ 变了"))
    assert same, "%s 行数变了" % t

print()
print("=" * 72)
print("[5] 校验: 残留外键 (应无任何指向已删表的约束)")
print("=" * 72)
fk = q("""SELECT TABLE_NAME, REFERENCED_TABLE_NAME FROM information_schema.KEY_COLUMN_USAGE
          WHERE TABLE_SCHEMA=DATABASE() AND REFERENCED_TABLE_NAME IS NOT NULL
            AND LOWER(REFERENCED_TABLE_NAME) LIKE '%%inspect%%'""")
print("  指向 inspect 表的外键 =", fk if fk else "0 条 ✅")
assert not fk

print()
print("=" * 72)
print("[6] django_migrations 的 sql_inspect 记录 (保持不动)")
print("=" * 72)
m = q("""SELECT app, name FROM django_migrations WHERE app LIKE '%%sql_inspect%%'""")
print("  残留记录 =", len(m), "条 ->", m)
print("  (这些是 Django 自己的迁移账本, 与表是否存在无关, 不动)")

print()
print("=" * 72)
print("DROP 全流程完成 ✅")
print("=" * 72)
