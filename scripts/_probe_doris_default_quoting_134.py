# -*- coding: utf-8 -*-
"""134 dev: G 组 —— Doris 默认值的引号形态 (决定生成的 MODIFY 语句怎么写 DEFAULT)"""
import pymysql

from sql.models import Instance

_d = Instance.objects.get(id=13)
_u, _p = _d.get_username_password()
conn = pymysql.connect(host=_d.host, port=_d.port, user=_u, password=_p,
                       database="ods", connect_timeout=5, autocommit=True, charset="utf8mb4")
cur = conn.cursor()


def run(sql, label):
    try:
        cur.execute(sql)
        try:
            rows = cur.fetchall()
            print("  %-30s OK   %s" % (label, rows[:2] if rows else ""))
        except Exception:
            print("  %-30s OK" % label)
        return True
    except Exception as exc:
        print("  %-30s FAIL %s" % (label, str(exc).replace("\n", " ")[:150]))
        return False


def mk(tb, cols_sql):
    run("DROP TABLE IF EXISTS `%s`" % tb, "drop " + tb)
    run(
        "CREATE TABLE `%s` (`id` INT NOT NULL, %s) ENGINE=OLAP DUPLICATE KEY(`id`) "
        "DISTRIBUTED BY HASH(`id`) BUCKETS 1 PROPERTIES (\"replication_num\" = \"1\")" % (tb, cols_sql),
        "create " + tb)


def show(tb, label):
    cur.execute(
        "SELECT COLUMN_NAME, DATA_TYPE, COLUMN_DEFAULT, COLUMN_COMMENT "
        "FROM information_schema.COLUMNS WHERE TABLE_SCHEMA='ods' AND TABLE_NAME=%s "
        "ORDER BY ORDINAL_POSITION", (tb,))
    print("     %s -> %s" % (label, cur.fetchall()))


print("=== G1: 列建为 DEFAULT 0 (数值), 用 DEFAULT \"0\" 改 comment ===")
TB = "tmp_g1"
mk(TB, "`c` TINYINT NULL DEFAULT 0 COMMENT \"旧\"")
show(TB, "建完")
run("ALTER TABLE `%s` MODIFY COLUMN `c` TINYINT DEFAULT \"0\" COMMENT \"新\"" % TB, "G1 数值列写字符串default")

print("=== G2: 列建为 DEFAULT \"0\" (字符串), 用 DEFAULT 0 改 comment ===")
TB = "tmp_g2"
mk(TB, "`c` TINYINT NULL DEFAULT \"0\" COMMENT \"旧\"")
show(TB, "建完")
run("ALTER TABLE `%s` MODIFY COLUMN `c` TINYINT DEFAULT 0 COMMENT \"新\"" % TB, "G2 字符串列写数值default")

print("=== G3: 列建为 DEFAULT \"abc\" (字符串) ===")
TB = "tmp_g3"
mk(TB, "`c` VARCHAR(50) NULL DEFAULT \"abc\" COMMENT \"旧\"")
show(TB, "建完")
run("ALTER TABLE `%s` MODIFY COLUMN `c` VARCHAR(50) DEFAULT \"abc\" COMMENT \"新\"" % TB, "G3 字符串default")

print("=== G4: SHOW CREATE TABLE 里默认值怎么渲染 ===")
TB = "tmp_g4"
mk(TB, "`c1` TINYINT NULL DEFAULT 0 COMMENT \"旧\", `c2` VARCHAR(50) NULL DEFAULT \"abc\" COMMENT \"旧2\"")
cur.execute("SHOW CREATE TABLE `%s`" % TB)
for r in cur.fetchall():
    print("     ", str(r[-1])[:600].replace("\n", " "))

print("=== 清理 (schema change 未完成的先跳过) ===")
for tb in ("tmp_g1", "tmp_g2", "tmp_g3", "tmp_g4"):
    run("DROP TABLE IF EXISTS `%s`" % tb, "drop " + tb)
conn.close()
print("=== DONE ===")
