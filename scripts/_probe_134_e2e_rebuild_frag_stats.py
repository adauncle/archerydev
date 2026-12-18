# -*- coding: utf-8 -*-
"""134 dev 端到端: 真跑一次 gh-ost 碎片回收, 看**列表页**显示的碎片率准不准。

要回答的问题 (8.0 vs 5.7 的关键差异):
  MySQL 8.0 的 I_S 统计走 persistent stats, 且 8.0 的 RENAME 会把持久化统计行一起改名
  => gh-ost cut-over 后, 新表继承的是**影子表**的统计
  => 如果影子表没 ANALYZE 过, DATA_LENGTH 会远小于真实值 => 碎片率虚高
  (5.7 上则是活数据重算 => 准确)

流程 (全在 134 dev, 只动一张自建的临时表):
  1. 造一张有碎片的表 (插 20 万行, 删掉一半)
  2. 记录回收前: I_S 统计(缓存/实时) + .ibd 文件大小 + 真实行数
  3. 用**产品自己的** gh-ost 命令行 (runner.build_ghost_command) 真跑一次回收
  4. 记录回收后: 同上三项 + **列表视图 rebuild_list 实际返回的碎片率**
  5. ANALYZE 一次拿到**基准真值**, 对比列表显示值
  6. 清理临时表 (含 gh-ost 残留的 _gho/_del)
"""
import json
import os
import subprocess
import sys
import time

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "archery.settings")
django.setup()

import pymysql

import sql.extensions.ddl_gh_ost.views as v
from sql.extensions.ddl_gh_ost.models import DdlGhostTask
from sql.extensions.ddl_gh_ost.services.runner import build_ghost_command
from sql.models import Instance, Users

DB = "archery"
TBL = "_e2e_frag_t"
ROWS = 100000
fails = []


def ok(cond, msg):
    print(("  ✔ " if cond else "  ❌ ") + msg)
    if not cond:
        fails.append(msg)


inst = Instance.objects.get(pk=1)          # dev 的 archery 实例 (172.20.2.134:3306)
user, pwd, (host, port) = v._get_creds(inst)

conn = pymysql.connect(host=host, port=port, user=user, password=pwd,
                       database=DB, connect_timeout=10, autocommit=True)
cur = conn.cursor()


def q(label, sql, args=None, show=4):
    cur.execute(sql, args)
    rows = cur.fetchall()
    print("  · %-34s -> %s" % (label, rows[:show]))
    return rows


def read_stats(expiry):
    """读 I_S 统计; expiry='default' 复位到服务器默认, 0 = 强制实时。"""
    if expiry == "default":
        cur.execute("SET SESSION information_schema_stats_expiry = DEFAULT")
    else:
        cur.execute("SET SESSION information_schema_stats_expiry = %s", (expiry,))
    cur.execute("SELECT DATA_LENGTH, INDEX_LENGTH, TABLE_ROWS FROM INFORMATION_SCHEMA.TABLES "
                "WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s", (DB, TBL))
    row = cur.fetchone()
    return row if row else (None, None, None)


def read_ibd():
    cur.execute("SELECT FILE_SIZE FROM INFORMATION_SCHEMA.INNODB_TABLESPACES WHERE NAME=%s",
                ("%s/%s" % (DB, TBL),))
    row = cur.fetchone()
    return row[0] if row else None


def frag_pct(d, i, fs):
    if not fs or d is None:
        return None
    free = max(0, fs - (d or 0) - (i or 0))
    return free / fs * 100


def _read_list_pct():
    """走**产品的** rebuild_list 视图, 返回这张表在列表里显示的碎片率。"""
    su = Users.objects.filter(is_superuser=True, is_active=True).order_by("id").first()
    from django.test import RequestFactory
    rf = RequestFactory()
    view = v.rebuild_list.__wrapped__.__wrapped__
    req = rf.get("/gh_ost/rebuild/list/", {"instance_id": "1", "sort_by": "data_free",
                                           "sort_dir": "desc"})
    req.user = su
    resp = view(req)
    body = json.loads(resp.content.decode("utf-8"))
    for t in body.get("tables") or []:
        if t.get("db") == DB and t.get("table") == TBL:
            print("      [列表] free=%s MB size=%s MB 碎片率=%s%%" % (
                t.get("data_free_mb"), t.get("size_mb"), t.get("data_free_pct")))
            return t.get("data_free_pct")
    print("      [列表] 没找到 %s.%s" % (DB, TBL))
    return None


