# -*- coding: utf-8 -*-
"""DBA-bug 54 —— 生成 gh-ost A/B 命令 + 跑预检对照 (134 dev 演练)。

跑法: cd /opt/archery/prod && venv/bin/python manage.py shell < /tmp/_b54_gen_cmd.py

产出 (stdout, 供 bash 脚本解析):
  CMD_OLD=<gh-ost 命令, --port=3307>      # 模拟修复前: 端口被换成 @@port
  CMD_NEW=<gh-ost 命令, --port=16446>     # 修复后: 保持 instance 配置端口
  PRECHECK_REPLICA=<summary>               # 预检打副本落点 -> 应 FAIL
  PRECHECK_MASTER=<summary>                # 预检打 master 落点 -> 应 PASS
"""
import os
import shlex

from django.conf import settings

from sql.extensions.ddl_gh_ost.services import db as db_svc
from sql.extensions.ddl_gh_ost.services import runner as runner_svc
from sql.extensions.ddl_gh_ost.services.precheck import run_all_prechecks

# 关掉 dev-only 的 .env 兜底, 让 _get_creds 走 instance 分支 (模拟生产)
settings.CUSTOM_GH_OST_PRECHECK_HOST = ""

GROUP_HOST = "127.0.0.9"       # 模拟 MySQL 群前端
PROXY_PORT = 16446              # instance 配置的 proxy 读写端口 -> master
REPLICA_PORT = 3307             # MySQL 报 @@port 的那个端口 -> 只读 replica

DB_NAME = "b54_test"
TABLE = "t_b54"
ALTER = "ADD INDEX idx_c2 (c2)"

USER = "root"          # X 实例 (master 角色) 的 root@%
PWD = ""


class FakeInstance:
    """模拟 Archery Instance (host=群前端, port=proxy 读写端口)。"""

    def __init__(self, port):
        self.instance_name = "b54 物流-好慧运-变更"
        self.host = GROUP_HOST
        self.port = port
        self.db_name = DB_NAME

    def get_username_password(self):
        return USER, PWD


task = type("FakeTask", (), {})()
task.id = 9001
task.task_type = "ghost"
task.workflow_id = None
task.workflow = None
task.db_name = DB_NAME
task.table_name = TABLE
task.max_load_threads_running = 100
task.alter_statement = "ALTER TABLE %s %s" % (TABLE, ALTER)

inst = FakeInstance(PROXY_PORT)

# ---- 1. 新代码生成的命令 ----
cmd_new = runner_svc.build_ghost_command(task, instance=inst)

# ---- 2. 探测到的真实端口 (旧代码会换成它) ----
detected = db_svc._detect_actual_mysql_port(GROUP_HOST, PROXY_PORT, USER, PWD)

cmd_old = []
for c in cmd_new:
    if c.startswith("--port="):
        cmd_old.append("--port=%s" % detected)
    else:
        cmd_old.append(c)

print("DETECTED_PORT=%s" % detected)
print("CMD_NEW=%s" % " ".join(shlex.quote(c) for c in cmd_new))
print("CMD_OLD=%s" % " ".join(shlex.quote(c) for c in cmd_old))

# ---- 3. 预检对照: 打副本落点 / 打 master 落点 ----
def precheck(port):
    rep = run_all_prechecks(
        workflow=None,
        instance=FakeInstance(port),
        db_name=DB_NAME,
        table_name=TABLE,
        alter_sql="ALTER TABLE %s %s" % (TABLE, ALTER),
    )
    checks = " | ".join(
        "%s=%s" % (c["name"], "PASS" if c["passed"] else "FAIL") for c in rep["checks"]
    )
    return "passed=%s summary=%s || %s" % (rep["passed"], rep["summary"], checks)


print("PRECHECK_REPLICA=%s" % precheck(REPLICA_PORT))
print("PRECHECK_MASTER=%s" % precheck(PROXY_PORT))
