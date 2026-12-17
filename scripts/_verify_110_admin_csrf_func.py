# -*- coding: utf-8 -*-
"""110 prod: admin 登录 CSRF 修复的**功能验证**（零净写入）。

生产红线: 不碰真实业务数据。
做法: 整个验证包在 transaction.atomic() 里, 结束时 transaction.set_rollback(True)
      -> 期间产生的所有写(session 行 / last_login 等)全部回滚, 净写入 = 0。
      验证前后对比目标用户的 last_login, 证明没被改。

验证三条分支:
  ① /admin/login/ + 已认证且 is_staff + 旧 token -> 应 302 跳回 next (修复前是 403)
  ② /admin/login/ + 非 staff + 旧 token         -> 应 403 + 本站的说明页
  ③ 其它路径 + 旧 token                        -> 应仍是 Django 默认的 403
外加 A/B 对照: 换回 Django 默认 CSRF_FAILURE_VIEW 时 ① 应变回 403。
"""
import re

from django.conf import settings
from django.db import transaction
from django.middleware.csrf import _get_new_csrf_string
from django.test import Client, override_settings

from sql.models import Users

NEXT_URL = "/admin/sql/users/"
LOGIN_URL = "/admin/login/?next=%s" % NEXT_URL


def csrf_token_from(html):
    m = re.search(r'name="csrfmiddlewaretoken" value="([^"]*)"', html)
    return m.group(1) if m else ""


def make_client(user):
    """已登录的 client, 并返回一个**当前有效**的 csrf token。

    force_login 会走 auth.login() -> rotate_token(), 所以登录后必须重新取一次 token。
    """
    c = Client(enforce_csrf_checks=True)
    c.force_login(user)
    resp = c.get("/admin/", HTTP_HOST="127.0.0.1")
    token = csrf_token_from(resp.content.decode("utf-8", "replace"))
    return c, token


def stale_out_token(client):
    """模拟『登录成功后 rotate_token() 把 cookie 换掉』-> 手里这个 token 变旧了。

    rotate_token() 的效果就是往 cookie 里写一个新的 secret, 这里照做一遍。
    """
    client.cookies["csrftoken"] = _get_new_csrf_string()


staff = Users.objects.filter(is_staff=True, is_active=True).order_by("id").first()
plain = Users.objects.filter(is_staff=False, is_active=True).order_by("id").first()
print("staff 账号 =", staff.username, "| plain 账号 =", plain.username)
last_login_before = staff.last_login
print("staff.last_login (验证前) =", last_login_before)

try:
    with transaction.atomic():
        print("\n=== ① 已认证且 is_staff + 旧 token -> 应 302 跳回 next ===")
        c, token = make_client(staff)
        stale_out_token(c)
        r = c.post(LOGIN_URL, data={"username": staff.username, "password": "x",
                                     "csrfmiddlewaretoken": token, "next": NEXT_URL},
                   HTTP_HOST="127.0.0.1")
        print("  status =", r.status_code, "(修复前是 403)")
        print("  Location =", r.headers.get("Location"))
        body = r.content.decode("utf-8", "replace")
        print("  含 'CSRF token from POST incorrect' ->",
              "CSRF token from POST incorrect" in body)

        print("\n=== ① 的 A/B 对照: Django 默认 CSRF_FAILURE_VIEW ===")
        with override_settings(CSRF_FAILURE_VIEW="django.views.csrf.csrf_failure"):
            c2, token2 = make_client(staff)
            stale_out_token(c2)
            r2 = c2.post(LOGIN_URL, data={"username": staff.username, "password": "x",
                                          "csrfmiddlewaretoken": token2, "next": NEXT_URL},
                         HTTP_HOST="127.0.0.1")
        print("  status =", r2.status_code, "(对照组: Django 默认下确实是 403)")
        print("  含 'CSRF token from POST incorrect' ->",
              "CSRF token from POST incorrect" in r2.content.decode("utf-8", "replace"))

        print("\n=== ② 非 staff + 旧 token -> 应 403 + 本站说明页 ===")
        c3, token3 = make_client(plain)
        stale_out_token(c3)
        r3 = c3.post(LOGIN_URL, data={"username": plain.username, "password": "x",
                                      "csrfmiddlewaretoken": token3, "next": NEXT_URL},
                     HTTP_HOST="127.0.0.1")
        b3 = r3.content.decode("utf-8", "replace")
        print("  status =", r3.status_code)
        print("  含 '登录表单已失效' ->", "登录表单已失效" in b3)
        print("  含 '重新登录一次' ->", "重新登录一次" in b3)
        print("  含 Django 的 CSRF 失败页 ->", "CSRF token from POST incorrect" in b3)

        print("\n=== ③ 其它路径 + 旧 token -> 应仍是 Django 默认 403 ===")
        c4, token4 = make_client(plain)
        stale_out_token(c4)
        r4 = c4.post("/authenticate/", data={"username": "x", "password": "y",
                                             "csrfmiddlewaretoken": token4},
                     HTTP_HOST="127.0.0.1")
        b4 = r4.content.decode("utf-8", "replace")
        print("  status =", r4.status_code)
        print("  含本站说明页 ->", "登录表单已失效" in b4, "(应为 False)")
        print("  含 Django 的 CSRF 失败页 ->", "CSRF" in b4)

        # 强制回滚: 期间所有的写(session 行 / last_login)都不落库
        transaction.set_rollback(True)
        print("\n=== 已标记回滚 ===")
finally:
    pass

staff.refresh_from_db()
print("\n=== 零净写入核对 ===")
print("staff.last_login (验证后) =", staff.last_login)
print("未变 ->", staff.last_login == last_login_before)
print("CSRF_FAILURE_VIEW =", settings.CSRF_FAILURE_VIEW)
