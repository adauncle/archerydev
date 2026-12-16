# -*- coding: utf-8 -*-
"""110 prod: 碎片回收批次进度页发布后的只读复核（零写库）。

覆盖 4 件事:
1. 线上 5 个文件的 md5（与本地发布版一致 = 发布的确实是本次代码）
2. 4 个新/改路由能否 resolve（URLConf 已生效）
3. 批次页模板能否渲染出合法的 `var IDS = [...]`（JS 字面量没再坏）
4. CSRF 全栈 A/B：带 token 放行 / 不带 token 403

零写库技巧: SESSION_ENGINE 临时换成 signed_cookies -> 会话在 cookie 里, 不写 django_session。
"""
import hashlib
import os

from django.conf import settings
from django.template.loader import render_to_string
from django.test import Client
from django.urls import resolve

BASE = "/dbdata/archery_v114_c9236a0"
FILES = [
    "sql/extensions/ddl_gh_ost/views.py",
    "sql/extensions/ddl_gh_ost/urls.py",
    "sql/extensions/ddl_gh_ost/templates/ddl_gh_ost/rebuild_select.html",
    "sql/extensions/ddl_gh_ost/templates/ddl_gh_ost/progress_rebuild_pending.html",
    "sql/extensions/ddl_gh_ost/templates/ddl_gh_ost/progress_rebuild_batch.html",
]

print("=== 1. 线上文件 md5 ===")
for rel in FILES:
    p = os.path.join(BASE, rel)
    if not os.path.exists(p):
        print("MISSING  %s" % rel)
        continue
    with open(p, "rb") as f:
        h = hashlib.md5(f.read()).hexdigest()
    st = os.stat(p)
    print("%s  %s  owner=%s:%s mode=%s" % (h, rel, st.st_uid, st.st_gid, oct(st.st_mode & 0o777)))

print("=== 2. 路由 resolve ===")
for url in [
    "/gh_ost/rebuild/progress/batch/",
    "/gh_ost/rebuild/batch_status/",
    "/gh_ost/rebuild/progress/pending/",
    "/gh_ost/rebuild/select/",
]:
    try:
        m = resolve(url)
        print("OK   %-42s -> %s" % (url, m.func.__name__))
    except Exception as e:
        print("FAIL %-42s -> %r" % (url, e))

print("=== 3. 批次页模板渲染 ===")
html = render_to_string(
    "ddl_gh_ost/progress_rebuild_batch.html",
    {"ids": [104, 112], "since": 0, "count": 2},
)
for line in html.splitlines():
    s = line.strip()
    if s.startswith("var IDS") or s.startswith("var SINCE") or s.startswith("var COUNT"):
        print("  ", s)
print("  包含 'var IDS = [104,112];' ->", "var IDS = [104,112];" in html)
print("  包含裸逗号列表 'var IDS = 104,112;' ->", "var IDS = 104,112;" in html)

print("=== 4. CSRF 全栈 A/B（enforce_csrf_checks=True） ===")
settings.SESSION_ENGINE = "django.contrib.sessions.backends.signed_cookies"
from sql.models import Users  # noqa: E402

su = Users.objects.filter(is_superuser=True).order_by("id").first()
print("superuser =", getattr(su, "username", None))

c = Client(enforce_csrf_checks=True)
c.force_login(su)
resp = c.get("/gh_ost/rebuild/select/", HTTP_HOST="127.0.0.1")
print("GET 选表页 ->", resp.status_code, "| response.cookies 含 csrftoken ->",
      "csrftoken" in resp.cookies)
token = resp.cookies["csrftoken"].value if "csrftoken" in resp.cookies else ""
r2 = c.post(
    "/gh_ost/rebuild/start/",
    data={"instance_id": 999999, "db": "no_such_db", "table": "no_such_table"},
    HTTP_X_CSRFTOKEN=token,
    HTTP_HOST="127.0.0.1",
)
print("POST 带 token ->", r2.status_code, "(非 403 = 没被 CSRF 拦)", r2.content[:120])

c2 = Client(enforce_csrf_checks=True)
c2.force_login(su)
r3 = c2.post(
    "/gh_ost/rebuild/start/",
    data={"instance_id": 999999, "db": "no_such_db", "table": "no_such_table"},
    HTTP_HOST="127.0.0.1",
)
print("POST 不带 token ->", r3.status_code, "(403 = 被 CSRF 拦, 对照组)")
import django  # noqa: E402

print("Django =", django.get_version(), "| Python =", os.sys.version.split()[0])
