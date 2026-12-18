# -*- coding: utf-8 -*-
"""134 dev 确定性 A/B: 证明 information_schema_stats_expiry 会让 I_S 统计**停在旧值**。

背景: 110 prod 上碎片回收完成后重新拉列表, 碎片率还是回收前的旧值。
      根因 = MySQL 8.0 的 I_S 统计默认走数据字典缓存 (information_schema_stats_expiry
      默认 86400 秒 = 24 小时), 回收后缓存没刷新。

本探针在 134 dev 上**可复现地**造出这个场景:
  1. 建一张**全新**的小表, 插少量行 -> 读一次 I_S
     (全新表 => 该表的缓存条目此刻被填成"小")
  2. 再把体量涨上去 (倍增插入)
  3. 默认读 (expiry=服务器默认 86400) -> 应仍是**旧的小值** (缓存)
  4. 实时读 (expiry=0)               -> 应是**新的大值**
  5. 清理: DROP 测试表, 确认无残留

注意: 之前这脚本用 `INSERT INTO t ... WITH RECURSIVE ...` 造数据,
      但 MySQL 里 WITH 子句与 INSERT 目标表的组合在这个写法下会报
      1051 Unknown table => 改成**倍增插入** (INSERT ... SELECT ... FROM 自身),
      没有任何语法风险。

只影响 134 dev 的 Archery 元数据库 (archery_prod 库); 跑完 DROP 掉测试表。
"""
import os
import time

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "archery.settings")
django.setup()

import pymysql
from django.conf import settings

DB = settings.DATABASES["default"]
TBL = "_e2e_stats_expiry_probe"

fails = []


def ok(cond, msg):
    print(("  ✔ " if cond else "  ❌ ") + msg)
    if not cond:
        fails.append(msg)


conn = pymysql.connect(host=DB["HOST"], port=int(DB["PORT"] or 3306),
                       user=DB["USER"], password=DB["PASSWORD"],
                       database=DB["NAME"],
                       connect_timeout=10, autocommit=True)
cur = conn.cursor()


def q(label, sql, show=4, args=None):
    cur.execute(sql, args)
    rows = cur.fetchall()
    print("  %s %-38s -> %s" % ("·", label, rows[:show]))
    return rows


def read_size(expiry):
    """读测试表的 DATA_LENGTH。

    expiry="default" => SET SESSION ... = DEFAULT (复位到服务器默认)
    expiry=int       => SET SESSION ... = 该值
    注意 SET SESSION 是会话级的, 设成 0 之后同一连接所有读都是实时的,
    所以"默认口径"必须显式写 = DEFAULT 才能复位, 否则 A/B 会串味。
    """
    if expiry == "default":
        cur.execute("SET SESSION information_schema_stats_expiry = DEFAULT")
    elif expiry is not None:
        cur.execute("SET SESSION information_schema_stats_expiry = %s", (expiry,))
    cur.execute(
        "SELECT t.DATA_LENGTH, t.INDEX_LENGTH, t.TABLE_ROWS FROM INFORMATION_SCHEMA.TABLES t "
        "WHERE t.TABLE_SCHEMA=DATABASE() AND t.TABLE_NAME=%s", (TBL,))
    row = cur.fetchone()
    return row if row else (None, None, None)


try:
    print("=== 0. 准备 (全新表, 保证该表缓存条目此刻为空) ===")
    q("清理旧表", "DROP TABLE IF EXISTS `%s`" % TBL)
    q("建表", "CREATE TABLE `%s` (id INT PRIMARY KEY AUTO_INCREMENT, "
              "payload VARCHAR(200)) ENGINE=InnoDB" % TBL)
    q("插少量行", "INSERT INTO `%s` (payload) VALUES " % TBL
      + ",".join(["('x')"] * 10))
    q("第一次读 (让统计被缓存成'小')",
      "SELECT DATA_LENGTH, TABLE_ROWS FROM INFORMATION_SCHEMA.TABLES "
      "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='%s'" % TBL)

    print()
    print("=== 1. 把体量涨上去 (倍增插入, 无 CTE) ===")
    t0 = time.time()
    for i in range(12):
        cur.execute("INSERT INTO `%s` (payload) SELECT REPEAT('y', 200) FROM `%s`" % (TBL, TBL))
    print("  · 倍增 12 次, 耗时 %.1fs" % (time.time() - t0))
    q("真实行数", "SELECT COUNT(*) FROM `%s`" % TBL, show=1)
    q("真实数据量(字节)", "SELECT SUM(LENGTH(payload)+8) FROM `%s`" % TBL, show=1)

    print()
    print("=== 2. A/B: 只差 information_schema_stats_expiry ===")
    cur.execute("SELECT @@information_schema_stats_expiry")
    print("  · 服务器默认 information_schema_stats_expiry = %s" % (cur.fetchone()[0],))
    cached = read_size("default")   # 显式复位到服务器默认
    fresh = read_size(0)            # 强制实时
    print("  · 默认读 (缓存)     : DATA_LENGTH=%s INDEX_LENGTH=%s TABLE_ROWS=%s" % cached)
    print("  · 实时读 (expiry=0): DATA_LENGTH=%s INDEX_LENGTH=%s TABLE_ROWS=%s" % fresh)
    ok(cached[0] < 100000, "默认读拿到的是**旧的小值** (DATA_LENGTH=%s)" % (cached[0],))
    ok(fresh[2] > cached[2] * 10,
       "实时读的 TABLE_ROWS 是新值 (%s vs 缓存 %s) => I_S 缓存确实在挡" % (fresh[2], cached[2]))
    # MySQL 8.0 的 I_S 统计走 persistent stats: 普通 INSERT 之后 DATA_LENGTH
    # **不会**跟着涨 (只有行数估算 TABLE_ROWS 会更新), 必须 ANALYZE 才刷新。
    ok(fresh[0] < 100000,
       "8.0 上实时读的 DATA_LENGTH 仍是旧值 (%s) => persistent stats 没跟上, "
       "**必须 ANALYZE TABLE** 才能拿到真实已用字节" % (fresh[0],))

    print()
    print("=== 2.1 ANALYZE 之后, DATA_LENGTH 才跟上 ===")
    q("ANALYZE", "ANALYZE TABLE `%s`" % TBL)
    after_analyze = read_size(0)
    print("  · ANALYZE 后实时读: DATA_LENGTH=%s INDEX_LENGTH=%s TABLE_ROWS=%s" % after_analyze)
    ok(after_analyze[0] > 100000,
       "ANALYZE 后 DATA_LENGTH 变成真值 (%s)" % (after_analyze[0],))

    print()
    print("=== 3. 清理 ===")
    q("DROP 测试表", "DROP TABLE `%s`" % TBL)
    cur.execute("SELECT COUNT(*) FROM INFORMATION_SCHEMA.TABLES "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=%s", (TBL,))
    left = cur.fetchone()[0]
    ok(left == 0, "测试表已删除, 无残留 (剩 %s 行)" % left)
finally:
    cur.close()
    conn.close()

print()
print("=" * 78)
if fails:
    print("❌ %d 项不通过:" % len(fails))
    for f in fails:
        print("   - %s" % f)
    raise SystemExit(1)
print("✔ information_schema_stats_expiry 的缓存效应已在 dev 上确定性复现")
