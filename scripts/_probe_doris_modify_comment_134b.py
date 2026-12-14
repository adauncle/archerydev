# -*- coding: utf-8 -*-
"""134 dev: 续测 —— 「只改 comment」的正确写法 (E5~E8)"""
import pymysql

from sql.models import Instance

_d = Instance.objects.get(id=13)
_u, _p = _d.get_username_password()
conn = pymysql.connect(host=_d.host, port=_d.port, user=_u, password=_p,
                       database="ods", connect_timeout=5, autocommit=True, charset="utf8mb4")
cur = conn.cursor()
TB = "tmp_doris_modify_comment_probe2"


def run(sql, label):
    try:
        cur.execute(sql)
        try:
            rows = cur.fetchall()
            print("  %-30s OK   %s" % (label, rows[:3] if rows else ""))
        except Exception:
            print("  %-30s OK   (无返回集)" % label)
        return True
    except Exception as exc:
        print("  %-30s FAIL %s" % (label, str(exc).replace("\n", " ")[:200]))
        return False


run("DROP TABLE IF EXISTS `%s`" % TB, "drop")
run(
    """CREATE TABLE `%s` (
        `id` INT NOT NULL,
        `settle_status` TINYINT NULL DEFAULT "0" COMMENT "结算状态：0待结算/不可提现 1已结算/可提现",
        `amount` DECIMAL(20,4) NULL,
        `note` VARCHAR(100) NULL COMMENT "备注列"
    ) ENGINE=OLAP DUPLICATE KEY(`id`)
    DISTRIBUTED BY HASH(`id`) BUCKETS 1
    PROPERTIES ("replication_num" = "1")""" % TB,
    "create",
)

print("=== E5: 只改 comment, 带当前 type + 当前 DEFAULT ===")
run(
    "ALTER TABLE `%s` MODIFY COLUMN `settle_status` TINYINT DEFAULT \"0\" "
    "COMMENT \"结算状态：0待结算/不可提现 1已结算/可提现 -1不可提现/不结算 2提现中 3已提现\"" % TB,
    "E5 type+default+comment",
)

print("=== E6: 无 DEFAULT 的列, 只改 comment (省略 DEFAULT) ===")
run(
    "ALTER TABLE `%s` MODIFY COLUMN `amount` DECIMAL(20,4) COMMENT \"金额列\"" % TB,
    "E6 no-default col",
)

print("=== E7: varchar 列只改 comment ===")
run(
    "ALTER TABLE `%s` MODIFY COLUMN `note` VARCHAR(100) COMMENT \"备注列(新)\"" % TB,
    "E7 varchar col",
)

print("=== E8: 一条 ALTER 里 ADD COLUMN + MODIFY COLUMN ===")
run(
    "ALTER TABLE `%s` ADD COLUMN `newcol` INT NULL COMMENT \"新列\", "
    "MODIFY COLUMN `settle_status` TINYINT DEFAULT \"0\" COMMENT \"E8 comment\"" % TB,
    "E8 add+modify mixed",
)

print("=== E9: 改完后的列定义 ===")
run(
    "SELECT COLUMN_NAME, DATA_TYPE, IS_NULLABLE, COLUMN_DEFAULT, COLUMN_COMMENT "
    "FROM information_schema.COLUMNS WHERE TABLE_SCHEMA='ods' AND TABLE_NAME='%s' "
    "ORDER BY ORDINAL_POSITION" % TB,
    "show columns",
)

print("=== E10: COMMENT 里的单引号怎么写 ===")
run(
    "ALTER TABLE `%s` MODIFY COLUMN `note` VARCHAR(100) DEFAULT NULL "
    "COMMENT \"it's a note\"" % TB,
    "E10 quote in comment",
)

run("DROP TABLE IF EXISTS `%s`" % TB, "drop temp")
conn.close()
print("=== DONE ===")
