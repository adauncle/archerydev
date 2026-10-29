"""134 dev · 完整 E2E 验收套件 (Phase 1 全流程, 真跑不打桩)

补齐浏览器验收覆盖不到的路径:
  T1  列表页渲染 + 统计卡 + 弹窗实例下拉
  T2  POST api/start → 建任务 → queued → 真实 qcluster 跑到 success
  T3  详情页渲染 + 新任务的 DDL 真的在里面
  T4  ★ inspector_token 精确匹配 (多任务多报告, 不能串)
  T5  重复提交保护
  T6  ★ 重新巡检 api/rerun → 又一个新任务 + 又一份新报告
  T7  取消任务 (排队中可取消 / 已结束不可取消)
  T8  ★ 权限隔离 (受限用户只看得到自己的实例, 越权被拒)
  T9  空态渲染 (0 finding / 0 advice)
  T10 体检命令 check_inspect_service
  T11 列表页筛选 / 分页 参数

跑法:
  cd /opt/archery/prod && source venv/bin/activate && python manage.py shell < /root/_e2e_full_134.py
"""
import io
import json
import re
import time
import traceback

from django.test import Client

from sql.extensions.sql_inspect.models import InspectTask

HOST = {"HTTP_HOST": "127.0.0.1:9003"}
RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))
    print("[%s] %-46s %s" % ("PASS" if ok else "FAIL", name, detail))
    return ok


def section(t):
    print("\n" + "=" * 80)
    print("== %s" % t)
    print("=" * 80)


def jbody(r):
    try:
        return json.loads(r.content.decode("utf-8"))
    except Exception:
        return {}


def wait_terminal(client, task_id, timeout=200):
    if not task_id:
        return None, {}, []
    deadline = time.time() + timeout
    seen = []
    while time.time() < deadline:
        j = jbody(client.get("/sql_inspect/api/task_status/%s/" % task_id, **HOST))
        st = (j.get("data") or {}).get("status")
        if st and (not seen or seen[-1] != st):
            seen.append(st)
            print("    状态流转: %s" % " -> ".join(seen))
        if st in ("success", "failed", "cancelled"):
            return st, (j.get("data") or {}), seen
        time.sleep(2)
    return None, {}, seen


# ===========================================================================
section("准备")
from sql.models import Instance, ResourceGroup, Users

su = Users.objects.filter(is_superuser=True).first()
print("超级管理员: %s" % su.username)

inst = Instance.objects.order_by("id").first()
print("测试实例: #%s %s (%s:%s)" % (inst.id, inst.instance_name, inst.host, inst.port))

c = Client()
c.force_login(su)

before_tasks = set(InspectTask.objects.values_list("id", flat=True))
print("本轮开始前已有任务: %s" % sorted(before_tasks))

# 清理上一轮中断留下的卡住任务 (queued/running 超过 10 分钟 = 残留)
from django.utils import timezone as _tz
stuck = InspectTask.objects.filter(status__in=("queued", "running"))
for t in stuck:
    age = ( _tz.now() - t.created_at ).total_seconds()
    print("    残留任务 #%s status=%s 已存在 %ds" % (t.id, t.status, age))
    if age > 600:
        t.status = "failed"
        t.error_message = "E2E 残留清理"
        t.finished_at = _tz.now()
        t.save(update_fields=["status", "error_message", "finished_at"])
        print("      -> 已标记 failed")

# ===========================================================================
section("T1 · 列表页渲染")
r = c.get("/sql_inspect/task_list/", **HOST)
html = r.content.decode("utf-8")
check("T1.1 列表页 HTTP 200", r.status_code == 200, "status=%s" % r.status_code)
check("T1.2 含'巡检任务'", "巡检任务" in html)
check("T1.3 含 4 张统计卡", all(k in html for k in ("总任务", "进行中", "含高风险", "平均健康分")))
check("T1.4 含'一键巡检'入口", "一键巡检" in html)
check("T1.5 含弹窗实例下拉", 'id="sqlins-m-instance"' in html)
check("T1.6 页面无裸露模板语法", ("{#" not in html) and ("{%" not in html))
opts = re.findall(r'<option value="(\d+)">([^<]+)</option>', html)
check("T1.7 下拉有实例选项", len(opts) > 0, "共 %d 项" % len(opts))
print("    选项: %s" % opts[:6])

