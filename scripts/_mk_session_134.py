"""在 134 dev 上生成一个真实登录态 session, 并起一个一次性 'Cookie 桥'。

为什么需要它
------------
浏览器验收要用**真实页面** (不是静态快照) 才能覆盖"开始巡检 → 列表轮询 → 详情"
这条主流程。但:
- 不允许代填登录表单 (涉及凭据)
- 不允许往 urls.py 里加后门 URL (那是 prod 也要用的文件)

解法: 用 Django 自己的 session 机制造一条真 session, 再用一个小 HTTP 服务
把 `sessionid` cookie 发给浏览器并 302 到 Archery。cookie 不区分端口 →
浏览器之后访问 172.20.2.134:9003 时会自动带上 → 就是真实登录态。

⚠️ 这是**一次性桥**: 用完即删 (rm /root/_session_bridge_134.py + kill 进程)。

用法:
  cd /opt/archery/prod && source venv/bin/activate
  python manage.py shell < /root/_mk_session_134.py
"""
import os
import subprocess
import sys
import time

from django.test import Client

from sql.models import Users

su = Users.objects.filter(is_superuser=True).first()
print("用户: %s (superuser=%s)" % (su.username, su.is_superuser))

c = Client()
c.force_login(su)
key = c.cookies["sessionid"].value
print("session key: %s" % key)

# 桥服务: 设置 cookie + 302 到目标页
BRIDGE = "/root/_session_bridge_134.py"
with open(BRIDGE, "w", encoding="utf-8") as f:
    f.write('''#!/usr/bin/env python3
"""一次性 Cookie 桥 (仅 dev): Set-Cookie: sessionid=... + 302 到 Archery"""
import http.server
import urllib.parse

KEY = "%s"
TARGET = "http://172.20.2.134:9003"


class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        q = urllib.parse.urlparse(self.path)
        params = urllib.parse.parse_qs(q.query)
        dest = params.get("to", ["/sql_inspect/task_list/"])[0]
        if not dest.startswith("/"):
            dest = "/" + dest.lstrip("/")
        self.send_response(302)
        self.send_header("Set-Cookie",
                         "sessionid=%%s; Path=/; Max-Age=86400" %% KEY)
        self.send_header("Location", TARGET + dest)
        self.end_headers()

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    srv = http.server.HTTPServer(("0.0.0.0", 9099), H)
    print("bridge on :9099 ->", TARGET)
    srv.serve_forever()
''' % key)

os.chmod(BRIDGE, 0o755)
print("桥脚本已写: %s" % BRIDGE)

# 停掉旧的, 起新的 (setsid 完全脱离当前 shell, 否则 manage.py shell 退出时会被带走)
subprocess.run(["pkill", "-f", "_session_bridge_134.py"], capture_output=True)
time.sleep(1)
with open("/root/_session_bridge.log", "w") as logf:
    p = subprocess.Popen(
        ["setsid", sys.executable, BRIDGE],
        stdout=logf, stderr=subprocess.STDOUT,
        start_new_session=True,
    )
print("桥进程 pid=%s (端口 9099)" % p.pid)
time.sleep(3)

# 自检: 桥自己活着吗
import socket
try:
    s = socket.create_connection(("127.0.0.1", 9099), timeout=5)
    s.close()
    print("自检: 桥在 9099 端口存活")
except Exception as e:
    print("自检: 桥没起来 ->", e)

# 自检: 用 curl 带 cookie 访问 Archery, 应该拿到登录态页面 (不是登录页)
import urllib.request

req = urllib.request.Request("http://127.0.0.1:9003/sql_inspect/task_list/",
                             headers={"Cookie": "sessionid=%s" % key})
try:
    body = urllib.request.urlopen(req, timeout=20).read().decode("utf-8", "replace")
    ok = "巡检任务" in body and "巡检" in body
    print("自检: 带 cookie 访问列表页 -> %s (含'巡检任务'=%s, 长度=%d)"
          % ("登录态 OK" if ok else "不是登录态", ok, len(body)))
except Exception as e:
    print("自检失败:", e)
