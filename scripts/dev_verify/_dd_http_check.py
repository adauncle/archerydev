# -*- coding: UTF-8 -*-
"""134 dev 真跑：真实 HTTP 打会话管理三个端点，看视图层返回体。

要点：
- sessionid 放进 cookie jar（不能用手写 Cookie 头，那会挡掉 jar 里的 csrftoken）
- 必须先 GET 一次带 {% csrf_token %} 的页面（/login/）拿到 csrftoken cookie，
  否则 POST 被 CsrfViewMiddleware 挡成 403（真实浏览器登录后一直带着这个 cookie）
"""
import io
import json
import logging
import http.cookiejar
import urllib.parse
import urllib.request

logging.disable(logging.CRITICAL)

from django.test import Client

from sql.models import Users

OUT = io.open("/tmp/_dd_http_out.txt", "w", encoding="utf-8")


def w(s=""):
    OUT.write(str(s) + "\n")


su = Users.objects.filter(is_superuser=True).first()
c = Client()
c.force_login(su)
key = c.cookies["sessionid"].value
BASE = "http://127.0.0.1:9003"

jar = http.cookiejar.CookieJar()
jar.set_cookie(http.cookiejar.Cookie(
    version=0, name="sessionid", value=key, port=None, port_specified=False,
    domain="127.0.0.1", domain_specified=False, domain_initial_dot=False,
    path="/", path_specified=True, secure=False, expires=None, discard=True,
    comment=None, comment_url=None, rest={}, rfc2109=False,
))
opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))


def _csrf():
    for ck in jar:
        if ck.name == "csrftoken":
            return ck.value
    return ""


def get(path):
    req = urllib.request.Request(BASE + path)
    with opener.open(req, timeout=40) as r:
        return r.status, r.read().decode("utf-8", "replace")


def post(path, data):
    req = urllib.request.Request(
        BASE + path,
        data=urllib.parse.urlencode(data).encode(),
        headers={"X-CSRFToken": _csrf(), "X-Requested-With": "XMLHttpRequest"},
    )
    with opener.open(req, timeout=40) as r:
        return r.status, r.read().decode("utf-8", "replace")


# 登录页渲染 {% csrf_token %} -> Django 下发 csrftoken cookie
# 注意：已登录状态下访问 /login/ 会 302 重定向，拿不到 token -> 用干净的 jar 取
anon_jar = http.cookiejar.CookieJar()
anon_opener = urllib.request.build_opener(
    urllib.request.HTTPCookieProcessor(anon_jar)
)
with anon_opener.open(urllib.request.Request(BASE + "/login/"), timeout=40) as r:
    r.read()
for ck in list(anon_jar):
    if ck.name == "csrftoken":
        jar.set_cookie(ck)
        break

st1, body1 = get("/dbdiagnostic/")
w("GET /login/            csrftoken=%s" % ("yes" if _csrf() else "NO"))
w("GET /dbdiagnostic/     http=%s bytes=%s" % (st1, len(body1)))
w("session user = %s" % su.username)
w("=" * 78)


for path in (
    "/db_diagnostic/process/",
    "/db_diagnostic/innodb_trx/",
    "/db_diagnostic/trxandlocks/",
):
    try:
        st, body = post(path, {"instance_name": "archery"})
    except Exception as e:
        w("%s -> REQUEST ERROR %r" % (path, e))
        continue
    w("")
    w("%s   http=%s  bytes=%s" % (path, st, len(body)))
    try:
        j = json.loads(body)
    except Exception:
        w("  NOT JSON: %s" % body[:300])
        continue
    w("  status  = %s" % j.get("status"))
    w("  msg     = %s" % str(j.get("msg"))[:220])
    w("  rows    = %s" % len(j.get("rows") or []))
    if "held_locks" in j:
        w("  held_locks = %s" % len(j["held_locks"]))
    if "stats" in j:
        w("  stats      = %s" % j["stats"])
    if "scope" in j:
        w("  scope      = %s" % j["scope"])
    if j.get("warning"):
        w("  warning    = %s" % str(j["warning"])[:220])
    for r in (j.get("rows") or [])[:6]:
        w("    - %s" % {k: str(v)[:70] for k, v in r.items()})
    for r in (j.get("held_locks") or [])[:8]:
        w("    H %s" % {k: str(v)[:70] for k, v in r.items()})

# ---- 口径参数生效验证（min_duration / limit）----
w("")
w("=" * 78)
w("口径参数生效验证")
w("=" * 78)
for label, payload in (
    ("min_duration=60", {"instance_name": "archery", "min_duration": "60"}),
    ("min_duration=0&limit=2", {"instance_name": "archery", "min_duration": "0", "limit": "2"}),
    ("min_duration=abc(非法)", {"instance_name": "archery", "min_duration": "abc"}),
):
    try:
        st, body = post("/db_diagnostic/innodb_trx/", payload)
        j = json.loads(body)
    except Exception as e:
        w("%s -> REQUEST ERROR %r" % (label, e))
        continue
    w("%-24s http=%s status=%s rows=%s scope=%s"
      % (label, st, j.get("status"), len(j.get("rows") or []), j.get("scope")))

OUT.close()
print("HTTP CHECK DONE")
