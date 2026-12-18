# -*- coding: utf-8 -*-
"""134 dev: 在 MySQL 8.0 上复现 **gh-ost cut-over 的真实拓扑**, 验证 stats_expiry 修复是否成立。

为什么要专门做这个:
  - 110 prod instance 5 是 **MySQL 5.7**, 那边已经证明 expiry=0 能拿到实时值 (99.8% -> 16.5%)。
  - 但 134 dev 的 MySQL 是 **8.0.22**。8.0 的 I_S 统计来源与 5.7 不同
    (8.0 走 persistent stats / innodb_table_stats), 所以必须单独验证:
    **修复在 MySQL 8.0 上到底成不成立**。

复现的拓扑 = gh-ost 真正的动作:
  1. 建 t_old_src, 插少量行            (代表"回收前"的那张表)
  2. 读一次 I_S -> 缓存条目被填成"旧的小值"
  3. 建 t_new (影子表), 灌入大体量      (代表 gh-ost 复制出来的影子表)
  4. RENAME TABLE t_old_src TO t_old, t_new TO t
     (gh-ost cut-over 的原子换名)
  5. A/B 读同一张表 t:
       A. 默认读 (expiry=服务器默认 86400) => 应是**旧值** (缓存没刷新)
       B. 实时读 (expiry=0)                => 应是**新值**
     A 假高 / B 真值 => 证明修复在 8.0 上也成立

**两个场景都要跑**, 因为差别只在影子表要不要 ANALYZE:
  - 场景1 不 ANALYZE 影子表  => 真实 gh-ost 行为 (gh-ost 不做 ANALYZE TABLE)
  - 场景2 ANALYZE 影子表    => 对照组
  结论必须两个场景都成立, 否则说明 8.0 上"实时"其实来自持久化统计, 而非活数据。

只影响 134 dev 的 Archery 元数据库 (archery_prod 库) 里的临时表; 跑完全部 DROP。
"""
import os
import time

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "archery.settings")
django.setup()

import pymysql
from django.conf import settings

DB = settings.DATABASES["default"]
T_OLD = "_e2e_stats_old"
T_NEW = "_e2e_stats_new"
T_SRC = "_e2e_stats_src"
T_GONE = "_e2e_stats_gone"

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
    print("  %s %-40s -> %s" % ("·", label, rows[:show]))
    return rows


def read_size(tbl, expiry):
    """读某表的 DATA_LENGTH/INDEX_LENGTH/TABLE_ROWS。

    expiry="default" => SET SESSION ... = DEFAULT (回到服务器默认值)
    expiry=None      => 不动 session 变量
    expiry=int       => SET SESSION ... = 该值

    注意: SET SESSION 是**会话级**的, 一旦设成 0, 同一连接后续所有读都是实时的,
          所以"默认口径"必须显式写 = DEFAULT 才能复位, 否则 A/B 会串味。
    """
    if expiry == "default":
        cur.execute("SET SESSION information_schema_stats_expiry = DEFAULT")
    elif expiry is not None:
        cur.execute("SET SESSION information_schema_stats_expiry = %s", (expiry,))
    cur.execute(
        "SELECT t.DATA_LENGTH, t.INDEX_LENGTH, t.TABLE_ROWS FROM INFORMATION_SCHEMA.TABLES t "
        "WHERE t.TABLE_SCHEMA=DATABASE() AND t.TABLE_NAME=%s", (tbl,))
    row = cur.fetchone()
    return row if row else (None, None, None)


def wipe():
    for t in (T_OLD, T_NEW, T_SRC, T_GONE):
        cur.execute("DROP TABLE IF EXISTS `%s`" % t)


