# -*- coding: utf-8 -*-
"""清理 134 dev 上可能残留的统计缓存复现测试表。

背景: scripts/_probe_134_stats_expiry_deterministic.py 之前因为
      `INSERT INTO t ... WITH RECURSIVE ...` 语法在 MySQL 里不被支持
      (WITH 子句必须前置成 `WITH ... INSERT ... SELECT`) 而中途失败,
      测试表 `_e2e_stats_expiry_probe` 残留在 dev 的 Archery 元数据库里。

本脚本: 先查残留 -> 有就 DROP -> 再查确认清零。
只影响 134 dev 的 Archery 元数据库 (archery_prod 库), 不碰任何业务库。
"""
import os

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "archery.settings")
django.setup()

import pymysql
from django.conf import settings

DB = settings.DATABASES["default"]
TBL = "_e2e_stats_expiry_probe"

conn = pymysql.connect(host=DB["HOST"], port=int(DB["PORT"] or 3306),
                       user=DB["USER"], password=DB["PASSWORD"],
                       database=DB["NAME"],
                       connect_timeout=10, autocommit=True)
cur = conn.cursor()

cur.execute("SELECT COUNT(*) FROM INFORMATION_SCHEMA.TABLES "
            "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=%s", (TBL,))
before = cur.fetchone()[0]
print("  · 清理前残留: %s 张 (%s)" % (before, TBL))

if before:
    cur.execute("DROP TABLE IF EXISTS `%s`" % TBL)

cur.execute("SELECT COUNT(*) FROM INFORMATION_SCHEMA.TABLES "
            "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=%s", (TBL,))
after = cur.fetchone()[0]
print("  · 清理后残留: %s 张" % after)

# 顺带看看还有没有别的 e2e/probe 临时表残留
cur.execute("SELECT TABLE_NAME FROM INFORMATION_SCHEMA.TABLES "
            "WHERE TABLE_SCHEMA=DATABASE() AND "
            "(TABLE_NAME LIKE '%%e2e%%' OR TABLE_NAME LIKE '%%probe%%' "
            " OR TABLE_NAME LIKE '%%test%%tmp%%')")
others = [r[0] for r in cur.fetchall()]
print("  · 同库其它 e2e/probe 类表: %s" % (others or "无"))

cur.close()
conn.close()

print("✔ 残留清理完成 (before=%s, after=%s)" % (before, after))
assert after == 0, "仍有残留: %s" % after
