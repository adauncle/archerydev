#!/bin/bash
# 真实 HTTP 端到端: 走完整 Django 栈发起批量体检
set -u
cd /opt/archery/prod

PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell <<'PYEOF'
import re
import requests
from django.test import Client
from django.contrib.auth import get_user_model
from sql.models import ResourceGroup

BASE = "http://127.0.0.1:9003"
admin = get_user_model().objects.get(username="archery")

# ---- 1) 造真实 session ----
c = Client()
c.force_login(admin)
sessionid = c.session.session_key
print("真实 sessionid =", sessionid)

# ---- 2) 目标组 ----
g = ResourceGroup.objects.get(group_name="e2e_inspect_group")
print("目标资源组 gid=%s %r -> 实例 %s" % (
    g.group_id, g.group_name,
    list(g.instance_set.values_list("id", "instance_name"))))

# ---- 3) 真实 HTTP: 先 GET 拿 CSRF + 看下拉, 再 POST ----
s = requests.Session()
# ⚠️ 2026-10-29 加固: task_list 页现在渲染 {% csrf_token %} → 访问本页就会下发
#    csrftoken cookie, 不再依赖"登录页带下来的那个 cookie"。
#    (加固前: 必须先匿名 GET /login/ 拿 cookie, 否则 POST 403)
s.cookies.set("sessionid", sessionid)
r0 = s.get(BASE + "/sql_inspect/task_list/", timeout=30)
print("GET task_list ->", r0.status_code,
      "| 直接拿到 csrftoken cookie:", bool(s.cookies.get("csrftoken")))
opts = re.findall(r'<option value="(\d+)" data-count="(\d+)">([^<]+)<', r0.text)
print("GET task_list ->", r0.status_code)
print("下拉里的资源组 (%d 个):" % len(opts))
for v, cnt, name in opts:
    print("   value=%-3s count=%-2s %s" % (v, cnt, name))

csrf = s.cookies.get("csrftoken")
if not csrf:
    # 从页面里的 var CSRF = '...' 取 (批量体检弹窗模板渲染的)
    m = re.search(r"var CSRF\s*=\s*'([^']+)'", r0.text)
    csrf = m.group(1) if m else ""
print("csrftoken 拿到:", bool(csrf), "| 来源:", "cookie" if s.cookies.get("csrftoken") else "页面 var CSRF")

r = s.post(
    BASE + "/sql_inspect/api/batch_start/",
    data={"group_id": str(g.group_id), "csrfmiddlewaretoken": csrf},
    headers={"X-CSRFToken": csrf, "Referer": BASE + "/sql_inspect/task_list/"},
    timeout=60,
)
print("POST api_batch_start ->", r.status_code)
print("响应:", r.text[:500])
PYEOF

echo
echo "=== 任务落库核对 ==="
sleep 6
PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell <<'PYEOF'
from sql.extensions.sql_inspect.models import InspectTask
b = InspectTask.objects.filter(source="batch").order_by("-id")
print("batch 来源任务数:", b.count())
for t in b[:5]:
    print("  id=%s inst=%s status=%s score=%s created_by=%s" % (
        t.id, t.instance.instance_name, t.status, t.health_score,
        t.created_by.username))
PYEOF
