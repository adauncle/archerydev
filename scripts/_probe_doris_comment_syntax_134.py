# -*- coding: utf-8 -*-
"""134 dev: F 组实验 —— 「只改 comment」语句的精确写法 (每条独立干净表)"""
import time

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
            print("  %-36s OK   %s" % (label, rows[:2] if rows else ""))
        except Exception:
            print("  %-36s OK   (无返回集)" % label)
        return True
    except Exception as exc:
        print("  %-36s FAIL %s" % (label, str(exc).replace("\n", " ")[:170]))
        return False


def mk(tb, cols_sql):
    run("DROP TABLE IF EXISTS `%s`" % tb, "drop " + tb)
    run(
        "CREATE TABLE `%s` (`id` INT NOT NULL, %s) ENGINE=OLAP DUPLICATE KEY(`id`) "
        "DISTRIBUTED BY HASH(`id`) BUCKETS 1 PROPERTIES (\"replication_num\" = \"1\")" % (tb, cols_sql),
        "create " + tb)


def wait_finish(tb, timeout=90):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            cur.execute("SHOW ALTER TABLE COLUMN FROM `%s`" % tb)
            rows = cur.fetchall()
            if not [r for r in rows if "FINISHED" not in str(r[-1]).upper()]:
                return True
        except Exception:
            pass
        time.sleep(2)
    return False


def cols(tb):
    cur.execute(
        "SELECT COLUMN_NAME, DATA_TYPE, IS_NULLABLE, COLUMN_DEFAULT, COLUMN_COMMENT "
        "FROM information_schema.COLUMNS WHERE TABLE_SCHEMA='ods' AND TABLE_NAME=%s "
        "ORDER BY ORDINAL_POSITION", (tb,))
    return cur.fetchall()


print("=== F1: 列有 DEFAULT, 只改 comment (必须带 DEFAULT) ===")
TB = "tmp_f1"
mk(TB, "`settle_status` TINYINT NULL DEFAULT \"0\" COMMENT \"旧注释\"")
run("ALTER TABLE `%s` MODIFY COLUMN `settle_status` TINYINT DEFAULT \"0\" COMMENT \"新注释\"" % TB, "F1")
print("     wait =", wait_finish(TB))
for c in cols(TB):
    print("     ", c)

print("=== F2: 列无 DEFAULT, 只改 comment (省略 DEFAULT) ===")
TB = "tmp_f2"
mk(TB, "`amount` DECIMAL(20,4) NULL COMMENT \"旧注释\"")
run("ALTER TABLE `%s` MODIFY COLUMN `amount` DECIMAL(20,4) COMMENT \"新注释\"" % TB, "F2")
print("     wait =", wait_finish(TB))
for c in cols(TB):
    print("     ", c)

print("=== F3: 列无 DEFAULT, 只改 comment (显式 DEFAULT NULL) ===")
TB = "tmp_f3"
mk(TB, "`amount` DECIMAL(20,4) NULL COMMENT \"旧注释\"")
run("ALTER TABLE `%s` MODIFY COLUMN `amount` DECIMAL(20,4) DEFAULT NULL COMMENT \"新注释\"" % TB, "F3")
print("     wait =", wait_finish(TB))
for c in cols(TB):
    print("     ", c)

print("=== F4: comment 完全相同 (应报 Nothing is changed) ===")
TB = "tmp_f4"
mk(TB, "`settle_status` TINYINT NULL DEFAULT \"0\" COMMENT \"同一个注释\"")
run("ALTER TABLE `%s` MODIFY COLUMN `settle_status` TINYINT DEFAULT \"0\" COMMENT \"同一个注释\"" % TB, "F4")

print("=== F5: 带 NOT NULL 的 (确认仍被拒) ===")
TB = "tmp_f5"
mk(TB, "`settle_status` TINYINT NULL DEFAULT \"0\" COMMENT \"旧注释\"")
run("ALTER TABLE `%s` MODIFY COLUMN `settle_status` TINYINT NOT NULL DEFAULT \"0\" COMMENT \"新注释\"" % TB, "F5")

print("=== F6: MySQL 风格 DEFAULT 0 (不带引号) ===")
TB = "tmp_f6"
mk(TB, "`settle_status` TINYINT NULL DEFAULT \"0\" COMMENT \"旧注释\"")
run("ALTER TABLE `%s` MODIFY COLUMN `settle_status` TINYINT DEFAULT 0 COMMENT \"新注释\"" % TB, "F6")
print("     wait =", wait_finish(TB))
for c in cols(TB):
    print("     ", c)

print("=== 清理 ===")
for tb in ("tmp_f1", "tmp_f2", "tmp_f3", "tmp_f4", "tmp_f5", "tmp_f6"):
    run("DROP TABLE IF EXISTS `%s`" % tb, "drop " + tb)
conn.close()
print("=== DONE ===")
