# -*- coding: utf-8 -*-
"""110 prod: 发布后重启前的静态检查（只读，零写库）。

1. py_compile 两个改动文件
2. settings.CSRF_FAILURE_VIEW 取值
3. common.views.csrf_failure 可导入 + 签名
4. 模板能渲染
5. 路由 resolve 不受影响
"""
import inspect
import py_compile

BASE = "/dbdata/archery_v114_c9236a0"

print("=== 1. py_compile ===")
for rel in ["common/views.py", "archery/settings.py"]:
    p = BASE + "/" + rel
    try:
        py_compile.compile(p, doraise=True)
        print("  OK", rel)
    except Exception as e:
        print("  FAIL", rel, repr(e))

print("=== 2. settings ===")
from django.conf import settings

print("  CSRF_FAILURE_VIEW =", getattr(settings, "CSRF_FAILURE_VIEW", "<未设置>"))
print("  DEBUG =", settings.DEBUG)
print("  Django =", __import__("django").get_version())

print("=== 3. 视图 ===")
from common.views import csrf_failure

print("  common.views.csrf_failure ->", csrf_failure)
print("  签名 =", inspect.signature(csrf_failure))
print("  ADMIN_LOGIN_PATH =", __import__("common.views", fromlist=["x"]).ADMIN_LOGIN_PATH)

print("=== 4. 模板渲染 ===")
from django.template.loader import get_template

t = get_template("errors/csrf_expired.html")
html = t.render({"login_url": "/admin/login/?next=%2Fadmin%2Fsql%2Fusers%2F",
                 "next_url": "/admin/sql/users/"})
print("  渲染长度 =", len(html))
print("  含 '登录表单已失效' ->", "登录表单已失效" in html)
print("  含重新登录链接 ->", "/admin/login/?next=" in html)

print("=== 5. 路由 resolve ===")
from django.urls import resolve

for url in ["/admin/login/", "/admin/sql/users/", "/gh_ost/rebuild/select/"]:
    try:
        m = resolve(url)
        print("  OK  %-28s -> %s" % (url, m.func.__name__))
    except Exception as e:
        print("  FAIL", url, repr(e))
