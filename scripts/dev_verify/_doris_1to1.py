# -*- coding: utf-8 -*-
"""DBA: Doris 同步支持 —— 只看 ods 库, 确认「源表 -> Doris 表」是否真 1:1。

跑法: cd /dbdata/archery_v114_c9236a0 && \
      PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell < /tmp/_doris_1to1.py

全程只读。
"""
import re
from collections import Counter, defaultdict

import pymysql
from sql.models import Instance

doris_inst = Instance.objects.get(id=39)
src_inst = Instance.objects.get(id=5)
du, dp = doris_inst.get_username_password()
su, sp = src_inst.get_username_password()

# 库简称 -> 源库 (实测出来的映射)
PREFIX_DB = {
    "accard": "hly_accesscard", "act": "hly_activity", "adv": "hly_advertise",
    "agcy": "hly_etc_agency", "bill": "hly_billing", "cert": "hly_certification",
    "factor": "hly_factoring", "msg": "hly_message", "pay": "hly_payment",
    "plat": "hly_platform", "user": "hly_usercenter", "wbar": "hly_whitebar",
    "wms": "hly_wms",
}

# ---- 1. 只取 ods 库的表 ----
conn = pymysql.connect(host=doris_inst.host, port=doris_inst.port, user=du, password=dp,
                        connect_timeout=8, autocommit=True, charset="utf8mb4")
conn.select_db("ods")
try:
    with conn.cursor() as cur:
        cur.execute("SELECT TABLE_NAME FROM information_schema.TABLES "
                    "WHERE TABLE_SCHEMA='ods' AND TABLE_TYPE='BASE TABLE' ORDER BY TABLE_NAME")
        ods_tables = [r[0] for r in cur.fetchall()]
finally:
    conn.close()
print("ods 库表数 = %d" % len(ods_tables))

# ---- 2. 解析 ods_<简称>_<表名>_<后缀> ----
parsed, unparsed = {}, []
for t in ods_tables:
    m = re.match(r"^ods_([a-z]+)_(.+)_([a-z]{2,4})$", t)
    if m:
        parsed[t] = (m.group(1), m.group(2), m.group(3))
    else:
        unparsed.append(t)
print("可解析 %d, 不可解析 %d %s" % (len(parsed), len(unparsed), unparsed[:5]))
print("后缀分布: %s" % dict(sorted(Counter(v[2] for v in parsed.values()).items())))
print("简称分布: %s" % dict(sorted(Counter(v[0] for v in parsed.values()).items())))

# ---- 3. 源库侧表名 ----
conn = pymysql.connect(host=src_inst.host, port=src_inst.port, user=su, password=sp,
                        connect_timeout=8, autocommit=True, charset="utf8mb4")
src = defaultdict(set)
try:
    with conn.cursor() as cur:
        cur.execute("SELECT TABLE_SCHEMA, TABLE_NAME FROM information_schema.TABLES "
                    "WHERE TABLE_TYPE='BASE TABLE' AND TABLE_SCHEMA LIKE 'hly_%'")
        for schema, tname in cur.fetchall():
            src[schema].add(tname)
finally:
    conn.close()

# ---- 4. 简称 -> 源库 落地后, 检查 1:1 ----
src_to_ods = defaultdict(list)
no_src, ok = [], 0
for t, (pre, mid, sfx) in parsed.items():
    db = PREFIX_DB.get(pre)
    if db and mid in src.get(db, set()):
        src_to_ods[(db, mid)].append((t, sfx))
        ok += 1
    else:
        no_src.append((t, pre, mid))

print("")
print("=== 结论 ===")
print("ods 表能反查到源表的: %d / %d" % (ok, len(parsed)))
print("反查不到的: %d %s" % (len(no_src), no_src[:5]))

dist = Counter(len(v) for v in src_to_ords.values()) if False else Counter(len(v) for v in src_to_ods.values())
print("源表 -> ods 表 张数分布: %s" % dict(sorted(dist.items())))
multi = {k: v for k, v in src_to_ods.items() if len(v) > 1}
print("一个源表对应多张 ods 表的: %d 个" % len(multi))
for k, v in list(multi.items())[:10]:
    print("    %-40s -> %s" % ("%s.%s" % k, v))

# ---- 5. 源表 -> ods 表 反向: 一个源表有没有 2 张 (df+di 各一份) ----
print("")
print("=== 反向: 同一源表在 ods 库有 _df 和 _di 两份吗 ===")
df_di_both = []
for (db, mid), lst in src_to_ods.items():
    sfx = set(s for t, s in lst)
    if len(sfx) > 1:
        df_di_both.append((db, mid, lst))
print("同时有 _df 和 _di 的源表: %d 个" % len(df_di_both))
for x in df_di_both[:10]:
    print("    %s" % (x,))

# ---- 6. 哪些源表没有 Doris 对应 (覆盖率) ----
covered = set(src_to_ods.keys())
total = sum(len(v) for v in src.values())
print("")
print("源表总数 %d, 有 ods 对应 %d (%.1f%%), 无对应 %d"
      % (total, len(covered), 100.0 * len(covered) / total, total - len(covered)))

print("")
print("ONETO1_DONE")
