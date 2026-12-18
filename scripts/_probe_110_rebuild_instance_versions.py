# -*- coding: utf-8 -*-
"""110 prod: 查**碎片回收任务实际用到的**实例的目标 MySQL 版本 (只读, 只查这几个)。

为什么要针对性查: prod 实例表里有一批不可达实例, 全表扫会卡在握手超时上。
这里只查 DdlGhostTask(task_type='rebuild') 引用过的 instance, 命中面小且正中要害。

只读: SELECT 实例 + SELECT VERSION()。
"""
import os

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "archery.settings")
django.setup()

import pymysql

import sql.extensions.ddl_gh_ost.views as v
from sql.extensions.ddl_gh_ost.models import DdlGhostTask
from sql.models import Instance

ids = sorted({t.instance_id for t in DdlGhostTask.objects.filter(task_type="rebuild")
              if t.instance_id})
print("回收任务用到的实例 id: %s" % ids)

print()
print("%-4s %-26s %-10s %-22s %s" % ("id", "instance_name", "type", "host:port", "MySQL 版本"))
print("-" * 78)

vers = {}
for iid in ids:
    inst = Instance.objects.filter(pk=iid).first()
    if inst is None:
        print("%-4s 实例不存在" % iid)
        continue
    try:
        user, pwd, (host, port) = v._get_creds(inst)
        conn = pymysql.connect(host=host, port=port, user=user, password=pwd,
                               connect_timeout=5, read_timeout=5, write_timeout=5,
                               autocommit=True)
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT VERSION()")
                ver = cur.fetchone()[0]
                cur.execute("SELECT @@information_schema_stats_expiry")
                expiry = cur.fetchone()[0]
        finally:
            conn.close()
    except Exception as e:  # noqa: BLE001
        ver = "连不上: %s" % (str(e)[:50],)
        expiry = "?"
    vers[iid] = str(ver)
    print("%-4s %-26s %-10s %-22s %s  (stats_expiry=%s)" % (
        iid, inst.instance_name[:25], inst.type, "%s:%s" % (inst.host, inst.port), ver, expiry))

print()
print("  · 8.0 实例: %s" % ([k for k, v_ in vers.items() if v_.startswith("8.")] or "无"))
print("  · 5.7 实例: %s" % ([k for k, v_ in vers.items() if v_.startswith("5.")] or "无"))