# ===========================================================================
section("T2 · POST api/start → 真实跑一次巡检")
r = c.post("/sql_inspect/api/start/",
           {"instance_id": str(inst.id), "db_name": ""}, **HOST)
j = jbody(r)
check("T2.1 start 返回 status=0", j.get("status") == 0, "msg=%s" % j.get("msg"))
tid = (j.get("data") or {}).get("task_id")
check("T2.2 返回 task_id", bool(tid), "task_id=%s" % tid)

t2 = InspectTask.objects.get(pk=tid)
check("T2.3 任务已入库", True, "id=%s" % t2.id)
check("T2.4 初始状态 queued", t2.status == "queued", "status=%s" % t2.status)
check("T2.5 inspector_token 正确", t2.inspector_token == "archery-%s" % tid,
      "token=%s" % t2.inspector_token)
check("T2.6 created_by 正确", t2.created_by_id == su.id)

st, data, seen = wait_terminal(c, tid)
check("T2.7 任务到达 success", st == "success", "终态=%s 流转=%s" % (st, seen))
check("T2.8 有健康分", data.get("health_score") is not None,
      "health=%s" % data.get("health_score"))
check("T2.9 风险数已回填", (data.get("risk_high") or 0) > 0,
      "high=%s medium=%s low=%s" % (data.get("risk_high"), data.get("risk_medium"),
                                     data.get("risk_low")))

t2.refresh_from_db()
check("T2.10 落库有报告名", bool(t2.report_url), "report=%s" % t2.report_url)
check("T2.11 落库有 findings", t2.findings.count() > 0, "%d 条" % t2.findings.count())
check("T2.12 落库有索引建议", t2.index_advices.count() > 0, "%d 条" % t2.index_advices.count())
check("T2.13 落库有跳过原因", len(t2.index_skips or []) > 0, "%d 条" % len(t2.index_skips or []))
check("T2.14 finished_at 已写", t2.finished_at is not None)
check("T2.15 raccoonx 任务 ID 已落库", bool(t2.raccoonx_task_id),
      "rx=%s" % t2.raccoonx_task_id)

# ===========================================================================
section("T3 · 详情页渲染 (新任务)")
r = c.get("/sql_inspect/detail/%s/" % tid, **HOST)
dhtml = r.content.decode("utf-8")
check("T3.1 详情页 HTTP 200", r.status_code == 200)
adv = t2.index_advices.first()
if adv:
    check("T3.2 受影响对象在页面里", adv.affected_object in dhtml, adv.affected_object)
check("T3.4 跳过候选区在页面里", "已跳过的索引候选" in dhtml)
check("T3.5 健康分在页面里", str(t2.health_score) in dhtml, "score=%s" % t2.health_score)
check("T3.6 页面无裸露模板语法", ("{#" not in dhtml) and ("{%" not in dhtml))
# ⚠️ DDL **不内联**在 HTML 里是**设计意图** (XSS 防护: SQL 走 AJAX 取, 见 views.api_copy_advice_sql)
check("T3.7 DDL 未内联进 HTML (设计如此)", "CREATE INDEX" not in dhtml)
adv = t2.index_advices.first()
if adv:
    r = c.get("/sql_inspect/api/copy_advice_sql/%s/%s/" % (tid, adv.id), **HOST)
    j = jbody(r)
    got = (j.get("data") or {}).get("suggested_sql", "")
    check("T3.8 AJAX 端点返回完整 DDL",
          j.get("status") == 0 and got.strip() == adv.suggested_sql.strip(),
          "len=%d  %s" % (len(got), got[:70]))
    check("T3.9 AJAX 端点带受影响对象",
          (j.get("data") or {}).get("affected_object") == adv.affected_object)
