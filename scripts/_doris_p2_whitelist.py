"""只读: 生产 Doris ods 库里 accard 简称对应的表 (试点库对白名单的来源)。

凭据走 Archery 的 Instance 记录; 只 SELECT information_schema, 不改任何东西。
"""
import os
import re
import sys

sys.path.insert(0, os.getcwd())
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "archery.settings")
import django

django.setup()

import pymysql
from sql.models import Instance

PREFIX = "accard"

inst = Instance.objects.get(pk=39)
u, pw = inst.get_username_password()
print("实例: id=%s name=%s %s:%s db_type=%s" % (
    inst.id, inst.instance_name, inst.host, inst.port, inst.db_type))

conn = pymysql.connect(
    host=inst.host, port=inst.port, user=u, password=pw,
    database="ods", connect_timeout=10, autocommit=True, charset="utf8mb4",
)
with conn.cursor() as cur:
    cur.execute(
        "SELECT TABLE_NAME FROM information_schema.TABLES "
        "WHERE TABLE_SCHEMA=%s AND TABLE_TYPE='BASE TABLE' ORDER BY TABLE_NAME",
        ("ods",),
    )
    all_tables = [r[0] for r in cur.fetchall()]
conn.close()

print("ods 库总表数 = %d" % len(all_tables))

pat = re.compile(r"^ods_%s_(.+?)_(df|di)$" % PREFIX)
mine = []
unparsed = []
for t in all_tables:
    m = pat.match(t)
    if m:
        mine.append((t, m.group(1), m.group(2)))
    elif t.startswith("ods_%s_" % PREFIX):
        unparsed.append(t)

both = {}
for _, s, sfx in mine:
    both.setdefault(s, []).append(sfx)
src_tables = sorted(both)

print("属于 %s 简称的表 = %d 张" % (PREFIX, len(mine)))
print("  -> 反查出源表 = %d 张" % len(src_tables))
print("  -> 后缀分布: df=%d, di=%d" % (
    sum(1 for _, _, s in mine if s == "df"),
    sum(1 for _, _, s in mine if s == "di"),
))
dup = {k: v for k, v in both.items() if len(v) > 1}
print("  -> 同一源表 _df/_di 并存 = %d 个 %s" % (len(dup), list(dup)[:5]))
dist = {}
for s, v in both.items():
    dist[len(v)] = dist.get(len(v), 0) + 1
print("  -> 源表 -> Doris 表 张数分布 = %s" % dist)

print()
print("=== 白名单样例 (前 20 个源表名) ===")
for s in src_tables[:20]:
    print("   ", s)
print("=== 后 5 个 ===")
for s in src_tables[-5:]:
    print("   ", s)
print()
print("=== 解析不了的 ods_accard_* 表 = %d ===" % len(unparsed))
for t in unparsed[:10]:
    print("   ", t)

with open("/tmp/_doris_accard_whitelist.txt", "w", encoding="utf-8") as f:
    for s in src_tables:
        f.write(s + "\n")
print()
print("清单已写: /tmp/_doris_accard_whitelist.txt (%d 行)" % len(src_tables))
