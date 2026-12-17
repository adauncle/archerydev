# -*- coding: utf-8 -*-
"""110 prod: Django admin 登录页 CSRF 403 的只读排查（零写库）。

查 4 件事:
1. prod 上 CSRF / session 相关 settings 的实际取值（env 驱动，线上可能与仓库不同）
2. GET /admin/login/ 是否种下 csrftoken cookie、页面里有没有 csrfmiddlewaretoken
3. 带 token POST /admin/login/（密码故意错）→ 走 CSRF 校验的话应返 200 + 登录页，
   返 403 说明 CSRF 拦下了（与用户截图同款）
4. 不带 token POST → 403（对照组）
"""
import os

import django
from django.conf import settings
from django.test import Client

print("Django =", django.get_version(), "| Python =", os.sys.version.split()[0])
print("=== 1. CSRF / session 相关 settings ===")
for k in [
    "CSRF_COOKIE_NAME", "CSRF_COOKIE_DOMAIN", "CSRF_COOKIE_PATH",
    "CSRF_COOKIE_SECURE", "CSRF_COOKIE_HTTPONLY", "CSRF_USE_SESSIONS",
    "CSRF_HEADER_NAME", "CSRF_TRUSTED_ORIGINS", "CSRF_FAILURE_VIEW",
    "SESSION_ENGINE", "SESSION_COOKIE_NAME", "SESSION_COOKIE_DOMAIN",
    "SESSION_COOKIE_PATH", "SESSION_COOKIE_SECURE", "SESSION_COOKIE_HTTPONLY",
    "SESSION_COOKIE_AGE", "SESSION_SAVE_EVERY_REQUEST", "ENABLE_CAS",
    "ALLOWED_HOSTS", "DEBUG", "SECURE_SSL_REDIRECT", "SECURE_PROXY_SSL_HEADER",
]:
    print("  %-24s = %r" % (k, getattr(settings, k, "<未设置>")))

print("=== 2. GET /admin/login/ ===")
c = Client(enforce_csrf_checks=True)
resp = c.get("/admin/login/", HTTP_HOST="127.0.0.1")
print("  status =", resp.status_code)
print("  response.cookies keys =", list(resp.cookies.keys()))
print("  response.cookies 含 csrftoken ->", "csrftoken" in resp.cookies)
print("  Set-Cookie 头 ->", resp.headers.get("Set-Cookie", "")[:200])
body = resp.content.decode("utf-8", "replace")
print("  页面含 csrfmiddlewaretoken ->", "csrfmiddlewaretoken" in body)
import re  # noqa: E402

m = re.search(r'name="csrfmiddlewaretoken" value="([^"]*)"', body)
token = m.group(1) if m else ""
print("  页面里的 token ->", token[:24], "...(len=%d)" % len(token))
print("  session 里的 key ->", sorted(c.session.keys()))

print("=== 3. 带 token POST /admin/login/（密码故意错，只看 CSRF 结果） ===")
r2 = c.post(
    "/admin/login/",
    data={"username": "__csrf_probe__", "password": "__wrong__", "csrfmiddlewaretoken": token,
          "next": "/admin/sql/users/"},
    HTTP_HOST="127.0.0.1",
)
print("  status =", r2.status_code, "(403 = 被 CSRF 拦; 200 = CSRF 过了, 走的是登录失败)")
b2 = r2.content.decode("utf-8", "replace")
for kw in ["CSRF token from POST incorrect", "CSRF cookie not set",
           "No CSRF token in POST", "请输入正确的", "correct username and password",
           "csrfmiddlewaretoken"]:
    if kw in b2:
        print("  响应里出现:", kw)

print("=== 4. 对照: 不带 token POST ===")
c2 = Client(enforce_csrf_checks=True)
r3 = c2.post(
    "/admin/login/",
    data={"username": "__csrf_probe__", "password": "__wrong__"},
    HTTP_HOST="127.0.0.1",
)
print("  status =", r3.status_code, "(403 = 被 CSRF 拦, 对照组)")
