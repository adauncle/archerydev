# -*- coding: utf-8 -*-
"""110 prod instance 5: 回收后的表在 MySQL 8.0.22 上的统计现状 (只读)。

背景: 8.0 的 I_S 统计走 persistent stats (mysql.innodb_table_stats),
      且 RENAME 会把持久化统计行一起改名 => 换名后的表继承影子表的统计。
      这里直接读 persistent stats 表, 看回收后的表**持久化统计**准不准。

口径:
  A. 默认读 (expiry=86400)  -> 列表(修复前)显示的值
  B. 实时读 (expiry=0)       -> 列表(修复后)显示的值
  C. mysql.innodb_table_stats -> 8.0 真正的统计来源
  D. .ibd 文件大小 (FILE_SIZE, 活数据)

只读: 全部 SELECT。
"""
import os

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "archery.settings")
django.setup()

import pymysql

import sql.extensions.ddl_gh_ost.views as v
from sql.models import Instance

REBUILT = [
    ("hly_accesscard", "bankwithhold_log"),
    ("hly_whitebar", "bankwithhold_log"),
    ("hly_accesscard", "accesscard_cancelaccountapply_progress"),
    ("hly_accesscard", "risk_hit_vehicle"),
    ("hly_activity", "usercenter_recharge_activity_receive_log"),
]

inst = Instance.objects.get(pk=5)
user, pwd, (host, port) = v._get_creds(inst)
conn = pymysql.connect(host=host, port=port, user=user, password=pwd,
                       connect_timeout=10, read_timeout=20, write_timeout=20, autocommit=True)
cur = conn.cursor()

cur.execute("SELECT VERSION()")
print("  · 目标 MySQL: %s" % (cur.fetchone()[0],))
cur.execute("SELECT @@information_schema_stats_expiry")
print("  · statistics_expiry 默认: %s" % (cur.fetchone()[0],))
cur.execute("SELECT @@innodb_stats_auto_recalc, @@innodb_stats_persistent")
print("  · innodb_stats_auto_recalc / persistent: %s" % (cur.fetchone(),))

print()
print("%-46s %-12s %-12s %-12s" % ("表", "A 缓存D", "B 实时D", "D .ibd"))
print("-" * 86)
for db, tbl in REBUILT:
    cur.execute("SET SESSION information_schema_stats_expiry = DEFAULT")
    cur.execute("SELECT DATA_LENGTH, INDEX_LENGTH, TABLE_ROWS FROM INFORMATION_SCHEMA.TABLES "
                "WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s", (db, tbl))
    a = cur.fetchone() or (None, None, None)
    cur.execute("SET SESSION information_schema_stats_expiry = 0")
    cur.execute("SELECT DATA_LENGTH, INDEX_LENGTH, TABLE_ROWS FROM INFORMATION_SCHEMA.TABLES "
                "WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s", (db, tbl))
    b = cur.fetchone() or (None, None, None)
    cur.execute("SELECT FILE_SIZE FROM INFORMATION_SCHEMA.INNODB_TABLESPACES WHERE NAME=%s",
                ("%s/%s" % (db, tbl),))
    row = cur.fetchone()
    fs = row[0] if row else None
    print("%-46s %-12s %-12s %-12s" % ("%s.%s" % (db, tbl), a[0], b[0], fs))
    if fs and b[0]:
        used = (b[0] or 0) + (b[1] or 0)
        print("%-46s   实时口径: 已用/文件 = %.1f%%  =>  碎片率 %.1f%%" % (
            "", used / fs * 100, max(0, fs - used) / fs * 100))

print()
print("  -- 8.0 的统计来源: mysql.innodb_table_stats --")
try:
    cur.execute("SELECT DATABASE_NAME, TABLE_NAME, n_rows, clustered_index_size, "
                "sum_of_other_index_sizes, db_position, last_update "
                "FROM mysql.innodb_table_stats "
                "WHERE TABLE_NAME IN (%s)"
                % ",".join(["'%s'" % t for _, t in REBUILT]))
    for r in cur.fetchall():
        print("    %s" % (r,))
except Exception as e:  # noqa: BLE001
    print("    读不到 (权限不足?): %s" % (str(e)[:160],))

cur.close()
conn.close()