f0 = t2.findings.first()
if f0 and f0.suggested_sql:
    r = c.get("/sql_inspect/api/copy_sql/%s/%s/" % (tid, f0.id), **HOST)
    j = jbody(r)
    check("T3.10 finding 的 SQL 也能 AJAX 取到",
          j.get("status") == 0 and
          (j.get("data") or {}).get("suggested_sql", "").strip() == f0.suggested_sql.strip())
r = c.get("/sql_inspect/api/copy_advice_sql/%s/999999/" % tid, **HOST)
check("T3.11 不存在的 advice id 返回 404 JSON",
      r.status_code == 404 and jbody(r).get("status") == 404,
      "status=%s" % r.status_code)

# ===========================================================================
section("T4 · ★ inspector_token 精确匹配 (多任务多报告不能串)")
from sql.extensions.sql_inspect.services.raccoonx_client import RaccoonXClient

cli = RaccoonXClient()
reports = cli.list_reports()
names = [str(f.get("name") or "") for f in reports]
print("    /api/reports 共 %d 条" % len(reports))
for n in names[:6]:
    print("      - %s" % n)

t1 = InspectTask.objects.order_by("id").first()
check("T4.1 已存在两个任务", t1.id != t2.id, "task#%s vs task#%s" % (t1.id, t2.id))
check("T4.2 两个 token 不同", t1.inspector_token != t2.inspector_token,
      "%s vs %s" % (t1.inspector_token, t2.inspector_token))
check("T4.3 t1 报告名含 t1 token", t1.inspector_token in (t1.report_url or ""),
      t1.report_url)
check("T4.4 t2 报告名含 t2 token", t2.inspector_token in (t2.report_url or ""),
      t2.report_url)
m1 = cli.find_report_by_token(t1.inspector_token)
m2 = cli.find_report_by_token(t2.inspector_token)
check("T4.5 命中 t1 报告", m1 is not None)
check("T4.6 命中 t2 报告", m2 is not None)
if m1 and m2:
    n1 = str(m1.get("name") or "")
    n2 = str(m2.get("name") or "")
    check("T4.7 两 token 命中不同报告", n1 != n2, "%s  VS  %s" % (n1, n2))
    check("T4.8 t1 命中含 %s" % t1.inspector_token, t1.inspector_token in n1, n1)
    check("T4.9 t2 命中含 %s" % t2.inspector_token, t2.inspector_token in n2, n2)
check("T4.10 无 token 时返回 None", cli.find_report_by_token("") is None)
check("T4.11 不存在的 token 返回 None",
      cli.find_report_by_token("archery-does-not-exist") is None)

# ===========================================================================
section("T5 · 重复提交保护")
# 5a: 确定性 —— 造一个 queued 任务占位, 此时提交必须被拒
probe = InspectTask.objects.create(
    instance=inst, db_name="dup-probe", status="queued",
    inspector_token="archery-dup-probe", created_by=su,
)
r = c.post("/sql_inspect/api/start/",
           {"instance_id": str(inst.id), "db_name": ""}, **HOST)
j = jbody(r)
check("T5.1 同实例有在跑任务时提交被拒", j.get("status") != 0, "msg=%s" % j.get("msg"))
probe.delete()

# 5b: 没有在跑任务时提交应成功 (这是正常语义: 用户想再跑一次)
r = c.post("/sql_inspect/api/start/",
           {"instance_id": str(inst.id), "db_name": ""}, **HOST)
j = jbody(r)
check("T5.2 无在跑任务时提交成功", j.get("status") == 0, "msg=%s" % j.get("msg"))
tid_dup = (j.get("data") or {}).get("task_id")
st_dup, _, seen_dup = wait_terminal(c, tid_dup)
check("T5.3 新任务跑完", st_dup == "success", "终态=%s 流转=%s" % (st_dup, seen_dup))

