# -*- coding: utf-8 -*-
"""DBA: Doris 语句能力矩阵实测 (134 dev 本地 Doris, 靶子表用完即删)。

跑法: cd /opt/archery/prod && venv/bin/python /tmp/_doris_cap_probe.py

只碰自己造的 db_test.ddl_sync_cap_probe, 跑完 DROP 掉。
"""
import pymysql

DB = "db_test"
TBL = "ddl_sync_cap_probe"

conn = pymysql.connect(host="127.0.0.1", port=9030, user="root", password="",
                        connect_timeout=8, autocommit=True, charset="utf8mb4")
conn.select_db(DB)
cur = conn.cursor()


def run(sql, label):
    try:
        cur.execute(sql)
        rows = cur.fetchall() if cur.description else []
        print("  [OK   ] %-28s %s" % (label, (rows[:3] if rows else "")))
        return True
    except Exception as exc:
        msg = str(exc)
        print("  [FAIL ] %-28s %s" % (label, msg[:150].replace("\n", " ")))
        return False


print("=" * 74)
print("0. 版本")
print("=" * 74)
run("SHOW FRONTENDS", "show frontends")
try:
    cur.execute("SHOW FRONTENDS")
    cols = [d[0] for d in cur.description]
    r = cur.fetchone()
    if r and "Version" in cols:
        print("   Doris 版本 = %s" % r[cols.index("Version")])
except Exception as exc:
    print("   取版本失败: %s" % exc)

print("")
print("=" * 74)
print("1. 造靶子表 (UNIQUE KEY 模型)")
print("=" * 74)
run("DROP TABLE IF EXISTS `%s`" % TBL, "清理上一轮")
run(
    "CREATE TABLE `%s` ("
    "`id` bigint NOT NULL, "
    "`name` varchar(64) NULL, "
    "`amt` int NULL"
    ") ENGINE=OLAP "
    "UNIQUE KEY(`id`) "
    "DISTRIBUTED BY HASH(`id`) BUCKETS 3 "
    "PROPERTIES (\"replication_num\" = \"1\")" % TBL,
    "CREATE TABLE UNIQUE KEY",
)
run("INSERT INTO `%s` VALUES (1,'a',10),(2,'b',20),(3,'c',30)" % TBL, "灌 3 行")

print("")
print("=" * 74)
print("2. ADD COLUMN 能力矩阵 (Doris 同步要放行的核心语句)")
print("=" * 74)
run("ALTER TABLE `%s` ADD COLUMN c1 INT NULL" % TBL, "ADD COLUMN 裸")
run("ALTER TABLE `%s` ADD COLUMN c2 INT NULL COMMENT '带注释'" % TBL, "ADD COLUMN + COMMENT")
run("ALTER TABLE `%s` ADD COLUMN c3 INT NULL AFTER `name`" % TBL, "ADD COLUMN + AFTER")
run("ALTER TABLE `%s` ADD COLUMN c4 INT NULL FIRST" % TBL, "ADD COLUMN + FIRST")
run("ALTER TABLE `%s` ADD COLUMN c5 INT NOT NULL DEFAULT 0" % TBL, "ADD COLUMN + NOT NULL/DEFAULT")
run("ALTER TABLE `%s` ADD COLUMN c6 INT, ALGORITHM=INPLACE, LOCK=NONE" % TBL,
    "ADD COLUMN + ALGORITHM/LOCK (MySQL 专有)")
run("ALTER TABLE `%s` ADD COLUMN c7 INT, ENGINE=InnoDB" % TBL,
    "ADD COLUMN + ENGINE= (MySQL 专有)")
run("ALTER TABLE `%s` ADD COLUMN c8 INT, ROW_FORMAT=COMPRESSED" % TBL,
    "ADD COLUMN + ROW_FORMAT (MySQL 专有)")
run("ALTER TABLE `%s` ADD COLUMN c9 INT, DEFAULT CHARSET=utf8mb4" % TBL,
    "ADD COLUMN + CHARSET (MySQL 专有)")
run("ALTER TABLE `%s` ADD COLUMN `c10` INT" % TBL, "ADD COLUMN 反引号列名")
run("ALTER TABLE `%s` ADD `c11` INT" % TBL, "ADD 不带 COLUMN 关键字")

print("")
print("=" * 74)
print("3. Doris 不支持 / 语义不同的语句 (应跳过同步的那些)")
print("=" * 74)
run("ALTER TABLE `%s` ADD INDEX idx_c1 (`c1`)" % TBL, "ADD INDEX (MySQL 二级索引)")
run("CREATE INDEX idx_c2 ON `%s` (`c1`)" % TBL, "CREATE INDEX (MySQL 二级索引)")
run("ALTER TABLE `%s` DROP INDEX idx_c1" % TBL, "DROP INDEX")
run("ALTER TABLE `%s` DROP COLUMN c11" % TBL, "DROP COLUMN")
run("ALTER TABLE `%s` MODIFY COLUMN `name` varchar(128) NULL" % TBL, "MODIFY COLUMN")
run("ALTER TABLE `%s` CHANGE COLUMN `name` `name2` varchar(64) NULL" % TBL, "CHANGE COLUMN")
run("ALTER TABLE `%s` RENAME COLUMN `name2` TO `name`" % TBL, "RENAME COLUMN")
run("ALTER TABLE `%s` COMMENT '整表注释'" % TBL, "ALTER TABLE ... COMMENT")

print("")
print("=" * 74)
print("4. DELETE 能力矩阵 (Doris 同步要放行的第二个语句)")
print("=" * 74)
run("DELETE FROM `%s` WHERE `id` = 999" % TBL, "DELETE 删不存在的行")
run("DELETE FROM `%s` WHERE `id` = 3" % TBL, "DELETE 按 KEY 列删")
run("DELETE FROM `%s` WHERE `name` = 'b'" % TBL, "DELETE 按非 KEY 列删")
run("DELETE FROM `%s` WHERE `id` = 2 LIMIT 1" % TBL, "DELETE + LIMIT (MySQL 专有)")
run("DELETE FROM `%s`" % TBL, "DELETE 无 WHERE")
run("UPDATE `%s` SET `amt` = 99 WHERE `id` = 1" % TBL, "UPDATE (Doris 支持吗)")
run("SELECT COUNT(*) FROM `%s`" % TBL, "剩余行数")

print("")
print("=" * 74)
print("5. 表最终形态")
print("=" * 74)
try:
    cur.execute("SHOW CREATE TABLE `%s`" % TBL)
    ddl = cur.fetchone()[1]
    for line in ddl.splitlines():
        print("   %s" % line.strip())
except Exception as exc:
    print("   失败: %s" % exc)

print("")
print("=" * 74)
print("6. 清理靶子表")
print("=" * 74)
run("DROP TABLE IF EXISTS `%s`" % TBL, "DROP 靶子表")

print("")
print("CAP_PROBE_DONE")
