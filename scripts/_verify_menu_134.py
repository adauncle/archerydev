"""补测: 跟随重定向后确认侧边栏「数据库巡检」菜单存在 + 菜单链接可达。"""
import os

from django.test import Client

PW = os.environ["NEWPW"]
USER = os.environ.get("PWUSER", "archery")

c = Client(HTTP_HOST="172.20.2.134")
r = c.post("/authenticate/", {"username": USER, "password": PW})
assert r.status_code == 200, r.status_code

r2 = c.get("/", follow=True)
h = r2.content.decode("utf-8", "replace")
chain = [(x[0], x[1]) for x in r2.redirect_chain]
print("GET / (follow) → status=%s  最终路径=%s" % (r2.status_code, r2.request["PATH_INFO"]))
print("重定向链: %s" % chain)
print("长度 = %d" % len(h))
print()
print("含「数据库巡检」  : %s" % ("数据库巡检" in h))
print("含「巡检任务」    : %s" % ("巡检任务" in h))
print("含 sql_inspect 链接: %s" % ("/sql_inspect/task_list/" in h))
print("含「heartbeat」图标: %s" % ("fa-heartbeat" in h))

# 直接访问菜单链接, 看是不是 200 且渲染出真实任务行
r3 = c.get("/sql_inspect/task_list/", follow=True)
h3 = r3.content.decode("utf-8", "replace")
import re

rows = re.findall(r'data-task-status="(\d+)"', h3)
print()
print("GET /sql_inspect/task_list/ → status=%s  任务行数=%d" % (r3.status_code, len(rows)))
print("任务ID: %s" % rows[:10])
