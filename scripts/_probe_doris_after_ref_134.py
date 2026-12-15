# -*- coding: utf-8 -*-
"""134 dev 真 Doris: AFTER 引用的行为矩阵 (A/B 证据用)。

T1  AFTER 指向**后面子句才 ADD** 的列  -> Doris 拒?
T2  AFTER 指向**目标表压根没有**的列    -> Doris 拒?
T3  不带 AFTER (追加到末尾)             -> Doris 接受?
T4  AFTER 指向**已存在**的列            -> Doris 接受?
T5  AFTER 指向**前面子句才 ADD** 的列    -> Doris 接受? (顺序依赖)
T6  ADD 一个**已存在**的列              -> Doris 拒? (幂等性, 供遗留记录)
T7  MODIFY COLUMN ... AFTER <不存在列>  -> Doris 拒? (注释同步路径会不会带 AFTER)
"""
import pymysql

from sql.models import Instance

inst = Instance.objects.filter(db_type="doris").order_by("id").first()
user, password = inst.get_username_password()
conn = pymysql.connect(host=inst.host, port=inst.port, user=user, password=password,
                       database="db_test", charset="utf8mb4",
                       connect_timeout=10, autocommit=True, read_timeout=60)
BASE = "e2e_after_ref_test"


def create(tbl, extra=""):
    with conn.cursor() as cur:
        cur.execute("DROP TABLE IF EXISTS `%s`" % tbl)
        cur.execute(
            "CREATE TABLE `%s` ("
            "  `id` BIGINT NOT NULL,"
            "  `pay_mode` INT NULL,"
            "  `service_strategy_id` BIGINT NULL%s"
            ") DUPLICATE KEY(`id`) DISTRIBUTED BY HASH(`id`) BUCKETS 1 "
            "PROPERTIES (\"replication_num\" = \"1\")" % (tbl, extra)
        )


def drop(tbl):
    with conn.cursor() as cur:
        cur.execute("DROP TABLE IF EXISTS `%s`" % tbl)


def run(sql, tag):
    print("--- %s" % tag)
    print("    %s" % sql)
    try:
        with conn.cursor() as cur:
            cur.execute(sql)
        print("    => Doris 接受 (OK)")
        return "OK"
    except Exception as exc:  # noqa: BLE001
        print("    => Doris 拒绝: %s" % str(exc).replace("\n", " ")[:240])
        return "ERR"


def cols(tbl):
    with conn.cursor() as cur:
        cur.execute("SHOW COLUMNS FROM `%s`" % tbl)
        return [r[0] for r in cur.fetchall()]


res = {}
try:
    t = BASE + "_t1"
    create(t)
    res["T1"] = run("ALTER TABLE `%s` ADD COLUMN `c1` BIGINT DEFAULT NULL AFTER `c2`, "
                     "ADD COLUMN `c2` BIGINT DEFAULT NULL" % t,
                     "T1 AFTER 指向后面子句才 ADD 的列")
    print("    列 = %s" % cols(t))
    drop(t)

    t = BASE + "_t2"
    create(t)
    res["T2"] = run("ALTER TABLE `%s` ADD COLUMN `c1` BIGINT DEFAULT NULL AFTER `no_such_col`" % t,
                     "T2 AFTER 指向目标表没有的列")
    print("    列 = %s" % cols(t))
    drop(t)

    t = BASE + "_t3"
    create(t)
    res["T3"] = run("ALTER TABLE `%s` ADD COLUMN `c1` BIGINT DEFAULT NULL" % t,
                     "T3 不带 AFTER (追加到末尾)")
    print("    列 = %s" % cols(t))
    drop(t)

    t = BASE + "_t4"
    create(t)
    res["T4"] = run("ALTER TABLE `%s` ADD COLUMN `c1` BIGINT DEFAULT NULL AFTER `service_strategy_id`" % t,
                     "T4 AFTER 指向已存在的列")
    print("    列 = %s" % cols(t))
    drop(t)

    t = BASE + "_t5"
    create(t)
    res["T5"] = run("ALTER TABLE `%s` ADD COLUMN `c2` BIGINT DEFAULT NULL AFTER `service_strategy_id`, "
                     "ADD COLUMN `c1` BIGINT DEFAULT NULL AFTER `c2`" % t,
                     "T5 AFTER 指向前面子句才 ADD 的列 (顺序依赖, 应接受)")
    print("    列 = %s" % cols(t))
    drop(t)

    t = BASE + "_t6"
    create(t)
    res["T6"] = run("ALTER TABLE `%s` ADD COLUMN `pay_mode` INT NULL" % t,
                     "T6 ADD 一个已存在的列 (幂等性)")
    print("    列 = %s" % cols(t))
    drop(t)

    t = BASE + "_t7"
    create(t)
    res["T7"] = run("ALTER TABLE `%s` MODIFY COLUMN `pay_mode` INT NULL COMMENT 'x' AFTER `no_such_col`" % t,
                     "T7 MODIFY COLUMN 带 AFTER 指向不存在的列")
    print("    列 = %s" % cols(t))
    drop(t)

    print("=========== 结论 ===========")
    for k in sorted(res):
        print("### %s = %s" % (k, res[k]))
finally:
    for suffix in ("_t1", "_t2", "_t3", "_t4", "_t5", "_t6", "_t7"):
        try:
            drop(BASE + suffix)
        except Exception:  # noqa: BLE001, S110
            pass
    conn.close()
    print("### 测试表已清理")
