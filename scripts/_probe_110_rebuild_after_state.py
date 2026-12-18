# -*- coding: utf-8 -*-
"""110 prod 只读探针: 查碎片回收任务的真实状态 + 目标库的 I_S 是不是缓存。

回答 3 件事:
  A. 用户刚跑的那批 gh-ost 任务, 状态到底如何 (success? failed? 没跑?)
  B. 目标库 (instance 5) 的 MySQL 版本 + information_schema_stats_expiry
     —— 8.0 的 I_S.TABLES 默认用**缓存统计** (stats_expiry 默认 86400s = 24h),
        回收后 DATA_LENGTH/INDEX_LENGTH 不会立刻刷新
  C. 目标库里那些表现在的 FILE_SIZE / DATA_LENGTH / INDEX_LENGTH 实际值
只读: 不改任何东西, 不 SELECT 业务表数据。
"""
import os

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "archery.settings")
django.setup()

import pymysql

from sql.models import Instance, Users
from sql.extensions.ddl_gh_ost.models import DdlGhostTask
import sql.extensions.ddl_gh_ost.views as v

print("=" * 78)
print("A. prod 上最近的碎片回收任务")
print("=" * 78)
qs = DdlGhostTask.objects.order_by("-id")[:12]
for t in qs:
    print("  id=%-5s instance=%-4s status=%-12s type=%-8s table=%s.%s"
          % (t.id, t.instance_id, t.status, t.task_type, t.db_name, t.table_name))
    extra = []
    for f in ("started_at", "finished_at", "current_stage", "progress_pct",
              "progress_rows_copied", "progress_rows_total", "rebuilt_at"):
        v_ = getattr(t, f, None)
        if v_ not in (None, "", 0):
            extra.append("%s=%s" % (f, str(v_)[:60]))
    if extra:
        print("          %s" % " | ".join(extra))
    if t.error_message:
        print("          error: %s" % str(t.error_message)[:300])
    if t.alter_statement:
        print("          alter: %s" % str(t.alter_statement)[:200])
cnt = DdlGhostTask.objects.filter(status="success").count()
print("  合计 success 任务数: %s" % cnt)

print()
print("=" * 78)
print("B/C. 目标库 (instance 5) 的 MySQL 与 I_S 现状")
print("=" * 78)
inst = Instance.objects.get(pk=5)
user, pwd, (host, port) = v._get_creds(inst)
conn = pymysql.connect(host=host, port=port, user=user, password=pwd,
                       connect_timeout=10, autocommit=True)
cur = conn.cursor()


def q(label, sql, show=8):
    try:
        cur.execute(sql)
        rows = cur.fetchall()
        print("  ✔ %-42s -> %s" % (label, rows[:show]))
        return rows
    except Exception as exc:  # noqa: BLE001
        print("  ❌ %-42s -> %s: %s" % (label, type(exc).__name__, str(exc)[:140]))
        return None


q("@@version", "SELECT @@version")
q("@@information_schema_stats_expiry",
  "SELECT @@information_schema_stats_expiry")
q("@@innodb_stats_on_metadata", "SELECT @@innodb_stats_on_metadata")
q("I_S 里有哪些表空间表", "SHOW TABLES FROM INFORMATION_SCHEMA LIKE '%TABLESPACE%'")

print()
print("  -- 截图里那几张表的当前值 --")
for db, tbl in (("hly_accesscard", "bankwithhold_log"),
                ("hly_whitebar", "bankwithhold_log"),
                ("hly_accesscard", "accesscard_cancelaccountapply_progress"),
                ("hly_accesscard", "risk_hit_vehicle")):
    rows = q("%s.%s" % (db, tbl), """
        SELECT t.TABLE_SCHEMA, t.TABLE_NAME, t.DATA_LENGTH, t.INDEX_LENGTH,
               t.DATA_FREE, its.FILE_SIZE
        FROM INFORMATION_SCHEMA.TABLES t
        LEFT JOIN INFORMATION_SCHEMA.INNODB_TABLESPACES its
          ON its.NAME = CONCAT(t.TABLE_SCHEMA, '/', t.TABLE_NAME)
        WHERE t.TABLE_SCHEMA='%s' AND t.TABLE_NAME='%s'
    """ % (db, tbl), show=2)

print()
print("  -- 这几张表最近有没有被 gh-ost 动过 (看 mtime / create_time) --")
q("TABLE_ROWS / CREATE_TIME / UPDATE_TIME", """
    SELECT TABLE_SCHEMA, TABLE_NAME, TABLE_ROWS, CREATE_TIME, UPDATE_TIME
    FROM INFORMATION_SCHEMA.TABLES
    WHERE TABLE_SCHEMA IN ('hly_accesscard','hly_whitebar')
      AND TABLE_NAME IN ('bankwithhold_log','accesscard_cancelaccountapply_progress','risk_hit_vehicle')
""")

print()
print("  -- 直接看这些表的行数 (只读计数, 不取业务数据) --")
for db, tbl in (("hly_accesscard", "bankwithhold_log"),
                ("hly_whitebar", "bankwithhold_log")):
    q("%s.%s 行数" % (db, tbl),
      "SELECT COUNT(*) FROM `%s`.`%s`" % (db, tbl), show=2)

cur.close()
conn.close()
print("PROBE_OK")