def snapshot(tag):
    a = read_stats("default")
    b = read_stats(0)
    fs = read_ibd()
    print("  [%s] 缓存口径: D=%-12s I=%-10s ROWS=%-10s 碎片率=%s" % (
        tag, a[0], a[1], a[2], ("%.1f%%" % frag_pct(a[0], a[1], fs)) if fs else "?"))
    print("  [%s] 实时口径: D=%-12s I=%-10s ROWS=%-10s 碎片率=%s" % (
        tag, b[0], b[1], b[2], ("%.1f%%" % frag_pct(b[0], b[1], fs)) if fs else "?"))
    print("  [%s] .ibd 文件大小(活): %s" % (tag, fs))
    return a, b, fs


try:
    print("=" * 78)
    print("0. 环境")
    print("=" * 78)
    cur.execute("SELECT VERSION()")
    print("  · 目标 MySQL: %s" % (cur.fetchone()[0],))
    cur.execute("SELECT @@information_schema_stats_expiry")
    print("  · 服务器默认 information_schema_stats_expiry = %s" % (cur.fetchone()[0],))
    bin_path = getattr(django.conf.settings, "CUSTOM_GH_OST_BIN", "/usr/local/bin/gh-ost")
    print("  · gh-ost 二进制: %s (存在=%s)" % (bin_path, os.path.exists(bin_path)))
    if not os.path.exists(bin_path):
        print("❌ gh-ost 不存在, 结束")
        raise SystemExit(1)

    print()
    print("=" * 78)
    print("1. 造一张有碎片的表")
    print("=" * 78)
    for suffix in ("", "_gho", "_del", "_old"):
        cur.execute("DROP TABLE IF EXISTS `%s%s`" % (TBL, suffix))
    q("建表", "CREATE TABLE `%s` (id INT PRIMARY KEY AUTO_INCREMENT, "
              "payload VARCHAR(200)) ENGINE=InnoDB" % TBL)
    print("  · 灌 %d 行 ..." % ROWS)
    t0 = time.time()
    # 注意: **不要用 INSERT ... SELECT FROM 自身 做倍增** ——
    # 种子 1000 行再倍增 199 次 = 1000 * 2^199 行, 会把磁盘灌爆 (12-17 踩过这个坑)。
    # 这里老老实实一批一批插, 行数严格可控。
    batch = ",".join(["('x')"] * 1000)
    done = 0
    for _ in range(ROWS // 1000):
        cur.execute("INSERT INTO `%s` (payload) VALUES %s" % (TBL, batch))
        done += 1000
    print("  · 灌完 %d 行, %.1fs" % (done, time.time() - t0))
    q("删一半 (制造碎片)", "DELETE FROM `%s` WHERE id %% 2 = 0" % TBL)
    q("真实行数", "SELECT COUNT(*) FROM `%s`" % TBL, show=1)
    q("ANALYZE (让统计跟上)", "ANALYZE TABLE `%s`" % TBL)

    print()
    print("=" * 78)
    print("2. 回收前")
    print("=" * 78)
    before_a, before_b, before_fs = snapshot("前")

    print()
    print("=" * 78)
    print("3. 真跑 gh-ost 回收 (产品自己的命令行)")
    print("=" * 78)
    task = DdlGhostTask(task_type="rebuild", db_name=DB, table_name=TBL,
                         target_table="%s.%s" % (DB, TBL), workflow=None,
                         max_load_threads_running=30,
                         rebuilt_alter_full="ENGINE=InnoDB")
    cmd = build_ghost_command(task, instance=inst, rebuild_mode=True)
    print("  · 命令: %s" % " ".join([c for c in cmd if "password" not in c.lower()]))
    log_path = "/tmp/_e2e_frag_t_ghost.log"
    t0 = time.time()
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    cost = time.time() - t0
    print("  · gh-ost 退出码=%s, 耗时 %.1fs" % (proc.returncode, cost))
    tail = (proc.stdout or "").strip().splitlines()[-12:]
    for line in tail:
        print("    | %s" % line[:160])
    if proc.returncode != 0:
        print("  · stderr 末尾:")
        for line in (proc.stderr or "").strip().splitlines()[-15:]:
            print("    ! %s" % line[:160])
        ok(False, "gh-ost 成功退出 (rc=%s)" % proc.returncode)
        raise SystemExit(1)
    ok(True, "gh-ost 回收成功 (rc=0, %.1fs)" % cost)

    print()
    print("=" * 78)
    print("4. 回收后 (未刷新统计) —— 复现用户看到的现象")
    print("=" * 78)
    q("真实行数 (校验数据无损)", "SELECT COUNT(*) FROM `%s`" % TBL, show=1)
    after_a, after_b, after_fs = snapshot("后")
    shown_before = _read_list_pct()
    print("  · 列表视图此时显示的碎片率: %s%%" % shown_before)

    print()
    print("=" * 78)
    print("5. 调用产品新加的 refresh_stats_after_rebuild (ANALYZE 刷新统计)")
    print("=" * 78)
    from sql.extensions.ddl_gh_ost.services.rebuild import refresh_stats_after_rebuild
    res = refresh_stats_after_rebuild(task, inst)
    print("  · 返回: %s" % res)
    ok(res.get("ok"), "统计刷新成功 (ANALYZE TABLE)")

    print()
    print("=" * 78)
    print("6. 刷新后")
    print("=" * 78)
    ref_a = read_stats("default")
    ref_b = read_stats(0)
    ref_fs = read_ibd()
    print("  · 刷新后 缓存口径: D=%s ROWS=%s" % (ref_a[0], ref_a[2]))
    print("  · 刷新后 实时口径: D=%s ROWS=%s .ibd=%s" % (ref_b[0], ref_b[2], ref_fs))
    shown_after = _read_list_pct()
    print("  · 列表视图此时显示的碎片率: %s%%" % shown_after)
    truth = frag_pct(ref_b[0], ref_b[1], ref_fs)
    print("  · 实时口径算出的碎片率: %.1f%%" % truth)
    ok(shown_after is not None and abs(shown_after - truth) <= 2,
       "刷新后列表显示值与实时口径一致 (%s%% vs %.1f%%)" % (shown_after, truth))
    ok(shown_before is not None and shown_after is not None
       and abs(shown_before - shown_after) > 1,
       "刷新前后列表显示值确实变了 (%s%% -> %s%%)" % (shown_before, shown_after))

    print()
    print("=" * 78)
    print("7. 结论")
    print("=" * 78)
    if before_fs and after_fs:
        print("  · 回收前 .ibd: %s -> 回收后 .ibd: %s" % (before_fs, after_fs))
        if after_fs < before_fs:
            print("  · .ibd 变化: 收缩 %.1f%%" % ((1 - after_fs / before_fs) * 100))
        else:
            print("  · .ibd 变化: 未收缩")
    print("  · 8.0 persistent stats 证据: 回收后立即读 D=%s, 刷新后 D=%s"
          % (after_b[0], ref_b[0]))
    if after_b[0] and ref_b[0] and after_b[0] < ref_b[0] / 2:
        print("  · ⚠️  回收后不刷新统计, DATA_LENGTH 只有刷新后的 %.1f%% => 碎片率虚高"
              % (after_b[0] / ref_b[0] * 100))
    else:
        print("  · ✔ 刷新后统计跟上")

    print()
    print("  -- 8.0 persistent stats 的证据 --")
    print("  · 回收后立即读(实时口径) D=%s, ANALYZE 后 D=%s" % (after_b[0], ref_b[0]))
    if after_b[0] and ref_b[0] and after_b[0] < ref_b[0] / 2:
        print("  · ⚠️  8.0 上回收后统计**没跟上**: DATA_LENGTH 只有 ANALYZE 后的 %.1f%%"
              % (after_b[0] / ref_b[0] * 100))
        print("     => 碎片率会**虚高** (8.0 的 persistent stats 继承了影子表的旧统计)")
    else:
        print("  · ✔ 8.0 上回收后统计跟上了")

finally:
    print()
    print("清理临时表 ...")
    try:
        for suffix in ("", "_gho", "_del", "_old"):
            cur.execute("DROP TABLE IF EXISTS `%s%s`" % (TBL, suffix))
        cur.execute("SELECT TABLE_NAME FROM INFORMATION_SCHEMA.TABLES "
                    "WHERE TABLE_SCHEMA=%s AND TABLE_NAME LIKE '%%_e2e_frag%%'", (DB,))
        left = [r[0] for r in cur.fetchall()]
        print("  · 残留: %s" % (left or "无"))
        ok(not left, "临时表已清理干净")
    except Exception as e:  # noqa: BLE001
        print("  · 清理异常: %s" % e)
    cur.close()
    conn.close()

print()
print("=" * 78)
if fails:
    print("❌ %d 项不通过:" % len(fails))
    for f in fails:
        print("   - %s" % f)
    raise SystemExit(1)
print("✔ dev 端到端 gh-ost 回收 + 碎片率核对完成")