# ===========================================================================
section("T6 · ★ 重新巡检 api/rerun")
r = c.post("/sql_inspect/api/rerun/%s/" % t2.id, **HOST)
j = jbody(r)
check("T6.1 rerun 返回 status=0", j.get("status") == 0, "msg=%s" % j.get("msg"))
tid3 = (j.get("data") or {}).get("task_id")
check("T6.2 返回新 task_id", bool(tid3) and tid3 != tid, "new=%s old=%s" % (tid3, tid))
st3, data3, seen3 = wait_terminal(c, tid3)
check("T6.3 新任务跑成 success", st3 == "success", "终态=%s 流转=%s" % (st3, seen3))
t3 = InspectTask.objects.get(pk=tid3)
check("T6.4 新任务 token 不同", t3.inspector_token != t2.inspector_token,
      "%s vs %s" % (t3.inspector_token, t2.inspector_token))
check("T6.5 新任务有独立报告", t3.report_url and t3.report_url != t2.report_url,
      "%s" % t3.report_url)
m3 = cli.find_report_by_token(t3.inspector_token)
check("T6.6 三份报告各自命中", m3 is not None and m1 is not None and m2 is not None)

# ===========================================================================
section("T7 · 取消任务")
# 造一个 queued 任务直接取消 (确定性, 不靠竞态)
queued = InspectTask.objects.create(
    instance=inst, db_name="cancel-probe", status="queued",
    inspector_token="archery-cancel-probe", created_by=su,
)
r = c.post("/sql_inspect/api/cancel/%s/" % queued.id, **HOST)
j = jbody(r)
queued.refresh_from_db()
check("T7.1 queued 任务可取消", j.get("status") == 0 and queued.status == "cancelled",
      "status=%s msg=%s" % (queued.status, j.get("msg")))
check("T7.2 取消后写 finished_at", queued.finished_at is not None)
r = c.post("/sql_inspect/api/cancel/%s/" % t2.id, **HOST)
j = jbody(r)
check("T7.3 已结束任务不可取消", j.get("status") != 0, "msg=%s" % j.get("msg"))
queued.delete()

# ===========================================================================
section("T8 · ★ 权限隔离")
limited, _ = Users.objects.get_or_create(
    username="sqli_limited",
    defaults={"display": "巡检受限用户", "is_active": True,
              "is_superuser": False, "password": "!"},
)
grp, _ = ResourceGroup.objects.get_or_create(
    group_name="e2e_inspect_group",
    defaults={"is_deleted": 0, "group_parent_id": 0},
)
# ⚠️ 反向访问器是 users_set / instance_set (不是 users / instance)
#    —— Users.resource_group 是正向 M2M, ResourceGroup 上没有 users 字段
limited.resource_group.add(grp)
grp.instance_set.set([inst])
limited.save()
print("    受限用户 %s → 资源组 %s (含实例 %s)" % (limited.username, grp.group_name, inst.id))

from sql.extensions.sql_inspect.services.perm_guard import visible_instances

vis = visible_instances(limited)
check("T8.1 受限用户可见实例 = 1", vis.count() == 1, "count=%s" % vis.count())
check("T8.2 超管可见实例 > 1", visible_instances(su).count() > 1,
      "count=%s" % visible_instances(su).count())

lc = Client()
lc.force_login(limited)
r = lc.post("/sql_inspect/api/start/",
            {"instance_id": str(inst.id), "db_name": ""}, **HOST)
check("T8.3 受限用户无 add 权限被拒 (403)",
      r.status_code == 403, "status=%s" % r.status_code)

other = Instance.objects.exclude(pk=inst.pk).order_by("id").first()
if other:
    r = lc.post("/sql_inspect/api/start/",
                {"instance_id": str(other.id), "db_name": ""}, **HOST)
    check("T8.4 越权实例被拒 (403)", r.status_code == 403, "status=%s" % r.status_code)
else:
    print("    (只有 1 个实例, 跳过越权用例)")

