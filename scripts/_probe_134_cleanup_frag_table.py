# -*- coding: utf-8 -*-
"""134 dev: 清理跑飞的 _e2e_frag_t (探针指数级 bug 留下的 1.3GB 表)。

坑: 上一次 DROP 报 1205 Lock wait timeout —— 被 kill 的探针进程在服务端还留着
    一个未提交事务 (1.3GB 表的 rollback 要时间), 持着表的 MDL/X lock。
所以这里:
  1. 先看 processlist / innodb_trx, 确认还有没有残留事务
  2. 等它回滚完再 DROP (带 lock_wait_timeout)
  3. 复查残留 + 磁盘
"""
import os
import time

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "archery.settings")
django.setup()

import pymysql
from django.conf import settings

DB = settings.DATABASES["default"]
TARGET_DB = "archery"
TBL = "_e2e_frag_t"

conn = pymysql.connect(host=DB["HOST"], port=int(DB["PORT"] or 3306),
                       user=DB["USER"], password=DB["PASSWORD"],
                       database=DB["NAME"],
                       connect_timeout=10, read_timeout=300, write_timeout=300,
                       autocommit=True)
cur = conn.cursor()


def show(label, sql, args=None):
    cur.execute(sql, args)
    rows = cur.fetchall()
    print("  · %-26s -> %s" % (label, rows[:6]))
    return rows


print("=== 1. 残留事务/连接 ===")
show("processlist", "SELECT ID, USER, DB, COMMAND, TIME, LEFT(INFO,60) "
                    "FROM information_schema.PROCESSLIST WHERE DB IS NOT NULL")
try:
    show("innodb_trx", "SELECT trx_id, trx_state, trx_started, trx_mysql_thread_id, "
                       "trx_rows_locked, trx_rows_modified FROM information_schema.INNODB_TRX")
except Exception as e:  # noqa: BLE001
    print("  (读不到 INNODB_TRX: %s)" % (str(e)[:80],))

print()
print("=== 2. 清理 ===")
for attempt in range(1, 7):
    cur.execute("SELECT COUNT(*) FROM information_schema.TABLES "
                "WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s", (TARGET_DB, TBL))
    if not cur.fetchone()[0]:
        print("  · 第 %d 次: 表已不存在, 跳过" % attempt)
        break
    try:
        cur.execute("SET SESSION lock_wait_timeout = 120")
        cur.execute("DROP TABLE IF EXISTS `%s`.`%s`" % (TARGET_DB, TBL))
        print("  · 第 %d 次: DROP 成功" % attempt)
        break
    except Exception as e:  # noqa: BLE001
        print("  · 第 %d 次: DROP 失败 (%s), 等 20s 重试" % (attempt, str(e)[:70]))
        time.sleep(20)

cur.execute("SELECT COUNT(*) FROM information_schema.TABLES "
            "WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s", (TARGET_DB, TBL))
left = cur.fetchone()[0]
print("  · 残留表数: %s" % left)

show("库剩余空间", "SELECT ROUND(SUM(DATA_LENGTH+INDEX_LENGTH)/1048576,1) "
                    "FROM information_schema.TABLES WHERE TABLE_SCHEMA=%s", (TARGET_DB,))

cur.close()
conn.close()
assert left == 0, "表仍在"
print("✔ 清理完成")
