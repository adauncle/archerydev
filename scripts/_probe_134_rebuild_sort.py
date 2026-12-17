# -*- coding: utf-8 -*-
"""134 dev 探针: 核对 rebuild_list 的 ORDER BY 口径与展示列口径是否一致。

背景: views.py::rebuild_list 的 SQL 里 `ORDER BY t.DATA_FREE DESC`,
      但展示列 "DATA_FREE" 其实是 8/25 改过的**真实 free**
      (ibd_size - DATA_LENGTH - INDEX_LENGTH) —— 两者不是同一个数。
      8.0.22 的 INFORMATION_SCHEMA.TABLES.DATA_FREE 严重虚高。

本探针只读, 不写任何东西。
"""
import json

import pymysql
from sql.models import Instance
from sql.extensions.ddl_gh_ost.views import _get_creds

SQL_TMPL = '''
    SELECT t.TABLE_SCHEMA, t.TABLE_NAME,
           t.DATA_FREE, t.DATA_LENGTH, t.INDEX_LENGTH,
           COALESCE(its.FILE_SIZE, t.DATA_LENGTH + t.INDEX_LENGTH) AS ibd_size
    FROM INFORMATION_SCHEMA.TABLES t
    LEFT JOIN INFORMATION_SCHEMA.INNODB_TABLESPACES its
      ON its.NAME = CONCAT(t.TABLE_SCHEMA, '/', t.TABLE_NAME)
    WHERE t.ENGINE = 'InnoDB'
      AND t.TABLE_SCHEMA NOT IN ('mysql', 'information_schema',
                                  'performance_schema', 'sys')
      AND t.TABLE_TYPE = 'BASE TABLE'
'''

inst = Instance.objects.order_by("id").first()
user, password, (host, port) = _get_creds(inst)
print("instance: id=%s name=%s host=%s:%s" % (inst.id, inst.instance_name, host, port))

conn = pymysql.connect(host=host, port=port, user=user, password=password,
                       connect_timeout=10, autocommit=True)
try:
    with conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM INFORMATION_SCHEMA.TABLES t "
                    "WHERE t.ENGINE='InnoDB' AND t.TABLE_TYPE='BASE TABLE' "
                    "AND t.TABLE_SCHEMA NOT IN ('mysql','information_schema',"
                    "'performance_schema','sys')")
        total = cur.fetchone()[0]
        print("InnoDB BASE TABLE 总数: %d" % total)

        cur.execute(SQL_TMPL)
        all_rows = cur.fetchall()
finally:
    conn.close()

print("JOIN 后行数: %d" % len(all_rows))


def real_free(row):
    schema, name, data_free, data_len, idx_len, ibd = row
    ibd = ibd or 0
    data_len = data_len or 0
    idx_len = idx_len or 0
    return max(0, ibd - data_len - idx_len)


def total_size(row):
    return (row[3] or 0) + (row[4] or 0)


by_raw = sorted(all_rows, key=lambda r: (r[2] or 0), reverse=True)[:200]
by_real = sorted(all_rows, key=real_free, reverse=True)[:200]
by_total = sorted(all_rows, key=total_size, reverse=True)[:200]

k_raw = set((r[0], r[1]) for r in by_raw)
k_real = set((r[0], r[1]) for r in by_real)
k_total = set((r[0], r[1]) for r in by_total)

print()
print("=== 三种排序的 TOP200 成员重合度 ===")
print("  按原始 t.DATA_FREE  vs  按真实 free : %d / 200 张相同" % len(k_raw & k_real))
print("  按原始 t.DATA_FREE  vs  按总大小     : %d / 200 张相同" % len(k_raw & k_total))
print("  按真实 free         vs  按总大小     : %d / 200 张相同" % len(k_real & k_total))

print()
print("=== 现排序 (原始 t.DATA_FREE) 前 8 行, 展示值 ===")
print("%-42s %14s %14s %10s" % ("库.表", "原始DATA_FREE", "展示free(MB)", "总大小(MB)"))
for r in by_raw[:8]:
    print("%-42s %14d %14.2f %10.2f"
          % (r[0] + "." + r[1], r[2] or 0, real_free(r) / 1024 / 1024,
             total_size(r) / 1024 / 1024))

print()
print("=== 真实口径排序前 8 行, 展示值 ===")
print("%-42s %14s %14s %10s" % ("库.表", "原始DATA_FREE", "展示free(MB)", "总大小(MB)"))
for r in by_real[:8]:
    print("%-42s %14d %14.2f %10.2f"
          % (r[0] + "." + r[1], r[2] or 0, real_free(r) / 1024 / 1024,
             total_size(r) / 1024 / 1024))

# 现排序里"真实 free 最大的"排在第几位?
best_real_key = max(by_real, key=real_free)[:2]
pos = None
for i, r in enumerate(by_raw):
    if (r[0], r[1]) == best_real_key:
        pos = i + 1
        break
print()
print("真实 free 最大的那张表 (%s.%s) 在**现排序**里排第 %s 位"
      % (best_real_key[0], best_real_key[1], pos if pos else "不在 TOP200 内"))
