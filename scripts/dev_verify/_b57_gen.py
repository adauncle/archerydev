# -*- coding: utf-8 -*-
"""DBA-bug 57 —— 生成一条指向「可写 + 残留复制配置」落点的 gh-ost 命令。

跑法: cd /opt/archery/prod && venv/bin/python manage.py shell < /tmp/_b57_gen.py

落点 = 127.0.0.9:16446 -> 127.0.0.2:3307 (X, 可写, 带残留复制配置)
复制源 = 127.0.0.3:3308 (Y, read_only=1 super_read_only=1, 可达)
"""
import shlex

from django.conf import settings

from sql.extensions.ddl_gh_ost.services import runner as runner_svc

# 关掉 dev-only 兜底, 走 instance 分支
settings.CUSTOM_GH_OST_PRECHECK_HOST = ""

GROUP_HOST = "127.0.0.9"
PROXY_PORT = 16446

DB_NAME = "b54_test"
TABLE = "t_b54"
ALTER = "ADD INDEX idx_c2 (c2)"


class FakeInstance:
    def __init__(self, port):
        self.instance_name = "b57 可写但带残留复制配置"
        self.host = GROUP_HOST
        self.port = port
        self.db_name = DB_NAME

    def get_username_password(self):
        return "root", ""


task = type("FakeTask", (), {})()
task.id = 9002
task.task_type = "ghost"
task.workflow_id = None
task.workflow = None
task.db_name = DB_NAME
task.table_name = TABLE
task.max_load_threads_running = 100
task.alter_statement = "ALTER TABLE %s %s" % (TABLE, ALTER)

cmd = runner_svc.build_ghost_command(task, instance=FakeInstance(PROXY_PORT))
print("CMD_NEW=%s" % " ".join(shlex.quote(c) for c in cmd))
