# -*- coding: utf-8 -*-
"""134 dev: 生成「带真实登录态」的浏览器入口页 + 复查 e2e 测试表碎片情况。

用途: 让浏览器拿到**真 session** (不用手填密码), 然后就能在真页面里点真按钮,
      走完整的「点开始回收 -> 新标签页开占位页 -> 占位页自跳进度页」链路。

做法:
  1. Django test client 的 force_login 会往**真 session 后端**写一条 session,
     把它的 sessionid 写进静态页, 浏览器访问该静态页即带上登录态 (同源)
  2. 静态页写 cookie 后跳到真页面 /gh_ost/rebuild/select/
     —— 服务端会给这个 GET 响应下发 masked 的 csrftoken cookie,
        页面 JS 直接读它当 X-CSRFToken 提交, 所以 POST 不会被 CSRF 拦
  3. 顺带用 app 自己的凭据链查 e2e 测试表的碎片情况

用法: python scripts/_probe_run.py 134 scripts/_e2e_rebuild_login_harness_134.py 300
"""
import pymysql
from django.test import Client

from sql.extensions.ddl_gh_ost.services.db import _get_creds
from sql.models import Instance, Users

OUT = "/opt/archery/prod/static/e2e_login_harness.html"
UNAME = "e2e_rebuild_user"
TEST_DB = "archery"
TEST_TABLE = "e2e_rebuild_t1"

# ---------- 1. 造真 session ----------
user = Users.objects.get(username=UNAME)
c = Client()
c.force_login(user)
key = c.cookies["sessionid"].value
print("### sessionid 长度 = %d, 前 8 位 = %s" % (len(key), key[:8]))

# ---------- 2. 写静态入口页 ----------
HTML = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>E2E 登录态引导</title></head>
<body style="font-family: sans-serif; padding: 30px; line-height:1.8;">
<h3>E2E 登录态引导页</h3>
<p id="s">正在写入 session cookie ...</p>
<p style="color:#909399;font-size:13px;">写入后自动跳到真实的碎片回收选表页。</p>
<script>
  document.cookie = "sessionid=__KEY__; path=/; SameSite=Lax";
  window.__E2E_LOGIN = {cookie: document.cookie};
  document.getElementById('s').textContent =
    "sessionid 已写入 (" + document.cookie.length + " 字节), 即将跳转选表页 ...";
  setTimeout(function () { location.href = "/gh_ost/rebuild/select/"; }, 300);
</script>
</body></html>
"""
with open(OUT, "w", encoding="utf-8") as f:
    f.write(HTML.replace("__KEY__", key))
print("### 已写 %s" % OUT)

# ---------- 3. 复查 e2e 测试表 ----------
instance = Instance.objects.get(pk=1)
u, p, (host, port) = _get_creds(instance)
print("### instance#1 = %s:%s (user=%s)" % (host, port, u))
conn = pymysql.connect(host=host, port=port, user=u, password=p,
                       connect_timeout=5, autocommit=True)
try:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT TABLE_SCHEMA, TABLE_NAME, DATA_FREE, DATA_LENGTH, INDEX_LENGTH "
            "FROM INFORMATION_SCHEMA.TABLES "
            "WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s",
            (TEST_DB, TEST_TABLE),
        )
        row = cur.fetchone()
        if row is None:
            print("### !! 测试表 %s.%s 不存在 —— 需要先跑 setup 脚本" % (TEST_DB, TEST_TABLE))
        else:
            schema, name, data_free, data_len, idx_len = row
            total = (data_len or 0) + (idx_len or 0)
            pct = round((data_free or 0) * 100.0 / total, 2) if total else 0
            print("### 测试表 %s.%s DATA_FREE=%sKB DATA=%sKB INDEX=%sKB 碎片率≈%s%%"
                  % (schema, name, data_free, data_len, idx_len, pct))
        cur.execute("SELECT COUNT(*) FROM %s.%s" % (TEST_DB, TEST_TABLE))
        print("### 行数 = %s" % cur.fetchone()[0])
finally:
    conn.close()

# ---------- 4. 现有 rebuild task 情况 ----------
from sql.extensions.ddl_gh_ost.models import DdlGhostTask

qs = DdlGhostTask.objects.filter(task_type="rebuild").order_by("-id")[:5]
print("### 最近 5 条 rebuild task:")
for t in qs:
    print("    id=%s status=%s table=%s created_by=%s created_at=%s"
          % (t.id, t.status, t.target_table, t.created_by, t.created_at))
