# -*- coding: utf-8 -*-
"""110 prod instance 5: 查回收后仍然高碎片率的表, 到底有没有被真正重建过。

背景: 回收后 hly_accesscard.accesscard_cancelaccountapply_progress 碎片率 88.7%、
      hly_accesscard.risk_hit_vehicle 73.2% —— 数值是真实的 (统计跟得上),
      但 gh-ost 回收本该把表压实, 这两张表为什么还这么碎?

要看三样东西:
  1. 这些库里 gh-ost 的**遗留影子表** (_xxx_del / _xxx_gho) —— 存在就说明 cut-over 后
     旧表没被 DROP, 或者重建没换成功
  2. 表的 Create_time —— 回收成功的话, Create_time 应该就是 cut-over 那一刻
  3. prod 上 rebuild 任务记录 (状态/完成时间/复制行数)

只读: 全部 SELECT / SHOW。
"""
import os

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "archery.settings")
django.setup()

import pymysql

import sql.extensions.ddl_gh_ost.views as v
from sql.extensions.ddl_gh_ost.models import DdlGhostTask
from sql.models import Instance

DBS = ["hly_accesscard", "hly_whitebar", "hly_activity"]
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

print("=" * 78)
print("1. 遗留影子表 (_xxx_del / _xxx_gho) 与主表的 File_size / Create_time")
print("=" * 78)
cur.execute("SET SESSION information_schema_stats_expiry = 0")
for db in DBS:
    print("-- 库 %s --" % db)
    cur.execute(
        "SELECT t.TABLE_NAME, ts.FILE_SIZE, t.TABLE_ROWS, t.CREATE_TIME, t.ENGINE "
        "FROM INFORMATION_SCHEMA.TABLES t "
        "LEFT JOIN INFORMATION_SCHEMA.INNODB_TABLESPACES ts "
        "  ON ts.NAME = CONCAT(t.TABLE_SCHEMA, '/', t.TABLE_NAME) "
        "WHERE t.TABLE_SCHEMA=%s AND (t.TABLE_NAME LIKE '%%\\_del' "
        "  OR t.TABLE_NAME LIKE '%%\\_gho' OR t.TABLE_NAME LIKE '%%\\_old' "
        "  OR t.TABLE_NAME IN ('bankwithhold_log','accesscard_cancelaccountapply_progress',"
        "                      'risk_hit_vehicle','usercenter_recharge_activity_receive_log')) "
        "ORDER BY ts.FILE_SIZE DESC", (db,))
    for r in cur.fetchall():
        print("    %-52s file=%-12s rows=%-10s create=%s engine=%s" % (
            r[0], r[1], r[2], r[3], r[4]))

print()
print("=" * 78)
print("2. prod 上的 rebuild 任务记录")
print("=" * 78)
for t in DdlGhostTask.objects.filter(task_type="rebuild").order_by("id"):
    print("  id=%-4s %-10s %-46s rows=%-9s finished=%s" % (
        t.id, t.status, "%s.%s" % (t.db_name, t.table_name),
        t.progress_rows_total, t.finished_at))
    msg = (t.progress_message or "")[-160:]
    if msg:
        print("        msg: %s" % msg.replace("\n", " "))

cur.close()
conn.close()
