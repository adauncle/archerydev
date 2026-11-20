# -*- coding: utf-8 -*-
"""DBA: Doris 同步支持 —— 参数化现状统计 (Doris 实例 + MySQL 源实例)。

跑法:
    DORIS_INST_ID=13 SRC_INST_ID=2 ... manage.py shell < /tmp/_doris_sync_stat.py    # 134 dev
    DORIS_INST_ID=39 SRC_INST_ID=5 ... manage.py shell < /tmp/_doris_sync_stat.py    # 110 prod

全程只读。
"""
import os
import re
from collections import Counter, defaultdict

import pymysql
from sql.models import Instance

DORIS_INST_ID = int(os.environ.get("DORIS_INST_ID", "39"))
SRC_INST_ID = int(os.environ.get("SRC_INST_ID", "5"))

doris_inst = Instance.objects.get(id=DORIS_INST_ID)
src_inst = Instance.objects.get(id=SRC_INST_ID)
print("Doris 实例 id=%s %s db_type=%s %s:%s"
      % (doris_inst.id, doris_inst.instance_name, doris_inst.db_type,
         doris_inst.host, doris_inst.port))
print("源库实例 id=%s %s db_type=%s %s:%s"
      % (src_inst.id, src_inst.instance_name, src_inst.db_type,
         src_inst.host, src_inst.port))
du, dp = doris_inst.get_username_password()
su, sp = src_inst.get_username_password()

# ---------- Doris 侧 ----------
conn = pymysql.connect(host=doris_inst.host, port=doris_inst.port, user=du, password=dp,
                        connect_timeout=8, autocommit=True, charset="utf8mb4")
doris_rows = []
try:
    with conn.cursor() as cur:
        cur.execute("SELECT VERSION()")
        print("Doris VERSION() = %s" % (cur.fetchone()[0],))
        cur.execute(
            "SELECT TABLE_SCHEMA, TABLE_NAME FROM information_schema.TABLES "
            "WHERE TABLE_TYPE='BASE TABLE' "
            "AND TABLE_SCHEMA NOT IN ('information_schema','__internal_schema','mysql') "
            "ORDER BY TABLE_SCHEMA, TABLE_NAME")
        doris_rows = cur.fetchall()
finally:
    conn.close()

by_db = defaultdict(list)
for schema, tname in doris_rows:
    by_db[schema].append(tname)

print("")
print("--- Doris 库 / 表数 / KEY 模型 ---")
model_by_table = {}
for schema, tl in by_db.items():
    conn = pymysql.connect(host=doris_inst.host, port=doris_inst.port, user=du, password=dp,
                            database=schema, connect_timeout=8, autocommit=True, charset="utf8mb4")
    try:
        with conn.cursor() as cur:
            for tname in tl:
                cur.execute("SHOW CREATE TABLE `%s`" % tname)
                r = cur.fetchone()
                m = re.search(r"(UNIQUE|DUPLICATE|AGGREGATE)\s+KEY", (r[1] if r else ""), re.I)
                model_by_table[(schema, tname)] = m.group(1).upper() if m else "?"
    finally:
        conn.close()
    cm = Counter(model_by_table[(schema, t)] for t in tl)
    print("  %-14s %4d 张  %s" % (schema, len(tl), dict(cm)))
print("  全库模型分布: %s" % dict(Counter(model_by_table.values())))

# ---------- 映射解析 ----------
parsed = {}
for schema, tname in doris_rows:
    m = re.match(r"^ods_(?:test_)?([a-z]+)_(.+?)_([a-z]{2,4})$", tname)
    if m:
        parsed[tname] = (m.group(1), m.group(2), m.group(3))
print("")
print("--- ods_* 表名解析 ---")
print("  可解析 %d / %d 张" % (len(parsed), len(doris_rows)))
print("  库前缀: %s" % sorted({v[0] for v in parsed.values()}))
print("  后缀  : %s" % dict(sorted(Counter(v[2] for v in parsed.values()).items())))

# ---------- 源库表 ----------
conn = pymysql.connect(host=src_inst.host, port=src_inst.port, user=su, password=sp,
                        connect_timeout=8, autocommit=True, charset="utf8mb4")
src = defaultdict(set)
try:
    with conn.cursor() as cur:
        cur.execute("SELECT TABLE_SCHEMA, TABLE_NAME FROM information_schema.TABLES "
                    "WHERE TABLE_TYPE='BASE TABLE'")
        for schema, tname in cur.fetchall():
            src[schema].add(tname)
finally:
    conn.close()

mid_index = {}
for db, ts in src.items():
    for t in ts:
        mid_index.setdefault(t, []).append(db)

hit, miss = [], []
for tname, (pre, mid, s) in parsed.items():
    dbs = mid_index.get(mid)
    if not dbs:
        miss.append((tname, mid))
    else:
        hit.append((tname, pre, mid, s, dbs))
print("")
print("--- 中段反查源库 ---")
print("  命中 %d / 未命中 %d / 多库同名 %d"
      % (len(hit), len(miss), sum(1 for h in hit if len(h[4]) > 1)))
if miss:
    print("  未命中样例:")
    for tname, mid in miss[:8]:
        print("    %-58s %s" % (tname, mid))

print("")
print("--- 库前缀 -> 源库 (DBA 配一次就够) ---")
prefix_db = defaultdict(Counter)
for tname, pre, mid, s, dbs in hit:
    for d in dbs:
        prefix_db[pre][d] += 1
for pre in sorted(prefix_db):
    print("  %-8s -> %s" % (pre, dict(prefix_db[pre])))

print("")
print("--- 源表 -> Doris 表 张数分布 ---")
cnt = Counter()
for tname, pre, mid, s, dbs in hit:
    for d in dbs:
        cnt[(d, mid)] += 1
print("  %s" % dict(sorted(Counter(cnt.values()).items())))
multi = [k for k, v in cnt.items() if v > 1]
for db, mid in multi[:6]:
    tl = sorted(t for t, p, m2, s, dbs in hit if db in dbs and m2 == mid)
    print("    %-30s -> %s" % ("%s.%s" % (db, mid), tl))

print("")
print("--- 源库覆盖度 ---")
total = sum(len(v) for v in src.values())
print("  源库表 %d 张, 有 Doris 对应 %d 张 (%.1f%%)" % (total, len(cnt), 100.0 * len(cnt) / max(total, 1)))

print("")
print("STAT_DONE")
