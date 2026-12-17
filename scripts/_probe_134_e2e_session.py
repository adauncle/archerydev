# -*- coding: utf-8 -*-
"""134 dev: 建一个临时 superuser 并造一条**真 session**, 把 sessionid 打出来。

用途: 给本机的 Chrome (puppeteer-core) 做 UI E2E —— 浏览器带这个 cookie 就能直接
进 /gh_ost/rebuild/select/, 不用走登录表单, 也不用手输密码。

用法: python scripts/_probe_run.py 134 scripts/_probe_134_e2e_session.py 300
输出: E2E_SESSION=<key>  /  E2E_USER=<username>
"""
from django.test import Client

from sql.models import Users

USER = "e2e_ui_probe_user"
PWD = "e2e_ui_probe_pwd_20261217"

Users.objects.filter(username=USER).delete()
u = Users.objects.create_superuser(USER, USER + "@test.local", PWD)

c = Client()
c.force_login(u)
key = c.cookies["sessionid"].value

print("E2E_USER=%s" % USER)
print("E2E_SESSION=%s" % key)
print("E2E_OK")
