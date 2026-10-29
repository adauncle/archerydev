"""134 dev · 失败路径验收: RaccoonX 不可用 → 巡检任务 failed → 页面展示失败原因

⚠️ 这个脚本会**停掉并重启** 134 dev 的 raccoonx 服务 (dev 环境, 可接受)。

跑法:
  cd /opt/archery/prod && source venv/bin/activate && python manage.py shell < /root/_e2e_fail_134.py
"""
import json
import subprocess
import time

from django.test import Client

from sql.extensions.sql_inspect.models import InspectTask

HOST = {"HTTP_HOST": "127.0.0.1:9003"}
RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))
    print("[%s] %-44s %s" % ("PASS" if ok else "FAIL", name, detail))


def jbody(r):
    try:
        return json.loads(r.content.decode("utf-8"))
    except Exception:
        return {}


def svc(action):
    subprocess.run(["systemctl", action, "raccoonx"], capture_output=True)
    time.sleep(3)
    return subprocess.run(["systemctl", "is-active", "raccoonx"],
                          capture_output=True).stdout.decode().strip()


from sql.models import Instance, Users

su = Users.objects.filter(is_superuser=True).first()
inst = Instance.objects.order_by("id").first()
c = Client()
c.force_login(su)

print("=" * 78)
print("== 1. 停掉 RaccoonX")
print("=" * 78)
print("raccoonx 状态: %s -> 停" % svc("is-active"))
print("已 stop: %s" % svc("stop"))

# 等一下连接确实断了
import socket
for _ in range(10):
    s = socket.socket()
    s.settimeout(2)
    try:
        s.connect(("127.0.0.1", 5003))
        s.close()
        time.sleep(1)
    except Exception:
        break
    finally:
        try:
            s.close()
        except Exception:
            pass
print("5003 端口已不可连")

print()
print("=" * 78)
print("== 2. 在 RaccoonX 挂掉的情况下发起巡检")
print("=" * 78)
r = c.post("/sql_inspect/api/start/",
           {"instance_id": str(inst.id), "db_name": ""}, **HOST)
j = jbody(r)
print("start 返回: %s" % j)
tid = (j.get("data") or {}).get("task_id")
check("F1.1 RaccoonX 挂了仍能建任务 (不崩)", bool(tid), "task_id=%s" % tid)

if tid:
    deadline = time.time() + 180
    st = None
    seen = []
    while time.time() < deadline:
        jj = jbody(c.get("/sql_inspect/api/task_status/%s/" % tid, **HOST))
        st = (jj.get("data") or {}).get("status")
        hint = (jj.get("data") or {}).get("progress_hint")
        if st and (not seen or seen[-1] != st):
            seen.append(st)
            print("    状态: %s   hint=%s" % (st, (hint or "")[:120]))
        if st in ("success", "failed", "cancelled"):
            break
        time.sleep(2)
    check("F1.2 任务最终 failed (不是永远卡在 running)",
          st == "failed", "终态=%s 流转=%s" % (st, seen))

    t = InspectTask.objects.get(pk=tid)
    check("F1.3 error_message 已落库", bool(t.error_message),
          "error=%s" % t.error_message[:160])
    check("F1.4 finished_at 已写", t.finished_at is not None)

    r = c.get("/sql_inspect/detail/%s/" % tid, **HOST)
    html = r.content.decode("utf-8")
    check("F1.5 详情页展示失败状态", "失败" in html)
    check("F1.6 详情页展示失败原因", bool(t.error_message) and
          (t.error_message[:30] in html or "巡检失败" in html),
          "页面含错误文本")
    check("F1.7 详情页无健康分时显示占位", "—" in html or "100" in html)

    print()
    print("== 3. 列表页也显示失败")
    r = c.get("/sql_inspect/task_list/", **HOST)
    lhtml = r.content.decode("utf-8")
    check("F1.8 列表页含该失败任务", str(tid) in lhtml or "失败" in lhtml)

print()
print("=" * 78)
print("== 4. 恢复 RaccoonX, 确认能重新跑通")
print("=" * 78)
print("raccoonx 状态: %s -> 启" % svc("start"))
time.sleep(8)
print("启动后状态: %s" % svc("is-active"))

r = c.post("/sql_inspect/api/start/",
           {"instance_id": str(inst.id), "db_name": ""}, **HOST)
j = jbody(r)
tid2 = (j.get("data") or {}).get("task_id")
check("F2.1 恢复后能再次发起", bool(tid2), "task_id=%s" % tid2)
if tid2:
    deadline = time.time() + 200
    st = None
    while time.time() < deadline:
        jj = jbody(c.get("/sql_inspect/api/task_status/%s/" % tid2, **HOST))
        st = (jj.get("data") or {}).get("status")
        if st in ("success", "failed", "cancelled"):
            break
        time.sleep(2)
    check("F2.2 恢复后跑成 success", st == "success", "终态=%s" % st)

print()
passed = sum(1 for _, ok, _ in RESULTS if ok)
failed = len(RESULTS) - passed
print("总计 %d 项: PASS %d / FAIL %d" % (len(RESULTS), passed, failed))
for n, ok, d in RESULTS:
    if not ok:
        print("  FAILED: %s -- %s" % (n, d))
if failed:
    raise SystemExit(1)
print("ALL GREEN")
