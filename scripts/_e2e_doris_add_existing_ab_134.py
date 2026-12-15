# -*- coding: utf-8 -*-
"""134 dev 真 Doris: 「新增已存在列」幂等处理的 A/B 对照。

改动前 = 94f46d2 (已发布到 110 prod 的 AFTER 检测版, 无幂等处理)
改动后 = 当前工作区

场景 A: 一条 ALTER 里既有「已存在的列」又有「新列」
    改动前 -> Doris 拒 "Can not add column which already exists" -> **新列也一起加不上**(原子)
    改动后 -> 已存在的那列被跳过 -> 新列照常加上
场景 B: 目标表已有该列但注释不同
    改动前 -> Doris 拒
    改动后 -> 只同步注释 (Doris 支持只改 comment)

⚠ Doris 的 schema change 是**异步**的: ALTER 返回成功时变更还在 SCHEMA_CHANGE 状态,
  注释尚未生效 -> 断言前必须等 schema change 结束 (轮询), 删表前也要等。
"""
import importlib
import time

import pymysql

from sql.models import Instance
from sql.extensions.ddl_sync.services import sync_trigger as new_mod

old_mod = importlib.import_module("sql.extensions.ddl_sync.services.sync_trigger_old")

inst = Instance.objects.filter(db_type="doris").order_by("id").first()
user, password = inst.get_username_password()
conn = pymysql.connect(host=inst.host, port=inst.port, user=user, password=password,
                       database="db_test", charset="utf8mb4",
                       connect_timeout=10, autocommit=True, read_timeout=60)
TBL = "e2e_add_existing_ab"


def create():
    with conn.cursor() as cur:
        cur.execute("DROP TABLE IF EXISTS `%s`" % TBL)
        cur.execute(
            "CREATE TABLE `%s` ("
            "  `id` BIGINT NOT NULL,"
            "  `pay_mode` INT NULL COMMENT '原注释'"
            ") DUPLICATE KEY(`id`) DISTRIBUTED BY HASH(`id`) BUCKETS 1 "
            "PROPERTIES (\"replication_num\" = \"1\")" % TBL
        )


def drop():
    for _ in range(30):
        try:
            with conn.cursor() as cur:
                cur.execute("DROP TABLE IF EXISTS `%s`" % TBL)
            return True
        except Exception as exc:  # noqa: BLE001
            if "SCHEMA_CHANGE" in str(exc):
                time.sleep(2)
                continue
            raise
    return False


def run(sql, tag):
    print("--- %s" % tag)
    print("    %s" % sql)
    try:
        with conn.cursor() as cur:
            cur.execute(sql)
        print("    => Doris 接受 (OK)")
        return "OK", ""
    except Exception as exc:  # noqa: BLE001
        err = str(exc).replace("\n", " ")[:240]
        print("    => Doris 拒绝: %s" % err)
        return "ERR", err


def cols():
    with conn.cursor() as cur:
        cur.execute("SHOW COLUMNS FROM `%s`" % TBL)
        return [(r[0], r[1]) for r in cur.fetchall()]


def comment_of(name):
    with conn.cursor() as cur:
        cur.execute(
            "SELECT COLUMN_COMMENT FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA='db_test' AND TABLE_NAME=%s AND COLUMN_NAME=%s",
            (TBL, name))
        row = cur.fetchone()
        return row[0] if row else None


def wait_comment(name, expect, timeout=90):
    """等 schema change 结束 (Doris 的 ALTER 是异步的)。"""
    deadline = time.time() + timeout
    got = comment_of(name)
    while got != expect and time.time() < deadline:
        time.sleep(2)
        got = comment_of(name)
    return got


