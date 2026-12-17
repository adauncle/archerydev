# -*- coding: utf-8 -*-
"""134 dev 端到端: 复刻线上「Django admin 登录表单被提交两次」的真实链路。

用真实 HTTP + cookie jar（行为等同浏览器），打 134 dev 的 gunicorn：
    GET  /login/                                  -> 拿 Archery 的 csrftoken
    POST /authenticate/                           -> 用普通账号登录 Archery
    GET  /admin/login/?next=/admin/sql/users/     -> 拿 admin 登录表单的 token
    POST /admin/login/?next=...  (staff 凭据)      -> 第 1 次提交: 登录成功(302), 服务端 rotate cookie
    POST /admin/login/?next=...  (同一个旧 token)  -> 第 2 次提交: 修复前 403 / 修复后 302

跑完清理临时用户。
"""
import http.cookiejar
import re
import urllib.error
import urllib.parse
import urllib.request

from sql.models import Users

BASE = "http://127.0.0.1:9003"
PLAIN_USER = "e2e_admin_plain_tmp"
PLAIN_PWD = "e2e_admin_plain_pwd"
STAFF_USER = "e2e_admin_staff_tmp"
STAFF_PWD = "e2e_admin_staff_pwd"
NEXT_URL = "/admin/sql/users/"


def make_opener():
    jar = http.cookiejar.CookieJar()
    return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar)), jar


def get(opener, path):
    try:
        r = opener.open(BASE + path, timeout=30)
        return r.getcode(), r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def post(opener, path, data):
    body = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(BASE + path, data=body, method="POST")
    req.add_header("Content-Type", "application/x-www-form-urlencoded")
    req.add_header("Referer", BASE + path)
    try:
        r = opener.open(req, timeout=30)
        return r.getcode(), r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def csrf_from(html):
    m = re.search(r'name="csrfmiddlewaretoken" value="([^"]*)"', html)
    return m.group(1) if m else ""


def cookie_value(jar, name):
    for ck in jar:
        if ck.name == name:
            return ck.value
    return ""


print("=== 准备临时账号 ===")
Users.objects.filter(username__in=[PLAIN_USER, STAFF_USER]).delete()
Users.objects.create_user(username=PLAIN_USER, password=PLAIN_PWD)
Users.objects.create_user(
    username=STAFF_USER, password=STAFF_PWD, is_staff=True, is_superuser=True
)
print("plain / staff 账号已建")

try:
    opener, jar = make_opener()

    print("\n=== 1. Archery 主站登录（普通账号）===")
    code, html = get(opener, "/login/")
    print("GET /login/ ->", code)
    token = csrf_from(html)
    code, body = post(opener, "/authenticate/",
                      {"username": PLAIN_USER, "password": PLAIN_PWD,
                       "csrfmiddlewaretoken": token})
    print("POST /authenticate/ ->", code, body[:120])

    print("\n=== 2. 打开 Django admin 登录页 ===")
    code, html = get(opener, "/admin/login/?next=%s" % NEXT_URL)
    print("GET /admin/login/ ->", code)
    form_token = csrf_from(html)
    cookie_before = cookie_value(jar, "csrftoken")
    print("表单 token 前 16 =", form_token[:16])
    print("cookie csrftoken 前 16 =", cookie_before[:16])

    print("\n=== 3. 第一次提交（登录 admin）===")
    code, body = post(opener, "/admin/login/?next=%s" % NEXT_URL,
                      {"username": STAFF_USER, "password": STAFF_PWD,
                       "csrfmiddlewaretoken": form_token, "next": NEXT_URL})
    print("POST #1 ->", code, "(302 = 登录成功)")
    cookie_after = cookie_value(jar, "csrftoken")
    print("cookie csrftoken 前 16 =", cookie_after[:16],
          "->", "已轮换" if cookie_after != cookie_before else "未变")

    print("\n=== 4. 第二次提交（同一个旧 token，= 线上现场）===")
    code, body = post(opener, "/admin/login/?next=%s" % NEXT_URL,
                      {"username": STAFF_USER, "password": STAFF_PWD,
                       "csrfmiddlewaretoken": form_token, "next": NEXT_URL})
    print("POST #2 ->", code, "(修复前这里是 403)")
    if code == 403:
        print("  响应里含 'CSRF token from POST incorrect' ->",
              "CSRF token from POST incorrect" in body)
    else:
        print("  响应里含 'CSRF token from POST incorrect' ->",
              "CSRF token from POST incorrect" in body)

    print("\n=== 5. 目标页能否打开 ===")
    code, html = get(opener, NEXT_URL)
    print("GET %s -> %s (200 = 目标页正常)" % (NEXT_URL, code))

    print("\n=== 6. 分支②：token 真过期（非 staff 会话）-> 说明页 ===")
    opener2, jar2 = make_opener()
    code, html = get(opener2, "/login/")
    t2 = csrf_from(html)
    code, body = post(opener2, "/authenticate/",
                       {"username": PLAIN_USER, "password": PLAIN_PWD,
                        "csrfmiddlewaretoken": t2})
    print("Archery 主站登录 ->", code)
    code, html = get(opener2, "/admin/login/?next=%s" % NEXT_URL)
    print("GET /admin/login/ ->", code)
    bad_token = csrf_from(html) + "x"          # 故意改坏
    code, body = post(opener2, "/admin/login/?next=%s" % NEXT_URL,
                      {"username": STAFF_USER, "password": STAFF_PWD,
                       "csrfmiddlewaretoken": bad_token, "next": NEXT_URL})
    print("POST (坏 token) ->", code, "(403 + 说明页 = 分支②)")
    print("  含 '登录表单已失效' ->", "登录表单已失效" in body)
    print("  含 '重新登录一次' ->", "重新登录一次" in body)
    print("  含 Django 的 CSRF 失败页 ->", "CSRF token from POST incorrect" in body)
finally:
    Users.objects.filter(username__in=[PLAIN_USER, STAFF_USER]).delete()
    print("\n临时账号已清理")
