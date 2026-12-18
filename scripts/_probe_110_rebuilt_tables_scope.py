# -*- coding: utf-8 -*-
"""110 prod: 列出某天之后**已经回收过**的表 + 它们的 .ibd 体量 (只读)。

用途: 这批表是在"回收后自动 ANALYZE"上线**之前**回收的,
      persistent stats 还是回收前那一版 => 列表显示的碎片率不是真值。
      要不要补一次 ANALYZE, 先把范围和成本摸清楚。

用法: python scripts/_probe_run.py 110 scripts/_probe_110_rebuilt_tables_scope.py
"""
import os
from datetime import date, datetime

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "archery.settings")
django.setup()

import pymysql

import sql.extensions.ddl_gh_ost.views as v
from sql.extensions.ddl_gh_ost.models import DdlGhostTask
from sql.models import Instance

SINCE = "2026-12-17"

tasks = list(DdlGhostTask.objects.filter(task_type="rebuild", status="success")
             .filter(finished_at__date__gte=date(2026, 12, 17)).order_by("id"))
print("12-17 起成功的 rebuild 任务: %s 条" % len(tasks))

by_inst = {}
for t in tasks:
    by_inst.setdefault(t.instance_id, []).append(t)

total_bytes = 0
for iid, ts in by_inst.items():
    inst = Instance.objects.filter(pk=iid).first()
    if inst is None:
        continue
    user, pwd, (host, port) = v._get_creds(inst)
    conn = pymysql.connect(host=host, port=port, user=user, password=pwd,
                           connect_timeout=10, read_timeout=60, write_timeout=60,
                           autocommit=True)
    cur = conn.cursor()
    print()
    print("== 实例 #%s %s (%s:%s) ==" % (iid, inst.instance_name, inst.host, inst.port))
    inst_total = 0
    for t in ts:
        cur.execute("SELECT FILE_SIZE FROM INFORMATION_SCHEMA.INNODB_TABLESPACES "
                    "WHERE NAME=%s", ("%s/%s" % (t.db_name, t.table_name),))
        row = cur.fetchone()
        fs = row[0] if row else 0
        inst_total += fs or 0
        print("  task#%-4s %-52s rows=%-9s ibd=%-11s (%.1f MB)" % (
            t.id, "%s.%s" % (t.db_name, t.table_name), t.progress_rows_total,
            fs, (fs or 0) / 1048576.0))
    print("  -- 小计: %.1f MB" % (inst_total / 1048576.0))
    total_bytes += inst_total
    cur.close()
    conn.close()

print()
print("总计: %s 张表, .ibd 合计 %.1f MB" % (len(tasks), total_bytes / 1048576.0))
print("（ANALYZE 的成本 ≈ 扫描这些表的聚簇索引采样, 量级参照 gh-ost 复制时的读取量）")