def real_fetcher():
    """按真 Doris 表结构取列定义 (类型走 SHOW COLUMNS, 注释走 information_schema)。"""
    cache = {}

    def fetch(target_table, column):
        if target_table not in cache:
            with conn.cursor() as cur:
                cur.execute("SHOW COLUMNS FROM `%s`" % target_table)
                cols_def = {}
                for row in cur.fetchall():
                    cols_def[row[0]] = {"type": row[1], "has_default": row[4] is not None,
                                        "default": row[4], "comment": ""}
            with conn.cursor() as cur2:
                cur2.execute(
                    "SELECT COLUMN_NAME, COLUMN_COMMENT FROM information_schema.COLUMNS "
                    "WHERE TABLE_SCHEMA='db_test' AND TABLE_NAME=%s", (target_table,))
                for name, comment in cur2.fetchall():
                    if name in cols_def:
                        cols_def[name]["comment"] = comment or ""
            cache[target_table] = cols_def
        cols_def = cache[target_table]
        if column not in cols_def:
            return False
        return cols_def[column]

    return fetch


def translate(mod, coldef, tag, with_meta=True):
    kw = {"meta_fetcher": real_fetcher()} if with_meta else {}
    res = mod._convert_doris_add_column(coldef, TBL, **kw)
    print("=== %s ===" % tag)
    print("    sql  = %s" % (res["sql"] or "(不生成语句)"))
    print("    note = %s" % (res.get("note") or "(空)"))
    print("    already_existing = %s" % (res.get("already_existing"),))
    return res


STMT_A = ("ADD COLUMN `pay_mode` INT NULL, "
          "ADD COLUMN `newcol` BIGINT DEFAULT NULL")
STMT_B = "ADD COLUMN `pay_mode` INT NULL COMMENT '新注释'"

try:
    # ================= 场景 A =================
    print("=========== 场景 A: 同一条 ALTER 里「已存在的列」+「新列」 ===========")
    create()
    old_a = translate(old_mod, STMT_A, "改动前 翻译结果", with_meta=False)
    new_a = translate(new_mod, STMT_A, "改动后 翻译结果")

    drop()
    create()
    rc_old, err_old = run(old_a["sql"], "A. 改动前")
    cols_old = cols()
    print("    列 = %s" % cols_old)

    drop()
    create()
    rc_new, err_new = run(new_a["sql"], "B. 改动后")
    cols_new = cols()
    print("    列 = %s" % cols_new)

    print("=== 场景 A 结论 ===")
    print("### 改动前 = %s (%s)" % (rc_old, err_old))
    print("### 改动后 = %s (%s)" % (rc_new, err_new))
    print("### 改动前 newcol 落地 = %s" % ("newcol" in [c for c, _t in cols_old]))
    print("### 改动后 newcol 落地 = %s" % ("newcol" in [c for c, _t in cols_new]))
    assert rc_old == "ERR", "改动前应该被 Doris 拒"
    assert "newcol" not in [c for c, _t in cols_old], "改动前应当整条回滚"
    assert rc_new == "OK", "改动后应该被 Doris 接受"
    assert "newcol" in [c for c, _t in cols_new], "改动后新列应当落地"

    # ================= 场景 B =================
    print("=========== 场景 B: 目标表已有该列, 注释不同 -> 只同步注释 ===========")
    drop()
    create()
    old_b = translate(old_mod, STMT_B, "改动前 翻译结果", with_meta=False)
    new_b = translate(new_mod, STMT_B, "改动后 翻译结果")

    drop()
    create()
    rc_old_b, err_old_b = run(old_b["sql"], "C. 改动前")
    print("    注释 = %r" % comment_of("pay_mode"))

    drop()
    create()
    rc_new_b, err_new_b = run(new_b["sql"], "D. 改动后")
    got = wait_comment("pay_mode", "新注释")
    print("    注释 (等 schema change 结束) = %r" % got)

    print("=== 场景 B 结论 ===")
    print("### 改动前 = %s (%s)" % (rc_old_b, err_old_b))
    print("### 改动后 = %s (%s)" % (rc_new_b, err_new_b))
    print("### 改动后 pay_mode 注释 = %r" % got)
    assert rc_old_b == "ERR", "改动前应该被 Doris 拒"
    assert rc_new_b == "OK", "改动后应该被 Doris 接受"
    assert got == "新注释", "改动后注释应被同步 (实际 %r)" % got
    print("### A/B 成立: 改动前被拒(整条回滚), 改动后跳过已存在列 / 只同步注释")
finally:
    ok = drop()
    conn.close()
    print("### 测试表清理: %s" % ("已删除" if ok else "**删除失败(可能仍在 SCHEMA_CHANGE)**"))
