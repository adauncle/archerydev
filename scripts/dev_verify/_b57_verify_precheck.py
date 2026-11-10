# -*- coding: utf-8 -*-
"""DBA-bug 57 —— 用**新代码**在「可写 + 残留复制配置」的落点上跑预检第 6 关。

跑法: cd /opt/archery/prod && venv/bin/python manage.py shell < /tmp/_b57_verify_precheck.py

落点 = 127.0.0.9:16446 -> 127.0.0.2:3307 (X, 可写, 带残留复制配置)
      —— 与生产 cluster1 (172.20.2.9:6446 -> .205:3306) 同构
预期: 第 6 关 PASS, 消息里带「残留复制配置（复制线程未运行），不影响 DDL」
"""
import json

from django.conf import settings

from sql.extensions.ddl_gh_ost.services import db as db_svc
from sql.extensions.ddl_gh_ost.services import precheck as precheck_svc

# 关掉 dev-only 兜底, 走 instance 分支
settings.CUSTOM_GH_OST_PRECHECK_HOST = ""

GROUP_HOST = "127.0.0.9"
PROXY_PORT = 16446


class FakeInstance:
    def __init__(self, port):
        self.instance_name = "b57 可写但带残留复制配置"
        self.host = GROUP_HOST
        self.port = port
        self.db_name = "b54_test"

    def get_username_password(self):
        return "root", ""


inst = FakeInstance(PROXY_PORT)

ident = db_svc.detect_target_identity(inst)
print("IDENT=" + json.dumps(ident, ensure_ascii=False, default=str))

res = precheck_svc.check_target_readonly(inst, "b54_test")
print("CHECK=" + json.dumps(res, ensure_ascii=False, default=str))

print("VERDICT=" + ("PASS" if res["passed"] else "FAIL"))
