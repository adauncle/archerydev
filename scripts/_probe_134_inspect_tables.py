# -*- coding: utf-8 -*-
"""134 dev: inspect_* 孤儿表 DROP 前的只读勘查。

用 Django 的数据库连接做原生 SQL 探查 (模型已删, 走不了 ORM)。
"""
from django.db import connection

def q(sql):
    with connection.cursor() as c:
        c.execute(sql)
        return c.fetchall()

print("=" * 72)
print("[1] 134 dev 上所有名字含 inspect 的表 (含大小写变体)")
print("=" * 72)
rows = q("""
    SELECT TABLE_NAME, TABLE_ROWS, ENGINE,
           ROUND((DATA_LENGTH+INDEX_LENGTH)/1024/1024, 2) AS mb,
           TABLE_COLLATION, CREATE_TIME, UPDATE_TIME
    FROM information_schema.TABLES
    WHERE TABLE_SCHEMA = DATABASE() AND LOWER(TABLE_NAME) LIKE '%%inspect%%'
    ORDER BY TABLE_NAME
""")
print("%-34s %10s %8s %8s  %s" % ("TABLE_NAME", "ROWS", "ENGINE", "MB", "COLLATION"))
for r in rows:
    print("%-34s %10s %8s %8s  %s" % (r[0], r[1], r[2], r[3], r[4]))
print("共 %d 张" % len(rows))

print()
print("=" * 72)
print("[2] 精确行数 (COUNT(*))")
print("=" * 72)
for r in rows:
    try:
        n = q("SELECT COUNT(*) FROM `%s`" % r[0])[0][0]
    except Exception as e:
        n = "ERR: %s" % e
    print("  %-34s %s" % (r[0], n))

print()
print("=" * 72)
print("[3] 外键依赖: 有没有别的表引用这 4 张表")
print("=" * 72)
fk = q("""
    SELECT TABLE_NAME, COLUMN_NAME, REFERENCED_TABLE_NAME, REFERENCED_COLUMN_NAME,
           CONSTRAINT_NAME
    FROM information_schema.KEY_COLUMN_USAGE
    WHERE TABLE_SCHEMA = DATABASE() AND REFERENCED_TABLE_NAME IS NOT NULL
      AND LOWER(REFERENCED_TABLE_NAME) LIKE '%%inspect%%'
""")
if not fk:
    print("  无任何外键引用 (可安全 DROP)")
for r in fk:
    print("  %s.%s -> %s.%s  (%s)" % r)

print()
print("=" * 72)
print("[4] 这 4 张表自己的外键 (DROP 顺序参考)")
print("=" * 72)
own = q("""
    SELECT TABLE_NAME, COLUMN_NAME, REFERENCED_TABLE_NAME, CONSTRAINT_NAME
    FROM information_schema.KEY_COLUMN_USAGE
    WHERE TABLE_SCHEMA = DATABASE() AND REFERENCED_TABLE_NAME IS NOT NULL
      AND LOWER(TABLE_NAME) LIKE '%%inspect%%'
""")
if not own:
    print("  无")
for r in own:
    print("  %s.%s -> %s  (%s)" % r)

print()
print("=" * 72)
print("[5] 触发器 / 视图 / 事件 是否引用")
print("=" * 72)
trg = q("""
    SELECT TRIGGER_NAME, EVENT_OBJECT_TABLE, EVENT_MANIPULATION
    FROM information_schema.TRIGGERS WHERE TRIGGER_SCHEMA = DATABASE()
""")
hits = [r for r in trg if any(k in (r[1] or "").lower() for k in ("inspect",))]
print("  触发器总数 =", len(trg), " 其中涉及 inspect 表 =", len(hits))
for r in hits:
    print("   ", r)

vw = q("""
    SELECT TABLE_NAME FROM information_schema.VIEWS WHERE TABLE_SCHEMA = DATABASE()
""")
vhits = [r[0] for r in vw if "inspect" in r[0].lower()]
print("  视图总数 =", len(vw), " 其中涉及 inspect =", vhits)

ev = q("""
    SELECT EVENT_NAME FROM information_schema.EVENTS WHERE EVENT_SCHEMA = DATABASE()
""")
print("  事件 =", ev)

print()
print("=" * 72)
print("[6] django_migrations 里 sql_inspect 的残留记录")
print("=" * 72)
m = q("""
    SELECT app, name FROM django_migrations
    WHERE app LIKE '%%sql_inspect%%' ORDER BY id
""")
print("  残留行数 =", len(m))
for r in m:
    print("   ", r)

print()
print("=" * 72)
print("[7] 当前库名 / 连接信息")
print("=" * 72)
print("  DATABASE() =", q("SELECT DATABASE()")[0][0])
print("  当前 Django app 是否还在 INSTALLED_APPS:")
from django.conf import settings
print("   ", "sql.extensions.sql_inspect.apps.SqlInspectConfig" in settings.INSTALLED_APPS)
