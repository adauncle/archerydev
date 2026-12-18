# -*- coding: utf-8 -*-
"""列出实例 + 目标 MySQL 版本 (只读)。

用途: 判断"碎片率实时性修复"在不同 MySQL 版本上的适用性:
  - MySQL 5.7: INFORMATION_SCHEMA 统计过期后走**活数据重算** => 碎片率实时
  - MySQL 8.0: 统计取自 **persistent stats (mysql.innodb_table_stats)**,
                且 8.0 的 RENAME 会把持久化统计行一起改名
                => gh-ost 换名后的表继承的是**影子表**的统计
                => 若影子表没 ANALYZE 过, DATA_LENGTH 会偏小, 碎片率偏高

只读: 只 SELECT 实例表 + 每个实例 SELECT VERSION()。
"""
import os

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "archery.settings")
django.setup()

import pymysql

import sql.extensions.ddl_gh_ost.views as v
from sql.models import Instance

print("=" * 78)
print("实例 -> 目标 MySQL 版本")
print("=" * 78)
print("%-4s %-28s %-10s %-22s %s" % ("id", "name", "type", "host:port", "MySQL 版本"))
print("-" * 78)

rows = []
for inst in Instance.objects.all().order_by("id"):
    try:
        user, pwd, (host, port) = v._get_creds(inst)
        conn = pymysql.connect(host=host, port=port, user=user, password=pwd,
                               connect_timeout=8, autocommit=True)
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT VERSION()")
                ver = cur.fetchone()[0]
        finally:
            conn.close()
    except Exception as e:  # noqa: BLE001
        ver = "连不上: %s" % (str(e)[:60],)
    rows.append((inst.id, inst.instance_name, inst.type, "%s:%s" % (inst.host, inst.port), ver))
    print("%-4s %-28s %-10s %-22s %s" % (inst.id, inst.instance_name[:27], inst.type,
                                         "%s:%s" % (inst.host, inst.port), ver))

print()
print("  · 5.7 记 = 5.x ; 8.0 记 = 8.x")
print("  · MySQL 8.0 的实例: %s" % ([r[0] for r in rows if str(r[4]).startswith("8.")] or "无"))
print("  · MySQL 5.7 的实例: %s" % ([r[0] for r in rows if str(r[4]).startswith("5.")] or "无"))
