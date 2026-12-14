# -*- coding: utf-8 -*-
"""134 dev: 决定性实验 —— Doris 4.0.8 到底支不支持「只改 comment」的 MODIFY COLUMN

测 4 种:
  E1  MODIFY COLUMN c tinyint NOT NULL DEFAULT 0 COMMENT 'x'  -> 预期失败 (NOT NULL)
  E2  MODIFY COLUMN c tinyint COMMENT '新comment'              -> 预期成功 (只改 comment)
  E3  MODIFY COLUMN c tinyint NULL COMMENT 'x'                -> ?
  E4  ALTER 同时 ADD COLUMN + MODIFY COLUMN 是否允许            -> ?
另: 查 Doris information_schema 里该列的类型/注释怎么存
"""
import pymysql

from sql.models import Instance

_doris = Instance.objects.get(id=13)
_user, _pwd = _doris.get_username_password()
DORIS = dict(host=_doris.host, port=_doris.port, user=_user, password=_pwd, database="ods")
print("=== Doris 连接目标: %s:%s ===" % (DORIS["host"], DORIS["port"]))

conn = pymysql.connect(**DORIS)
cur = conn.cursor()
TB = "tmp_doris_modify_comment_probe"


def run(sql, label):
    try:
        cur.execute(sql)
        try:
            rows = cur.fetchall()
            print("  %-22s OK   %s" % (label, rows[:3] if rows else ""))
        except Exception:
            print("  %-22s OK   (无返回集)" % label)
        return True, ""
    except Exception as exc:
        msg = str(exc).replace("\n", " ")[:220]
        print("  %-22s FAIL %s" % (label, msg))
        return False, msg


print("=== Doris 版本 ===")
run("SELECT VERSION()", "version")

print("=== 准备临时表 (value column: tinyint nullable) ===")
run("DROP TABLE IF EXISTS `%s`" % TB, "drop")
run(
    """CREATE TABLE `%s` (
        `id` INT NOT NULL,
        `settle_status` TINYINT NULL DEFAULT "0" COMMENT "结算状态：0待结算/不可提现 1已结算/可提现",
        `amount` DECIMAL(20,4) NULL
    ) ENGINE=OLAP DUPLICATE KEY(`id`)
    DISTRIBUTED BY HASH(`id`) BUCKETS 1
    PROPERTIES ("replication_num" = "1")""" % TB,
    "create",
)

print("=== E1: MODIFY ... NOT NULL (预期失败) ===")
run(
    "ALTER TABLE `%s` MODIFY COLUMN `settle_status` TINYINT NOT NULL DEFAULT \"0\" "
    "COMMENT \"结算状态：0待结算/不可提现 1已结算/可提现 -1不可提现/不结算 2提现中 3已提现\"" % TB,
    "E1 NOT NULL",
)

print("=== E2: MODIFY 只带类型+comment (预期成功) ===")
run(
    "ALTER TABLE `%s` MODIFY COLUMN `settle_status` TINYINT "
    "COMMENT \"结算状态：0待结算/不可提现 1已结算/可提现 -1不可提现/不结算 2提现中 3已提现\"" % TB,
    "E2 type+comment",
)

print("=== E3: MODIFY 带 NULL ===")
run(
    "ALTER TABLE `%s` MODIFY COLUMN `settle_status` TINYINT NULL DEFAULT \"0\" "
    "COMMENT \"结算状态：0待结算/不可提现 1已结算/可提现\"" % TB,
    "E3 NULL",
)

print("=== E4: 一条 ALTER 同时 ADD COLUMN + MODIFY COLUMN ===")
run(
    "ALTER TABLE `%s` ADD COLUMN `newcol` INT NULL COMMENT \"新列\", "
    "MODIFY COLUMN `settle_status` TINYINT COMMENT \"E4 comment\"" % TB,
    "E4 add+modify",
)

print("=== 查改完之后的列定义 ===")
run(
    "SELECT COLUMN_NAME, DATA_TYPE, IS_NULLABLE, COLUMN_DEFAULT, COLUMN_COMMENT "
    "FROM information_schema.COLUMNS WHERE TABLE_SCHEMA='ods' AND TABLE_NAME='%s' "
    "ORDER BY ORDINAL_POSITION" % TB,
    "show columns",
)

print("=== 清理 ===")
run("DROP TABLE IF EXISTS `%s`" % TB, "drop temp")
conn.close()
print("=== DONE ===")
