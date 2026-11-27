# -*- coding: utf-8 -*-
"""110 prod 只读 (最轻量) —— Doris 版本 + 历史镜像工单里的 varchar/char 影响面。

为什么这么轻:
    Doris 的 information_schema.TABLES / COLUMNS 在 334 张表上极慢 (试过, 15 分钟没回),
    所以**完全不碰 information_schema**:
      - 版本: SELECT VERSION() (秒回)
      - 现状: 用 SHOW TABLES LIMIT 抽样 + DESC 逐表 (快)
      - 影响面: 查 Archery 库里的历史镜像工单 (快)

**不传任何文件**: 代码经 echo 管道进 manage.py shell, 只 SELECT。
"""
import subprocess
import sys

HOST = "172.20.2.110"   # 只写 IP —— 写成 "root@IP" 下面再拼 "root@%s" 会变成 root@root@IP, ssh 一直重试 DNS
ROOT = "/dbdata/archery_v114_c9236a0"

CODE = r'''
import collections
import pymysql
from sql.models import Instance, SqlWorkflow, SqlWorkflowContent

inst = Instance.objects.get(db_type="doris")
creds = inst.get_username_password()
conn = pymysql.connect(host=inst.host, port=inst.port, user=creds[0],
                       password=creds[1], db="ods", charset="utf8mb4")
cur = conn.cursor()

cur.execute("SELECT VERSION()")
print("Doris 版本:", cur.fetchone()[0])

# SHOW TABLES 抽样 (不走 information_schema)
cur.execute("SHOW TABLES")
tables = [r[0] for r in cur.fetchall()]
print("ods 库表数:", len(tables))

sample = []
for pref in ("accard", "bill", "user", "wbar", "pay"):
    hit = [t for t in tables if t.startswith("ods_" + pref + "_")][:3]
    sample.extend(hit)
print("抽样 %d 张表" % len(sample))

by_type = collections.Counter()
by_len = collections.Counter()
chars = []
for t in sample:
    cur.execute("DESC `ods`.`%s`" % t)
    for row in cur.fetchall():
        name, typ = row[0], row[1]
        low = typ.lower()
        if low.startswith("varchar") or low.startswith("char"):
            by_type[typ.split("(")[0]] += 1
            ln = typ.split("(")[1].split(")")[0] if "(" in typ else "?"
            by_len[ln] += 1
            if low.startswith("char"):
                chars.append("%s.%s %s" % (t, name, typ))
print("")
print("=== 抽样表里的 varchar/char 列 ===")
print("  按类型: %s" % dict(by_type))
print("  按长度: %s" % dict(sorted(by_len.items(), key=lambda x: (x[0] == "?", x[0]))))
print("  char 列 %d 个:" % len(chars))
for c in chars[:15]:
    print("    %s" % c)

# 历史镜像工单里的 varchar/char ADD COLUMN
mws = list(SqlWorkflow.objects.filter(workflow_name__contains="[镜像]"))
print("")
print("=== 历史镜像工单 %d 条 ===" % len(mws))
hits = 0
for mw in mws:
    try:
        content = mw.sqlworkflowcontent.sql_content or ""
    except SqlWorkflowContent.DoesNotExist:
        continue
    for line in content.splitlines():
        ls = line.strip()
        up = ls.upper()
        if "ADD COLUMN" in up or "ADD  COLUMN" in up:
            low = ls.lower()
            if "varchar" in low or "char" in low:
                hits += 1
                print("  wf#%s  %s" % (mw.id, ls[:170]))
print("  含 varchar/char 的 ADD COLUMN 共 %d 条" % hits)
'''

assert "'" not in CODE, "CODE 里不能出现单引号"

remote = "cd %s && echo '%s' | PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell" % (ROOT, CODE)
r = subprocess.run(
    ["ssh", "-o", "StrictHostKeyChecking=no", "root@%s" % HOST, remote],
    capture_output=True, timeout=300,
)
sys.stdout.write(r.stdout.decode("utf-8", errors="replace"))
err = r.stderr.decode("utf-8", errors="replace")
if err.strip():
    sys.stderr.write(err[:3000])
print("__RC__=%d" % r.returncode)
