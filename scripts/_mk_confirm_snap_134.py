"""生成"带 confirm 桩"的列表页静态快照, 用来验证「重跑 / 取消」按钮的**确认=是**路径。

为什么需要桩
------------
`sqlinsRerun` / `sqlinsCancel` 用的是浏览器原生 `confirm()`。
在自动化浏览器里原生对话框会被自动**取消** → 只能验到"用户点取消"的分支。
把 `window.confirm` 换成恒真的桩 = 等价于"人工点了确定", 其余 JS 一行不改。

⚠️ 快照由 Django test Client 以超级管理员真实渲染, 浏览器带着**真实 session cookie**
   访问 → AJAX 端点走的是真接口真鉴权, 不是打桩。

跑法:
  cd /opt/archery/prod && source venv/bin/activate && python manage.py shell < /root/_mk_confirm_snap_134.py
"""
import os

from django.test import Client

from sql.models import Users

BASE = "/opt/archery/prod/static"
os.makedirs(BASE, exist_ok=True)

su = Users.objects.filter(is_superuser=True).first()
c = Client()
c.force_login(su)

HOST = {"HTTP_HOST": "127.0.0.1:9003"}
r = c.get("/sql_inspect/task_list/", **HOST)
html = r.content.decode("utf-8")
print("列表页 status=%s len=%d" % (r.status_code, len(html)))

STUB = ('<script>/* E2E 桩: 原生 confirm 在自动化环境会被自动取消, '
        '这里换成恒真 = 等价于人工点"确定" */\n'
        'window.confirm = function () { return true; };\n'
        'window.__sqlins_confirm_stub = true;\n'
        '</script>\n')

# 插到 inspect.js 之前 (必须在业务 JS 之前, 但 confirm 是调用时才取, 位置不敏感)
MARK = '<script src="/static/sql_inspect/inspect.js"></script>'
if MARK in html:
    html = html.replace(MARK, STUB + MARK, 1)
    print("已注入 confirm 桩")
else:
    print("!! 没找到 inspect.js 的 script 标签, 桩未注入")

out = os.path.join(BASE, "_e2e_confirm_list.html")
with open(out, "w", encoding="utf-8") as f:
    f.write(html)
print("产物: %s (%d 字节)" % (out, os.path.getsize(out)))
print("含 confirm 桩:", "window.confirm" in html)
print("含重跑按钮:", "sqlinsRerun(" in html)
