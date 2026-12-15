# -*- coding: utf-8 -*-
"""134 dev 真 Doris: AFTER 引用检测的 A/B 对照 (改动前 vs 改动后)。

改动前 = 备份锚点里的旧版 sync_trigger.py (以 sync_trigger_old 放进包里 import)
改动后 = 当前工作区的 sync_trigger.py

用例用**生产同款列名** (equity_servicefee_id), 形态是产品负责人指出的那种:
    一条 ALTER 里, 前一个子句 AFTER 引用了**后面**子句才 ADD 的列。
"""
import importlib

import pymysql

from sql.models import Instance
from sql.extensions.ddl_sync.services import sync_trigger as new_mod

old_mod = importlib.import_module(
    "sql.extensions.ddl_sync.services.sync_trigger_old")

# 产品负责人指出的形态: AFTER 引用了本语句**后面**才 ADD 的列
STMT = (
    "ALTER TABLE `t1` "
    "ADD COLUMN `service_fee_discount` VARCHAR(512) DEFAULT NULL "
    "COMMENT '服务费折扣JSON' AFTER `equity_servicefee_id`, "
    "ADD COLUMN `equity_servicefee_id` BIGINT DEFAULT NULL "
    "COMMENT '关联权益服务费配置信息ID' AFTER `service_strategy_id`"
)

inst = Instance.objects.filter(db_type="doris").order_by("id").first()
user, password = inst.get_username_password()
conn = pymysql.connect(host=inst.host, port=inst.port, user=user, password=password,
                       database="db_test", charset="utf8mb4",
                       connect_timeout=10, autocommit=True, read_timeout=60)
TBL = "e2e_after_ref_ab"


def create():
    with conn.cursor() as cur:
        cur.execute("DROP TABLE IF EXISTS `%s`" % TBL)
        cur.execute(
            "CREATE TABLE `%s` ("
            "  `id` BIGINT NOT NULL,"
            "  `pay_mode` INT NULL,"
            "  `service_strategy_id` BIGINT NULL"
            ") DUPLICATE KEY(`id`) DISTRIBUTED BY HASH(`id`) BUCKETS 1 "
            "PROPERTIES (\"replication_num\" = \"1\")" % TBL
        )


def drop():
    with conn.cursor() as cur:
        cur.execute("DROP TABLE IF EXISTS `%s`" % TBL)


def run(sql, tag):
    print("--- %s" % tag)
    print("    %s" % sql)
    try:
        with conn.cursor() as cur:
            cur.execute(sql)
        print("    => Doris 接受 (OK)")
        return "OK", None
    except Exception as exc:  # noqa: BLE001
        print("    => Doris 拒绝: %s" % str(exc).replace("\n", " ")[:240])
        return "ERR", str(exc).replace("\n", " ")[:240]


def cols():
    with conn.cursor() as cur:
        cur.execute("SHOW COLUMNS FROM `%s`" % TBL)
        return [r[0] for r in cur.fetchall()]


def translate(mod, tag):
    items = mod._extract_doris_statements(STMT)
    assert len(items) == 1 and items[0]["kind"] == "add_column", items
    res = mod._convert_doris_add_column(items[0]["coldef"], TBL)
    print("=== %s 翻译结果 ===" % tag)
    print("    sql  = %s" % res["sql"])
    print("    note = %s" % (res.get("note") or "(空)"))
    return res


try:
    old_res = translate(old_mod, "改动前 (旧版翻译层)")
    new_res = translate(new_mod, "改动后 (新版翻译层)")

    print("=========== A/B: 打到真 Doris ===========")
    create()
    rc_old, err_old = run(old_res["sql"], "A. 改动前")
    cols_old = cols()
    print("    列 = %s" % cols_old)

    # 改动前失败 -> 整条回滚, 表结构没变; 复原后跑改动后
    drop()
    create()
    rc_new, err_new = run(new_res["sql"], "B. 改动后")
    cols_new = cols()
    print("    列 = %s" % cols_new)

    print("=========== 结论 ===========")
    print("### 改动前 Doris = %s (%s)" % (rc_old, err_old))
    print("### 改动后 Doris = %s (%s)" % (rc_new, err_new))
    print("### 改动前列落地 = %s" % ("service_fee_discount" in cols_old))
    print("### 改动后列落地 = %s" % ("service_fee_discount" in cols_new))
    print("### 改动后 equity_servicefee_id 落地 = %s"
          % ("equity_servicefee_id" in cols_new))
    assert rc_old == "ERR", "改动前应该被 Doris 拒 (A/B 前提不成立)"
    assert rc_new == "OK", "改动后应该被 Doris 接受"
    assert "service_fee_discount" in cols_new
    assert "equity_servicefee_id" in cols_new
    print("### A/B 成立: 改动前被拒且列没落地, 改动后被接受且列落地")
finally:
    drop()
    conn.close()
    print("### 测试表已清理")
