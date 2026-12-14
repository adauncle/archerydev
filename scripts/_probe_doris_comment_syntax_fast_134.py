# -*- coding: utf-8 -*-
"""134 dev: F 组实验快速版 (不等 schema change 完成, 只看语句是否被 Doris 接受)"""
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
        print("  %-34s OK" % label)
        return True
    except Exception as exc:
        print("  %-34s FAIL %s" % (label, str(exc).replace("\n", " ")[:160]))
        return False


def mk(tb, cols_sql):
    run("DROP TABLE IF EXISTS `%s`" % tb, "drop " + tb)
    run(
        "CREATE TABLE `%s` (`id` INT NOT NULL, %s) ENGINE=OLAP DUPLICATE KEY(`id`) "
        "DISTRIBUTED BY HASH(`id`) BUCKETS 1 PROPERTIES (\"replication_num\" = \"1\")" % (tb, cols_sql),
        "create " + tb)


print("=== F1: 列有 DEFAULT, 只改 comment (带 DEFAULT) ===")
TB = "tmp_f1"
mk(TB, "`settle_status` TINYINT NULL DEFAULT \"0\" COMMENT \"旧注释\"")
run("ALTER TABLE `%s` MODIFY COLUMN `settle_status` TINYINT DEFAULT \"0\" COMMENT \"新注释\"" % TB, "F1 带DEFAULT")

print("=== F2: 列无 DEFAULT, 只改 comment (省略 DEFAULT) ===")
TB = "tmp_f2"
mk(TB, "`amount` DECIMAL(20,4) NULL COMMENT \"旧注释\"")
run("ALTER TABLE `%s` MODIFY COLUMN `amount` DECIMAL(20,4) COMMENT \"新注释\"" % TB, "F2 省略DEFAULT")

print("=== F3: 列无 DEFAULT, 只改 comment (显式 DEFAULT NULL) ===")
TB = "tmp_f3"
mk(TB, "`amount` DECIMAL(20,4) NULL COMMENT \"旧注释\"")
run("ALTER TABLE `%s` MODIFY COLUMN `amount` DECIMAL(20,4) DEFAULT NULL COMMENT \"新注释\"" % TB, "F3 DEFAULT NULL")

print("=== F4: comment 完全相同 (预期 Nothing is changed) ===")
TB = "tmp_f4"
mk(TB, "`settle_status` TINYINT NULL DEFAULT \"0\" COMMENT \"同一个注释\"")
run("ALTER TABLE `%s` MODIFY COLUMN `settle_status` TINYINT DEFAULT \"0\" COMMENT \"同一个注释\"" % TB, "F4 完全相同")

print("=== F5: 带 NOT NULL (确认仍被拒) ===")
TB = "tmp_f5"
mk(TB, "`settle_status` TINYINT NULL DEFAULT \"0\" COMMENT \"旧注释\"")
run("ALTER TABLE `%s` MODIFY COLUMN `settle_status` TINYINT NOT NULL DEFAULT \"0\" COMMENT \"新注释\"" % TB, "F5 NOT NULL")

print("=== F6: DEFAULT 0 不带引号 ===")
TB = "tmp_f6"
mk(TB, "`settle_status` TINYINT NULL DEFAULT \"0\" COMMENT \"旧注释\"")
run("ALTER TABLE `%s` MODIFY COLUMN `settle_status` TINYINT DEFAULT 0 COMMENT \"新注释\"" % TB, "F6 DEFAULT 0")

print("=== F7: 生产真实形态 (tinyint + DEFAULT 0 + 同 comment, Doris 侧 default 为空) ===")
TB = "tmp_f7"
mk(TB, "`settle_status` TINYINT NULL COMMENT \"结算状态：0待结算/不可提现\"")
run("ALTER TABLE `%s` MODIFY COLUMN `settle_status` TINYINT COMMENT \"结算状态：0待结算/不可提现 -1不可提现/不结算\"" % TB, "F7 Doris侧无default")

print("=== F8: VARCHAR 列 + 源库 DEFAULT 0 的形态 ===")
TB = "tmp_f8"
mk(TB, "`note` VARCHAR(100) NULL COMMENT \"旧\"")
run("ALTER TABLE `%s` MODIFY COLUMN `note` VARCHAR(100) COMMENT \"新\"" % TB, "F8 varchar")

print("=== 清理 ===")
for tb in ("tmp_f1", "tmp_f2", "tmp_f3", "tmp_f4", "tmp_f5", "tmp_f6", "tmp_f7", "tmp_f8"):
    run("DROP TABLE IF EXISTS `%s`" % tb, "drop " + tb)
conn.close()
print("=== DONE ===")
