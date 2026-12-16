# -*- coding: utf-8 -*-
"""只读最终确认: 110 prod 上**完整 HTTP 栈**下, 选表页的响应是否带 Set-Cookie: csrftoken。

零写入技巧: 把 SESSION_ENGINE 临时换成 signed_cookies -> 会话存在 cookie 里,
不往 django_session 写任何行; 用完只在本进程内, 不改 settings 文件。

同时验证: 用这个 csrftoken 去 POST rebuild/start/ 不再被 CSRF 拦 (403)。
注意 POST 用的是**不存在的实例**, 预期是业务错误而不是 403 —— 这里只看 CSRF 结果。
"""
from django.conf import settings
from django.test import Client

settings.SESSION_ENGINE = "django.contrib.sessions.backends.signed_cookies"

from sql.models import Users  # noqa: E402

su = Users.objects.filter(is_superuser=True).order_by("id").first()
print("superuser =", getattr(su, "username", None))

# ★ enforce_csrf_checks=True: 测试客户端默认**关闭** CSRF 校验,
#   不开这个开关, POST 就不会走 CSRF 检查, 对照组没有意义。
c = Client(enforce_csrf_checks=True)
c.force_login(su)

resp = c.get("/gh_ost/rebuild/select/", HTTP_HOST="127.0.0.1")
print("GET /gh_ost/rebuild/select/ ->", resp.status_code)
sc = resp.headers.get("Set-Cookie", "")
print("Set-Cookie 含 csrftoken ->", "csrftoken" in sc)
print("完整 Set-Cookie ->", sc[:160])
print("response.cookies 含 csrftoken ->", "csrftoken" in resp.cookies)

token = resp.cookies["csrftoken"].value if "csrftoken" in resp.cookies else ""
print("--- 拿这个 token 去 POST rebuild/start/ ---")
r2 = c.post(
    "/gh_ost/rebuild/start/",
    data={"instance_id": 999999, "db": "no_such_db", "table": "no_such_table"},
    HTTP_X_CSRFTOKEN=token,
    HTTP_HOST="127.0.0.1",
)
print("POST /gh_ost/rebuild/start/ ->", r2.status_code,
      "(非 403 = 没被 CSRF 拦)")
print("响应前 200 字符 ->", r2.content[:200])

print("--- 对照: 不带 token ---")
c2 = Client(enforce_csrf_checks=True)
c2.force_login(su)
r3 = c2.post(
    "/gh_ost/rebuild/start/",
    data={"instance_id": 999999, "db": "no_such_db", "table": "no_such_table"},
    HTTP_HOST="127.0.0.1",
)
print("POST (无 token) ->", r3.status_code, "(403 = 被 CSRF 拦, 对照组)")
