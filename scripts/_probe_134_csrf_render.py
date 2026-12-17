# -*- coding: utf-8 -*-
"""134 dev: 抓 CSRF 失败页渲染时的**原始**异常（测试客户端会原样抛出）。

只读为主：只建一个临时用户探针，跑完删掉。
"""
import re
import traceback

from django.test import Client

from sql.models import Users

PROBE_USER = "probe_csrf_render_tmp"

u = Users.objects.create_user(username=PROBE_USER, password="probe_pwd_x")
print("probe user created:", u.id)

try:
    c = Client(enforce_csrf_checks=True)
    c.force_login(u)
    r = c.get("/admin/login/?next=/admin/sql/users/", HTTP_HOST="127.0.0.1")
    print("GET /admin/login/ ->", r.status_code)
    m = re.search(r'name="csrfmiddlewaretoken" value="([^"]*)"', r.content.decode())
    token = m.group(1)

    print("--- POST 坏 token ---")
    bad = c.post(
        "/admin/login/?next=/admin/sql/users/",
        data={"username": PROBE_USER, "password": "probe_pwd_x",
              "csrfmiddlewaretoken": token + "x", "next": "/admin/sql/users/"},
        HTTP_HOST="127.0.0.1",
    )
    print("POST ->", bad.status_code)
    print("body 前 400 ->", bad.content[:400])

    print("--- 直接渲染 base.html ---")
    from django.template.loader import render_to_string

    html = render_to_string("base.html", {"request": r.wsgi_request})
    print("base.html 渲染长度 =", len(html))
except Exception:
    print("=== 原始异常 ===")
    traceback.print_exc()
finally:
    Users.objects.filter(username=PROBE_USER).delete()
    print("probe user deleted")
