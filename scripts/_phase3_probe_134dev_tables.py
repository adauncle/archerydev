# -*- coding: utf-8 -*-
"""134 dev 只读 —— 演练要用到的表清单。

  1. Doris ods 库里那 3 张表叫什么
  2. 源库 (测试 MySQL 8.0) 上 hly_accesscard 有哪些表
  3. 源库实例上有哪些业务库
"""
import subprocess
import sys

HOST = "root@172.20.2.134"
ROOT = "/opt/archery/prod"

CODE = r'''
from sql.models import Instance
from sql.extensions.ddl_sync.services import compute_diff as CD

doris = Instance.objects.filter(db_type="doris").first()
for db in ("ods",):
    try:
        ts = CD._fetch_tables(doris, db)
        print("=== Doris %s / %s : %d 张表 ===" % (doris.instance_name, db, len(ts)))
        for t in sorted(ts):
            print("  %s" % t)
    except Exception as e:
        print("Doris %s 扫表失败: %s" % (db, e))

for inst in Instance.objects.filter(db_type="mysql").exclude(host="h"):
    print("")
    print("=== 源实例 %s (%s:%s) ===" % (inst.instance_name, inst.host, inst.port))
    try:
        conn = inst.get_username_password()
        import pymysql
        c = pymysql.connect(host=inst.host, port=inst.port, user=conn[0],
                            password=conn[1], charset="utf8mb4", connect_timeout=5)
        cur = c.cursor()
        cur.execute("SHOW DATABASES")
        dbs = [r[0] for r in cur.fetchall()]
        print("  库: %s" % dbs)
        for db in dbs:
            if db in ("information_schema", "performance_schema", "mysql", "sys", "archery", "test_archery"):
                continue
            try:
                cur.execute("SHOW TABLES FROM `%s`" % db)
                ts = [r[0] for r in cur.fetchall()]
                print("    %s: %d 张表 %s" % (db, len(ts), ts[:12]))
            except Exception as e:
                print("    %s: 扫表失败 %s" % (db, e))
        c.close()
    except Exception as e:
        print("  连接失败: %s" % e)
'''

assert "'" not in CODE, "CODE 里不能出现单引号"

remote = "cd %s && echo '%s' | PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell" % (ROOT, CODE)

r = subprocess.run(
    ["ssh", "-o", "StrictHostKeyChecking=no", HOST, remote],
    capture_output=True, timeout=300,
)
sys.stdout.write(r.stdout.decode("utf-8", errors="replace"))
err = r.stderr.decode("utf-8", errors="replace")
if err.strip():
    sys.stderr.write(err[:3000])
print("__RC__=%d" % r.returncode)
