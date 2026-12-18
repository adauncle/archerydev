# -*- coding: utf-8 -*-
"""110 prod: 给 12-17 那批**已经回收过**的表补刷统计 (ANALYZE TABLE)。

背景: 这批表是在"回收成功后自动 ANALYZE"上线**之前**回收的,
      persistent stats 还是回收前那一版 => 碎片回收列表显示的碎片率不是真值。
      补一次 ANALYZE 把统计刷成真的, 列表立刻显示真值。

用**产品自己的** refresh_stats_after_rebuild() 逐张跑 (与线上一模一样的代码路径),
逐张记录前后对比:
  - .ibd 文件大小 (ANALYZE 不该动它, 变了就说明有问题)
  - DATA_LENGTH / INDEX_LENGTH / TABLE_ROWS (实时口径)
  - 列表口径的碎片率 free = max(0, ibd - D - I) / ibd

只重算统计, **不删数据、不改数据、不删表**。
"""
import os
import time
from datetime import date

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "archery.settings")
django.setup()

import pymysql

import sql.extensions.ddl_gh_ost.views as v
from sql.extensions.ddl_gh_ost.models import DdlGhostTask
from sql.extensions.ddl_gh_ost.services.rebuild import refresh_stats_after_rebuild
from sql.models import Instance

SINCE = date(2026, 12, 17)

tasks = list(DdlGhostTask.objects.filter(task_type="rebuild", status="success")
             .filter(finished_at__date__gte=SINCE).order_by("id"))
print("待补刷: %s 张 (12-17 起成功的 rebuild 任务)" % len(tasks))

by_inst = {}
for t in tasks:
    by_inst.setdefault(t.instance_id, []).append(t)

ok_n = fail_n = 0
changed = []

for iid, ts in by_inst.items():
    inst = Instance.objects.filter(pk=iid).first()
    if inst is None:
        print("  ! 实例 #%s 不存在, 跳过" % iid)
        continue
    user, pwd, (host, port) = v._get_creds(inst)
    conn = pymysql.connect(host=host, port=port, user=user, password=pwd,
                           connect_timeout=10, read_timeout=900, write_timeout=900,
                           autocommit=True)
    cur = conn.cursor()

    def read(t):
        cur.execute("SET SESSION information_schema_stats_expiry = 0")
        cur.execute("SELECT DATA_LENGTH, INDEX_LENGTH, TABLE_ROWS "
                    "FROM INFORMATION_SCHEMA.TABLES "
                    "WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s", (t.db_name, t.table_name))
        row = cur.fetchone() or (0, 0, 0)
        cur.execute("SELECT FILE_SIZE FROM INFORMATION_SCHEMA.INNODB_TABLESPACES "
                    "WHERE NAME=%s", ("%s/%s" % (t.db_name, t.table_name),))
        r2 = cur.fetchone()
        fs = r2[0] if r2 else None
        return row[0] or 0, row[1] or 0, row[2] or 0, fs

    def pct(d, i, fs):
        if not fs:
            return None
        return max(0, fs - d - i) / fs * 100

    for t in ts:
        d0, i0, r0, fs0 = read(t)
        p0 = pct(d0, i0, fs0)
        t0 = time.time()
        res = refresh_stats_after_rebuild(t, inst)
        cost = time.time() - t0
        d1, i1, r1, fs1 = read(t)
        p1 = pct(d1, i1, fs1)
        flag = ""
        if res.get("ok"):
            ok_n += 1
            if p0 is not None and p1 is not None and abs(p1 - p0) > 0.05:
                flag = " <- 碎片率变了"
                changed.append((t.id, "%s.%s" % (t.db_name, t.table_name), p0, p1))
        else:
            fail_n += 1
        print("  task#%-4s %-52s ANALYZE=%-5s %5.1fs  D %s->%s  ibd %s->%s  碎片率 %s->%s%s" % (
            t.id, "%s.%s" % (t.db_name, t.table_name),
            "OK" if res.get("ok") else "FAIL", cost,
            d0, d1, fs0, fs1,
            ("%.1f%%" % p0) if p0 is not None else "?",
            ("%.1f%%" % p1) if p1 is not None else "?",
            flag))
        if not res.get("ok"):
            print("        错误: %s" % (res.get("msg") or "")[:200])

    cur.close()
    conn.close()

print()
print("=" * 78)
print("完成: 成功 %s 张, 失败 %s 张" % (ok_n, fail_n))
print("碎片率发生变化的表: %s 张" % len(changed))
for tid, name, p0, p1 in changed:
    print("  task#%-4s %-52s %.1f%% -> %.1f%%" % (tid, name, p0, p1))
