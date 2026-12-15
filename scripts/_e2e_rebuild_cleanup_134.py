# -*- coding: utf-8 -*-
"""134 dev: 清理本轮碎片回收 E2E 产生的全部残留。

产出物清单:
  1. MySQL 表 archery.e2e_rebuild_t1 (本轮自建的测试表) + gh-ost 影子表
  2. 账号 e2e_rebuild_user (一次性 superuser)
  3. DdlGhostTask 行 (created_by=e2e_rebuild_user, task_type=rebuild)
  4. django_session 里该账号的 session 行
  5. 静态文件 /opt/archery/prod/static/e2e_*.html (浏览器入口页)
  6. gh-ost rebuild 日志文件

用法: python scripts/_probe_run.py 134 scripts/_e2e_rebuild_cleanup_134.py 300
"""
import glob
import os

import pymysql
from django.contrib.sessions.models import Session

from sql.extensions.ddl_gh_ost.models import DdlGhostTask
from sql.extensions.ddl_gh_ost.services.db import _get_creds
from sql.models import Instance, Users

UNAME = "e2e_rebuild_user"
TEST_DB = "archery"
TEST_TABLE = "e2e_rebuild_t1"

print("=========== 1. 清理 DdlGhostTask 行 ===========")
qs = DdlGhostTask.objects.filter(created_by=UNAME)
ids = list(qs.values_list("id", flat=True))
print("### 待删 task id = %s" % ids)
if ids:
    n, _ = qs.delete()
    print("### 已删 %s 行" % n)
print("### 复查: created_by=%s 剩余 %s 行"
      % (UNAME, DdlGhostTask.objects.filter(created_by=UNAME).count()))

print("=========== 2. 清理 django_session ===========")
sess = Session.objects.filter(session_data__contains=UNAME)
print("### 该账号 session 行 = %s" % sess.count())
sess.delete()
print("### 已删")

print("=========== 3. 清理账号 ===========")
u = Users.objects.filter(username=UNAME)
print("### 待删用户 = %s" % list(u.values_list("username", flat=True)))
u.delete()
print("### 复查: 用户 %s 是否还在 = %s"
      % (UNAME, Users.objects.filter(username=UNAME).exists()))

print("=========== 4. 清理 MySQL 测试表 + 影子表 ===========")
instance = Instance.objects.get(pk=1)
usr, pwd, (host, port) = _get_creds(instance)
conn = pymysql.connect(host=host, port=port, user=usr, password=pwd,
                       connect_timeout=5, autocommit=True)
try:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT TABLE_SCHEMA, TABLE_NAME FROM INFORMATION_SCHEMA.TABLES "
            "WHERE TABLE_SCHEMA=%s AND (TABLE_NAME=%s OR TABLE_NAME LIKE %s "
            "OR TABLE_NAME LIKE %s)",
            (TEST_DB, TEST_TABLE, "_%" + TEST_TABLE, "_%" + TEST_TABLE + "%"),
        )
        rows = cur.fetchall()
        print("### 命中表 = %s" % rows)
        for schema, name in rows:
            cur.execute("DROP TABLE IF EXISTS `%s`.`%s`" % (schema, name))
            print("### 已 DROP %s.%s" % (schema, name))
        cur.execute(
            "SELECT COUNT(*) FROM INFORMATION_SCHEMA.TABLES "
            "WHERE TABLE_SCHEMA=%s AND (TABLE_NAME=%s OR TABLE_NAME LIKE %s)",
            (TEST_DB, TEST_TABLE, "_%" + TEST_TABLE),
        )
        print("### 复查残留表数 = %s" % cur.fetchone()[0])
finally:
    conn.close()

print("=========== 5. 清理静态入口页 ===========")
for f in sorted(glob.glob("/opt/archery/prod/static/e2e_*.html")):
    os.remove(f)
    print("### 已删 %s" % f)
left = sorted(glob.glob("/opt/archery/prod/static/e2e_*.html"))
print("### 复查静态残留 = %s" % left)

print("=========== 6. 清理 gh-ost rebuild 日志 ===========")
for pat in ("/opt/archery/prod/logs/rebuild-*.log",
            "/opt/archery/prod/logs/rebuild-*",
            "/tmp/rebuild-*.log"):
    for f in sorted(glob.glob(pat)):
        os.remove(f)
        print("### 已删 %s" % f)
print("### 复查日志残留 = %s"
      % (glob.glob("/opt/archery/prod/logs/rebuild-*") + glob.glob("/tmp/rebuild-*.log")))

print("=========== 7. gh-ost 进程复查 ===========")
os.system("ps -ef | grep -c '[g]h-ost' || true")
