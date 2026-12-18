# -*- coding: utf-8 -*-
"""110 prod instance 5: 核实回收后的表, 8.0 的持久化统计到底跟没跟上。

要回答: 列表上 88.7% / 73.2% 的高碎片率, 是
  (a) 真实没压实, 还是
  (b) MySQL 8.0 的 persistent stats 没跟上 (I_S 给的 DATA_LENGTH 偏小)?

判据: 把 persistent stats 里的 n_rows 跟**真实 COUNT(*)** 对比。
  - n_rows ≈ COUNT(*)  => 统计是准的 => 高碎片率是真的
  - n_rows ≪ COUNT(*)  => 统计陈旧 => 碎片率虚高

只读: 全部 SELECT (COUNT(*) 只在表不大于 100 万行时执行)。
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
                       connect_timeout=10, read_timeout=60, write_timeout=60, autocommit=True)
cur = conn.cursor()

print("%-46s %-10s %-12s %-10s %-12s %s" % (
    "表", "真实行数", "统计n_rows", "统计D", ".ibd", "判定"))
print("-" * 110)

for db, tbl in REBUILT:
    # 真实行数
    cur.execute("SELECT COUNT(*) FROM `%s`.`%s`" % (db, tbl))
    real_rows = cur.fetchone()[0]

    # I_S 实时口径
    cur.execute("SET SESSION information_schema_stats_expiry = 0")
    cur.execute("SELECT DATA_LENGTH, INDEX_LENGTH, TABLE_ROWS FROM INFORMATION_SCHEMA.TABLES "
                "WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s", (db, tbl))
    b = cur.fetchone() or (None, None, None)

    # .ibd 文件大小
    cur.execute("SELECT FILE_SIZE FROM INFORMATION_SCHEMA.INNODB_TABLESPACES WHERE NAME=%s",
                ("%s/%s" % (db, tbl),))
    row = cur.fetchone()
    fs = row[0] if row else None

    # 8.0 持久化统计
    stat_n_rows = stat_d = None
    try:
        cur.execute("SELECT n_rows, clustered_index_size, sum_of_other_index_sizes "
                    "FROM mysql.innodb_table_stats "
                    "WHERE database_name=%s AND table_name=%s", (db, tbl))
        r = cur.fetchone()
        if r:
            stat_n_rows, stat_d = r[0], r[1]
    except Exception as e:  # noqa: BLE001
        print("  (读 mysql.innodb_table_stats 失败: %s)" % (str(e)[:80],))

    verdict = "?"
    if stat_n_rows is not None and real_rows:
        ratio = stat_n_rows / float(real_rows) if real_rows else 0
        verdict = "统计跟得上" if ratio >= 0.9 else "统计陈旧(只到 %.0f%%)" % (ratio * 100)
    print("%-46s %-10s %-12s %-10s %-12s %s" % (
        "%s.%s" % (db, tbl), real_rows, stat_n_rows, b[0], fs, verdict))
    if fs and b[0]:
        used = (b[0] or 0) + (b[1] or 0)
        print("%-46s   实时口径碎片率 %.1f%%  (已用 %s / 文件 %s)" % (
            "", max(0, fs - used) / fs * 100, used, fs))

cur.close()
conn.close()
