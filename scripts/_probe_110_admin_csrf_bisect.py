# -*- coding: utf-8 -*-
"""110 prod: Django admin 登录 403 的决定性实验（零写库）。

SESSION_ENGINE 换成 signed_cookies -> 不写 django_session。
用 _unmask_cipher_token 把表单里的 csrfmiddlewaretoken 解成 secret,
跟浏览器实际带的 csrftoken cookie 比对 -> 直接看到 mismatch 是怎么发生的。

三条链路:
  A. 干净流程: 已登录(非 staff) -> /admin/sql/users/ -> /admin/login/ -> POST
  B. 旧表单:   先渲染 admin 登录表单 -> 中间发生 rotate(再登录一次) -> 提交旧表单
  C. 直接 POST admin 登录页(不经 /admin/sql/users/)
"""
import re

from django.conf import settings
from django.middleware.csrf import _unmask_cipher_token
from django.test import Client

settings.SESSION_ENGINE = "django.contrib.sessions.backends.signed_cookies"

from sql.models import Users  # noqa: E402


def secret_of(token):
    try:
        s = _unmask_cipher_token(token)
        return (s or "")[:12]
    except Exception as e:
        return "ERR:%r" % e


def dump(c, label):
    ck = c.cookies.get("csrftoken")
    return "%s cookie csrftoken=%s" % (label, (ck.value[:12] if ck else "<无>"))


print("=== 找用户 ===")
su = Users.objects.filter(is_superuser=True).order_by("id").first()
nonstaff = (Users.objects.filter(is_staff=False).order_by("id").first()
            or Users.objects.exclude(is_superuser=True).order_by("id").first())
print("superuser =", su.username, "| is_staff =", su.is_staff)
print("非 staff 候选 =", getattr(nonstaff, "username", None),
      "| is_staff =", getattr(nonstaff, "is_staff", None),
      "| is_superuser =", getattr(nonstaff, "is_superuser", None))

NEXT = "/admin/sql/users/"

print("\n=== A. 干净流程 ===")
c = Client(enforce_csrf_checks=True)
c.force_login(nonstaff)          # 模拟 Archery 登录(auth.login -> rotate_token)
print(" ", dump(c, "登录后"))
r = c.get("/admin/sql/users/", HTTP_HOST="127.0.0.1")
print("  GET /admin/sql/users/ ->", r.status_code, "| Location =", r.headers.get("Location"))
r2 = c.get("/admin/login/?next=%s" % NEXT, HTTP_HOST="127.0.0.1")
print("  GET /admin/login/ ->", r2.status_code)
body = r2.content.decode("utf-8", "replace")
m = re.search(r'name="csrfmiddlewaretoken" value="([^"]*)"', body)
tok = m.group(1) if m else ""
print(" ", dump(c, "渲染后"))
print("  表单 token 解出的 secret =", secret_of(tok))
ck = c.cookies.get("csrftoken")
cookie_secret = ""
if ck:
    cookie_secret = _unmask_cipher_token(ck.value)[:12]
print("  cookie secret             =", cookie_secret or "<无>")
r3 = c.post("/admin/login/",
            data={"username": nonstaff.username, "password": "__wrong__",
                  "csrfmiddlewaretoken": tok, "next": NEXT},
            HTTP_HOST="127.0.0.1")
b3 = r3.content.decode("utf-8", "replace")
print("  POST -> ", r3.status_code,
      "| 含 'CSRF token from POST incorrect' ->", "CSRF token from POST incorrect" in b3,
      "| 含 'Invalid username or password' ->", "Invalid username or password" in b3)

print("\n=== B. 旧表单 + 中途 rotate ===")
c2 = Client(enforce_csrf_checks=True)
c2.force_login(nonstaff)
rb = c2.get("/admin/login/?next=%s" % NEXT, HTTP_HOST="127.0.0.1")
bb = rb.content.decode("utf-8", "replace")
mb = re.search(r'name="csrfmiddlewaretoken" value="([^"]*)"', bb)
tok_b = mb.group(1) if mb else ""
ck_b = c2.cookies.get("csrftoken")
print("  渲染后 表单secret =", secret_of(tok_b), "| cookie secret =",
      (_unmask_cipher_token(ck_b.value)[:12] if ck_b else "<无>"))
# 模拟: 用户在另一个标签页登录了 Archery -> rotate_token -> cookie 变
c2.force_login(nonstaff)
ck_b2 = c2.cookies.get("csrftoken")
print("  再次登录(rotate)后 cookie secret =",
      (_unmask_cipher_token(ck_b2.value)[:12] if ck_b2 else "<无>"), " <- 变了")
rb2 = c2.post("/admin/login/",
              data={"username": nonstaff.username, "password": "__wrong__",
                    "csrfmiddlewaretoken": tok_b, "next": NEXT},
              HTTP_HOST="127.0.0.1")
bb2 = rb2.content.decode("utf-8", "replace")
print("  POST 旧表单 ->", rb2.status_code,
      "| 含 'CSRF token from POST incorrect' ->", "CSRF token from POST incorrect" in bb2)

print("\n=== C. 匿名直接 POST /admin/login/ ===")
c3 = Client(enforce_csrf_checks=True)
rc = c3.get("/admin/login/", HTTP_HOST="127.0.0.1")
print("  GET /admin/login/ ->", rc.status_code, "| Location =", rc.headers.get("Location"))
print("  (匿名被 CheckLoginMiddleware 302 到 /login/ —— admin 登录页对匿名不可达)")
