# -*- coding: utf-8 -*-
"""DBA: Doris 能力矩阵补测 2 —— DELETE+LIMIT 语义 / DROP COLUMN / DUPLICATE KEY 表。

跑法: cd /opt/archery/prod && venv/bin/python /tmp/_doris_cap_probe2.py
只碰自造靶子表, 跑完 DROP。
"""
import pymysql

DB = "db_test"
U = "ddl_sync_cap_probe2_u"     # UNIQUE KEY 表
D = "ddl_sync_cap_probe2_d"     # DUPLICATE KEY 表

conn = pymysql.connect(host="127.0.0.1", port=9030, user="root", password="",
                        connect_timeout=8, autocommit=True, charset="utf8mb4")
conn.select_db(DB)
cur = conn.cursor()


def run(sql, label):
    try:
        cur.execute(sql)
        rows = cur.fetchall() if cur.description else []
        print("  [OK   ] %-30s %s" % (label, (rows[:3] if rows else "")))
        return True
    except Exception as exc:
        print("  [FAIL ] %-30s %s" % (label, str(exc)[:140].replace("\n", " ")))
        return False


def count(tbl):
    cur.execute("SELECT COUNT(*) FROM `%s`" % tbl)
    return cur.fetchone()[0]


print("=" * 74)
print("1. DELETE + LIMIT 语义 (MySQL 删 1 行, Doris 会不会删光?)")
print("=" * 74)
run("DROP TABLE IF EXISTS `%s`" % U, "清理")
run("CREATE TABLE `%s` (`id` bigint NOT NULL, `v` int NULL) ENGINE=OLAP "
    "UNIQUE KEY(`id`) DISTRIBUTED BY HASH(`id`) BUCKETS 3" % U, "建 UNIQUE KEY 表")
run("INSERT INTO `%s` VALUES (1,10),(2,20),(3,30),(4,40),(5,50)" % U, "灌 5 行")
print("  初始行数 = %d" % count(U))
run("DELETE FROM `%s` WHERE `id` >= 2 LIMIT 1" % U, "DELETE ... WHERE id>=2 LIMIT 1")
after = count(U)
print("  ★ 执行后行数 = %d" % after)
if after == 4:
    print("  → LIMIT 被尊重 (只删 1 行) —— 但 MySQL 语义仍是 '任意 1 行', 不同源会删到不同行")
elif after <= 1:
    print("  → ★★ LIMIT 被忽略, 命中行全删 —— MySQL 源同步过来会多删, 危险!")
else:
    print("  → 行为异常, 行数 = %d" % after)

print("")
print("=" * 74)
print("2. DROP COLUMN / FIRST / 位置语义")
print("=" * 74)
run("ALTER TABLE `%s` ADD COLUMN tmpcol INT NULL" % U, "先加一列")
run("ALTER TABLE `%s` DROP COLUMN tmpcol" % U, "DROP COLUMN (存在的列)")
run("ALTER TABLE `%s` ADD COLUMN firstcol INT NULL FIRST" % U, "ADD COLUMN FIRST")
run("ALTER TABLE `%s` ADD COLUMN afterid INT NULL AFTER `id`" % U, "ADD COLUMN AFTER key 列")
run("ALTER TABLE `%s` ADD COLUMN cmt INT NULL COMMENT '中文注释'" % U, "ADD COLUMN 中文 COMMENT")
run("ALTER TABLE `%s` ADD COLUMN `dflt` datetime NULL DEFAULT CURRENT_TIMESTAMP" % U,
    "ADD COLUMN DEFAULT CURRENT_TIMESTAMP")

print("")
print("=" * 74)
print("3. DUPLICATE KEY 表: DELETE / ADD COLUMN 支不支持")
print("=" * 74)
run("DROP TABLE IF EXISTS `%s`" % D, "清理")
run("CREATE TABLE `%s` (`id` bigint NOT NULL, `v` int NULL) ENGINE=OLAP "
    "DUPLICATE KEY(`id`) DISTRIBUTED BY HASH(`id`) BUCKETS 3" % D, "建 DUPLICATE KEY 表")
run("INSERT INTO `%s` VALUES (1,10),(2,20)" % D, "灌 2 行")
run("DELETE FROM `%s` WHERE `id` = 1" % D, "DUPLICATE 表 DELETE")
run("ALTER TABLE `%s` ADD COLUMN dc INT NULL" % D, "DUPLICATE 表 ADD COLUMN")
print("  DUPLICATE 表剩余行数 = %d" % count(D))

print("")
print("=" * 74)
print("4. 清理")
print("=" * 74)
run("DROP TABLE IF EXISTS `%s`" % U, "DROP UNIQUE 靶子表")
run("DROP TABLE IF EXISTS `%s`" % D, "DROP DUPLICATE 靶子表")

print("")
print("CAP_PROBE2_DONE")
