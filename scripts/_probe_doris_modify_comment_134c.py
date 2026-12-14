# -*- coding: utf-8 -*-
"""134 dev: 每条测试用独立干净表 (避开 schema change 状态干扰) + 验证 comment 真落地"""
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
            print("  %-34s OK   %s" % (label, rows[:2] if rows else ""))
        except Exception:
            print("  %-34s OK   (无返回集)" % label)
        return True
    except Exception as exc:
        print("  %-34s FAIL %s" % (label, str(exc).replace("\n", " ")[:190]))
        return False


def mk(tb, extra_cols=""):
    run("DROP TABLE IF EXISTS `%s`" % tb, "drop " + tb)
    run(
        """CREATE TABLE `%s` (
            `id` INT NOT NULL,
            `settle_status` TINYINT NULL DEFAULT "0" COMMENT "结算状态：0待结算/不可提现 1已结算/可提现",
            `amount` DECIMAL(20,4) NULL,
            `note` VARCHAR(100) NULL COMMENT "备注列"%s
        ) ENGINE=OLAP DUPLICATE KEY(`id`)
        DISTRIBUTED BY HASH(`id`) BUCKETS 1
        PROPERTIES ("replication_num" = "1")""" % (tb, extra_cols),
        "create " + tb,
    )


def wait_normal(tb, timeout=90):
    """等 schema change 做完 (Doris: SHOW ALTER TABLE COLUMN 里没有进行中的任务)"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            cur.execute("SHOW ALTER TABLE COLUMN FROM `%s`" % tb)
            rows = cur.fetchall()
            running = [r for r in rows if "FINISHED" not in str(r[-1]).upper()]
            if not running:
                return True
        except Exception as exc:
            print("     [wait] %s" % str(exc)[:120])
        time.sleep(2)
    return False


def cols(tb):
    cur.execute(
        "SELECT COLUMN_NAME, DATA_TYPE, IS_NULLABLE, COLUMN_DEFAULT, COLUMN_COMMENT "
        "FROM information_schema.COLUMNS WHERE TABLE_SCHEMA='ods' AND TABLE_NAME=%s "
        "ORDER BY ORDINAL_POSITION", (tb,))
    return cur.fetchall()


print("=== A: ADD COLUMN + MODIFY COLUMN 混在一条 ALTER (干净表) ===")
TB1 = "tmp_doris_mix_probe"
mk(TB1)
run(
    "ALTER TABLE `%s` ADD COLUMN `newcol` INT NULL COMMENT \"新列\", "
    "MODIFY COLUMN `settle_status` TINYINT DEFAULT \"0\" COMMENT \"混合comment\"" % TB1,
    "A1 add+modify 混合",
)
print("     wait_normal =", wait_normal(TB1))
for c in cols(TB1):
    print("     ", c)

print("=== B: 无 DEFAULT 的列只改 comment (干净表) ===")
TB2 = "tmp_doris_nodefault_probe"
mk(TB2)
run(
    "ALTER TABLE `%s` MODIFY COLUMN `amount` DECIMAL(20,4) COMMENT \"金额列\"" % TB2,
    "B1 no-default col",
)
print("     wait_normal =", wait_normal(TB2))
for c in cols(TB2):
    print("     ", c)

print("=== C: comment 里带单引号 ===")
TB3 = "tmp_doris_quote_probe"
mk(TB3)
run(
    "ALTER TABLE `%s` MODIFY COLUMN `note` VARCHAR(100) COMMENT \"it's a note\"" % TB3,
    "C1 quote in comment",
)
print("     wait_normal =", wait_normal(TB3))
for c in cols(TB3):
    print("     ", c)

print("=== D: 只改 comment 后 comment 是否真落地 + schema change 期间再发 ALTER ===")
TB4 = "tmp_doris_comment_apply_probe"
mk(TB4)
run(
    "ALTER TABLE `%s` MODIFY COLUMN `settle_status` TINYINT DEFAULT \"0\" "
    "COMMENT \"结算状态：0待结算/不可提现 1已结算/可提现 -1不可提现/不结算 2提现中 3已提现\"" % TB4,
    "D1 comment change",
)
run(
    "ALTER TABLE `%s` ADD COLUMN `during` INT NULL" % TB4,
    "D2 变更期间再 ADD (预期被拒)",
)
print("     wait_normal =", wait_normal(TB4))
for c in cols(TB4):
    print("     ", c)

print("=== 清理 ===")
for tb in (TB1, TB2, TB3, TB4):
    run("DROP TABLE IF EXISTS `%s`" % tb, "drop " + tb)
conn.close()
print("=== DONE ===")
