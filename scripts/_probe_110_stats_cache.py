# -*- coding: utf-8 -*-
"""决定性实验: I_S 统计是不是被 information_schema_stats_expiry 缓存住了。

背景: 用户在 prod 跑完碎片回收 (12 个 task 全 success), 重新拉列表, **碎片率没变**。

线索:
  - 目标库 (instance 5) 是 MySQL 8.0.22
  - @@information_schema_stats_expiry = 86400  (24 小时!)
  - hly_accesscard.bankwithhold_log: DATA_LENGTH=96KB / INDEX_LENGTH=16KB,
    但实际 COUNT(*) = 270969 行  => 统计值是**旧缓存**

实验: 同一个连接里, 先用默认缓存查一遍, 再 SET SESSION information_schema_stats_expiry=0
      (强制实时读存储引擎统计) 查一遍, 对比。
只读: 只 SELECT 元数据 + SET SESSION 变量 (会话级, 不改任何数据/配置)。
"""
import os

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "archery.settings")
django.setup()

import pymysql

from sql.models import Instance
import sql.extensions.ddl_gh_ost.views as v

TABLES = [
    ("hly_accesscard", "bankwithhold_log"),
    ("hly_whitebar", "bankwithhold_log"),
    ("hly_accesscard", "accesscard_cancelaccountapply_progress"),
    ("hly_accesscard", "risk_hit_vehicle"),
    ("hly_activity", "usercenter_recharge_activity_receive_log"),
]

inst = Instance.objects.get(pk=5)
user, pwd, (host, port) = v._get_creds(inst)
conn = pymysql.connect(host=host, port=port, user=user, password=pwd,
                       connect_timeout=10, autocommit=True)
cur = conn.cursor()


def q(label, sql, show=10):
    try:
        cur.execute(sql)
        rows = cur.fetchall()
        print("  ✔ %-40s -> %s" % (label, rows[:show]))
        return rows
    except Exception as exc:  # noqa: BLE001
        print("  ❌ %-40s -> %s: %s" % (label, type(exc).__name__, str(exc)[:140]))
        return None


COLS = ("t.DATA_LENGTH, t.INDEX_LENGTH, t.DATA_FREE, t.TABLE_ROWS, its.FILE_SIZE")


def snapshot(tag):
    out = {}
    for db, tbl in TABLES:
        rows = q("%s.%s [%s]" % (db, tbl, tag), """
            SELECT %s
            FROM INFORMATION_SCHEMA.TABLES t
            LEFT JOIN INFORMATION_SCHEMA.INNODB_TABLESPACES its
              ON its.NAME = CONCAT(t.TABLE_SCHEMA, '/', t.TABLE_NAME)
            WHERE t.TABLE_SCHEMA='%s' AND t.TABLE_NAME='%s'
        """ % (COLS, db, tbl), show=1)
        if rows:
            out[(db, tbl)] = rows[0]
    return out


print("=" * 78)
print("① 默认 (stats_expiry = 86400, 走缓存)")
print("=" * 78)
q("@@information_schema_stats_expiry", "SELECT @@information_schema_stats_expiry")
cached = snapshot("cached")

print()
print("=" * 78)
print("② SET SESSION information_schema_stats_expiry = 0 (强制实时)")
print("=" * 78)
q("SET SESSION", "SET SESSION information_schema_stats_expiry = 0")
q("确认已生效", "SELECT @@information_schema_stats_expiry")
fresh = snapshot("fresh")

print()
print("=" * 78)
print("③ 对比 (D=数据, I=索引, F=原始 free, ROWS=估算行数, FS=ibd 实际大小)")
print("=" * 78)
for k in TABLES:
    c = cached.get(k)
    f = fresh.get(k)
    if not c or not f:
        continue
    print("  %s.%s" % k)
    print("      缓存: D=%-10s I=%-8s F=%-10s ROWS=%-8s FS=%s" % c)
    print("      实时: D=%-10s I=%-8s F=%-10s ROWS=%-8s FS=%s" % f)
    pct_c = (max(0, (c[4] or 0) - (c[0] or 0) - (c[1] or 0)) / c[4] * 100) if c[4] else 0
    pct_f = (max(0, (f[4] or 0) - (f[0] or 0) - (f[1] or 0)) / f[4] * 100) if f[4] else 0
    print("      => 碎片率(缓存口径)=%.1f%%   碎片率(实时口径)=%.1f%%" % (pct_c, pct_f))

print()
print("=" * 78)
print("④ 有没有 gh-ost 遗留的 _del / _gho 表 (cut-over 没清干净?)")
print("=" * 78)
q("hly_accesscard 里带 _del/_gho 的表", """
    SELECT TABLE_SCHEMA, TABLE_NAME, DATA_LENGTH, INDEX_LENGTH
    FROM INFORMATION_SCHEMA.TABLES
    WHERE TABLE_SCHEMA IN ('hly_accesscard','hly_whitebar','hly_activity')
      AND (TABLE_NAME LIKE '%\\_del' OR TABLE_NAME LIKE '%\\_gho')
""", show=10)
q("INNODB_TABLESPACES 里带 bankwithhold 的表空间", """
    SELECT NAME, FILE_SIZE FROM INFORMATION_SCHEMA.INNODB_TABLESPACES
    WHERE NAME LIKE '%bankwithhold%'
""", show=10)

print()
print("=" * 78)
print("⑤ SHOW TABLE STATUS (同样受 stats_expiry 影响, 对照用)")
print("=" * 78)
q("SHOW TABLE STATUS hly_accesscard.bankwithhold_log",
  "SHOW TABLE STATUS FROM `hly_accesscard` LIKE 'bankwithhold_log'", show=1)

cur.close()
conn.close()
print("PROBE_OK")