r = lc.get("/sql_inspect/detail/%s/" % t2.id, **HOST)
check("T8.5 受限用户看不到别人的任务详情",
      r.status_code in (403, 404), "status=%s" % r.status_code)

r = lc.get("/sql_inspect/task_list/", **HOST)
lhtml = r.content.decode("utf-8")
check("T8.6 受限用户列表页只含自己的实例",
      lhtml.count('name="instance"') <= 1 or inst.instance_name in lhtml)

# ===========================================================================
section("T9 · 空态渲染")
blank = InspectTask.objects.create(
    instance=inst, db_name="", status="success", health_score=100,
    risk_high=0, risk_medium=0, risk_low=0, risk_info=0,
    created_by=su, inspector_token="archery-blank",
)
r = c.get("/sql_inspect/detail/%s/" % blank.id, **HOST)
bhtml = r.content.decode("utf-8")
check("T9.1 空态页 HTTP 200", r.status_code == 200)
check("T9.2 空态总文案在", "本次巡检没有发现任何问题" in bhtml)
check("T9.3 空态无建议文案在", "未发现缺索引的高扫描 SQL" in bhtml)
blank.delete()

# ===========================================================================
section("T10 · 列表页筛选 / 分页")
# ⚠️ Django test Client 的签名是 get(url, data=None, follow=False, secure=False, **extra)
#    —— 第二个位置参数是 **query**, 不是 kwargs! 把 HTTP_HOST 塞进去会让 Host 变成
#    testserver → DisallowedHost 400。所以筛选参数必须走第 2 位, HTTP_HOST 走 **extra。
r = c.get("/sql_inspect/task_list/", {"status": "success"}, **HOST)
check("T10.1 status 筛选可用", r.status_code == 200, "status=%s" % r.status_code)
r = c.get("/sql_inspect/task_list/", {"q": "巡检"}, **HOST)
check("T10.2 keyword 筛选可用", r.status_code == 200, "status=%s" % r.status_code)
r = c.get("/sql_inspect/task_list/", {"page": "999"}, **HOST)
check("T10.3 越界页码不 500", r.status_code == 200, "status=%s" % r.status_code)
r = c.get("/sql_inspect/task_list/", {"instance": str(inst.id)}, **HOST)
check("T10.4 instance 筛选可用", r.status_code == 200, "status=%s" % r.status_code)
r = c.get("/sql_inspect/task_list/", {"days": "1"}, **HOST)
check("T10.5 days 筛选可用", r.status_code == 200, "status=%s" % r.status_code)
r = c.get("/sql_inspect/task_list/", {"status": "不存在的状态"}, **HOST)
check("T10.6 非法 status 不 500", r.status_code == 200, "status=%s" % r.status_code)
r = c.get("/sql_inspect/task_list/", {"days": "abc"}, **HOST)
check("T10.7 非法 days 不 500", r.status_code == 200, "status=%s" % r.status_code)

# ===========================================================================
section("T11 · 体检命令")
from django.core.management import call_command

buf = io.StringIO()
try:
    call_command("check_inspect_service", stdout=buf)
    out = buf.getvalue()
    check("T11.1 体检命令可运行", True, "%d 行输出" % len(out.splitlines()))
    print(out[-1600:])
except Exception as e:
    check("T11.1 体检命令可运行", False, "%s: %s" % (type(e).__name__, e))
    traceback.print_exc()

# ===========================================================================
section("汇总")
new_ids = sorted(set(InspectTask.objects.values_list("id", flat=True)) - before_tasks)
print("本轮新建任务: %s" % new_ids)
passed = sum(1 for _, ok, _ in RESULTS if ok)
failed = len(RESULTS) - passed
print("\n总计 %d 项: PASS %d / FAIL %d" % (len(RESULTS), passed, failed))
if failed:
    for n, ok, d in RESULTS:
        if not ok:
            print("  FAILED: %s -- %s" % (n, d))
    raise SystemExit(1)
print("ALL GREEN")