def scenario(tag, analyze_shadow):
    print()
    print("=" * 78)
    print("场景: %s" % tag)
    print("=" * 78)

    print("--- 1. 造 '回收前' 的老表 (小) ---")
    wipe()
    q("建老表", "CREATE TABLE `%s` (id INT PRIMARY KEY AUTO_INCREMENT, "
                "payload VARCHAR(200)) ENGINE=InnoDB" % T_SRC)
    q("插 10 行", "INSERT INTO `%s` (payload) VALUES " % T_SRC + ",".join(["('x')"] * 10))
    base = read_size(T_SRC, "default")
    print("  · 老表默认读: DATA_LENGTH=%s TABLE_ROWS=%s" % (base[0], base[2]))

    print("--- 2. 造 gh-ost 复制出来的影子表 (大) ---")
    q("建影子表", "CREATE TABLE `%s` LIKE `%s`" % (T_NEW, T_SRC))
    # 倍增插入必须先有种子行, 否则 FROM 自身是空集 => 插 0 行
    q("影子表种子行", "INSERT INTO `%s` (payload) VALUES " % T_NEW + ",".join(["('x')"] * 10))
    t0 = time.time()
    for _ in range(12):
        cur.execute("INSERT INTO `%s` (payload) SELECT REPEAT('y', 200) FROM `%s`" % (T_NEW, T_NEW))
    print("  · 倍增 12 次, 耗时 %.1fs" % (time.time() - t0))
    q("影子表真实行数", "SELECT COUNT(*) FROM `%s`" % T_NEW, show=1)
    if analyze_shadow:
        q("ANALYZE 影子表", "ANALYZE TABLE `%s`" % T_NEW)

    print("--- 3. gh-ost cut-over: 原子换名 ---")
    q("RENAME", "RENAME TABLE `%s` TO `%s`, `%s` TO `%s`" % (T_SRC, T_GONE, T_NEW, T_SRC))

    # 关键: 换名后**先读默认口径**。
    # 此刻 (schema, T_SRC) 这个缓存条目还填着"换名前的小值",
    # 而中途插一次 expiry=0 的读会把这个共享缓存刷新掉 => A/B 就串味了。
    print("--- 4. A/B: 同一张表, 只差 information_schema_stats_expiry ---")
    cached = read_size(T_SRC, "default")   # 服务器默认 (缓存)
    fresh = read_size(T_SRC, 0)            # 强制实时
    print("  · 默认读 (缓存)   : DATA_LENGTH=%s INDEX_LENGTH=%s TABLE_ROWS=%s" % cached)
    print("  · 实时读 (expiry=0): DATA_LENGTH=%s INDEX_LENGTH=%s TABLE_ROWS=%s" % fresh)
    ok(cached[0] == base[0],
       "[%s] 默认读是**换名前的旧值** (DATA_LENGTH=%s, 应等于 %s)" % (tag, cached[0], base[0]))
    ok(fresh[0] > base[0],
       "[%s] 实时读是**换名后的新值** (DATA_LENGTH=%s > 旧 %s)" % (tag, fresh[0], base[0]))
    ok(fresh[2] > cached[2],
       "[%s] TABLE_ROWS 也是新的 (缓存 %s -> 实时 %s)" % (tag, cached[2], fresh[2]))

    print("--- 5. 清理 ---")
    wipe()
    cur.execute("SELECT TABLE_NAME FROM INFORMATION_SCHEMA.TABLES "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME LIKE '_e2e_stats%%'")
    left = [r[0] for r in cur.fetchall()]
    ok(not left, "[%s] 临时表已删除, 无残留 (剩 %s)" % (tag, left or "无"))


try:
    print("=== 环境 ===")
    cur.execute("SELECT VERSION()")
    print("  · MySQL 版本: %s" % (cur.fetchone()[0],))
    cur.execute("SELECT @@information_schema_stats_expiry")
    print("  · 服务器默认 information_schema_stats_expiry = %s" % (cur.fetchone()[0],))

    # 场景1 放前面: 真实 gh-ost 行为 (不做 ANALYZE)
    scenario("影子表不 ANALYZE (= gh-ost 真实行为)", analyze_shadow=False)
    scenario("影子表 ANALYZE (对照组)", analyze_shadow=True)
finally:
    try:
        wipe()
    except Exception:
        pass
    cur.close()
    conn.close()

print()
print("=" * 78)
if fails:
    print("❌ %d 项不通过:" % len(fails))
    for f in fails:
        print("   - %s" % f)
    raise SystemExit(1)
print("✔ MySQL 8.0 上 gh-ost cut-over 拓扑复现 + 修复成立 (含'不 ANALYZE'真实场景)")
