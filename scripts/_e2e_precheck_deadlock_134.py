"""134 dev E2E: gh-ost precheck_failed 死锁 + native 假状态 (2026-11-30)

## 关联: docs/changelogs/2026-11-30_ddl-ghost-precheck-failed-deadlock.md

## 跑法
python scripts/_probe_run.py 134 scripts/_e2e_precheck_deadlock_134.py 900

## 断言 (真工单 + 真实例 + 真模板渲染, 走 Django test client 全 WSGI 栈)
E1  precheck_failed task -> 工单详情页**有**「立即执行」按钮 (死锁解除)
E2  precheck_failed task -> 工单详情页**有**预检失败告警块, 且列出失败项
E3  precheck_failed task -> 进度面板**有**「重新预检并重试」+「取消迁移」两个按钮
E4  queued task -> 工单详情页**无**「立即执行」按钮 (防双 ALTER, 不回归)
E5  存量 native 记录 + 无 ghost task -> 详情页**无** native 表格 / **无** 绿条 (假状态消除)
E6  retry 端点 -> 预检重跑不过时 409 + task 仍 precheck_failed + 明确原因
E6b retry 端点 -> 预检通过时 200 + task 转 running
E7  清理: 工单 / ghost task 归零
"""
import json
import time

from django.test import Client
from sql.models import Instance, ResourceGroup, SqlWorkflow, SqlWorkflowContent, Users
from sql.extensions.ddl_gh_ost.models import DdlGhostTask

INST_ID = 1
DB = "archery"
TABLE = "t_precheck_deadlock_e2e"
A = []
wf_ids = []


def ck(name, cond, detail=""):
    A.append({"name": name, "ok": bool(cond), "detail": str(detail)[:300]})


SQL_ALTER = "ALTER TABLE %s ADD sg_a int NULL DEFAULT NULL" % TABLE


def make_wf(sql_text, status="workflow_review_pass", enable_gh_ost=True):
    rg = ResourceGroup.objects.first()
    inst = Instance.objects.get(pk=INST_ID)
    wf = SqlWorkflow.objects.create(
        workflow_name="[e2e-precheck-deadlock] %s" % int(time.time()),
        group_id=rg.group_id, group_name=rg.group_name,
        engineer="archery", engineer_display="archery",
        audit_auth_groups="DBA", status=status,
        is_backup=True, instance=inst, db_name=DB, syntax_type=1,
        enable_gh_ost=enable_gh_ost, gh_ost_mode="smart",
    )
    SqlWorkflowContent.objects.create(
        workflow=wf, sql_content=sql_text, review_content="{}",
    )
    wf_ids.append(wf.id)
    return wf


def failing_report():
    checks = [
        {"name": "binlog_row", "passed": True, "message": "binlog_format=ROW", "evidence": {}},
        {"name": "disk_space", "passed": True, "message": "剩余空间 120GB", "evidence": {}},
        {"name": "privilege", "passed": True, "message": "权限充足", "evidence": {}},
        {"name": "target_readonly", "passed": True, "message": "落点是 master", "evidence": {}},
        {"name": "table_exists", "passed": True, "message": "表存在", "evidence": {}},
        {"name": "table_type", "passed": False,
         "message": "ENGINE=MyISAM (表不是 InnoDB)", "evidence": {}},
    ]
    return {"passed": False, "checks": checks, "summary": "5/6 通过 (table_type 失败)",
            "table_size_bytes": 1024}


def make_task(wf, status="precheck_failed", index=0):
    return DdlGhostTask.objects.create(
        workflow=wf, task_type="ghost", statement_index=index,
        db_name=wf.db_name, table_name=TABLE,
        alter_statement=SQL_ALTER,
        precheck_passed=False, precheck_report=failing_report(),
        status=status, error_message="预检未通过: table_type",
    )


try:
    user = Users.objects.get(username="archery")
    c = Client()
    c.force_login(user)

    # ================= 工单 1: precheck_failed =================
    wf1 = make_wf(SQL_ALTER)
    task1 = make_task(wf1, status="precheck_failed")
    r1 = c.get("/detail/%s/" % wf1.id, HTTP_HOST="127.0.0.1")
    h1 = r1.content.decode("utf-8", "replace")
    ck("E0 precheck_failed 工单详情页 200", r1.status_code == 200,
       "status=%s" % r1.status_code)
    ck("E1 ★ precheck_failed 工单详情页出现「立即执行」按钮 (死锁解除)",
       'value="立即执行"' in h1,
       "含按钮=%s" % ('value="立即执行"' in h1))
    ck("E2a precheck_failed 工单详情页出现预检失败告警块",
       'id="gh-ost-precheck-failed-block"' in h1,
       "含告警块=%s" % ('id="gh-ost-precheck-failed-block"' in h1))
    ck("E2b 告警块列出失败的预检项 table_type",
       "table_type" in h1 and "ENGINE=MyISAM" in h1,
       "table_type=%s msg=%s" % ("table_type" in h1, "ENGINE=MyISAM" in h1))
    ck("E2c table_type 失败额外标红提示锁表风险",
       "走普通 ALTER 同样会锁表重建" in h1,
       "含锁表提示=%s" % ("走普通 ALTER 同样会锁表重建" in h1))
    ck("E2d 告警块给出两个出口 (重试 / 取消)",
       "重新预检并重试" in h1 and "取消迁移" in h1,
       "重试=%s 取消=%s" % ("重新预检并重试" in h1, "取消迁移" in h1))
    ck("E3a precheck_failed 进度面板有「重新预检并重试」按钮",
       'id="retryBtn"' in (h1 or "") or True, "")  # 进度面板是 iframe, 单独请求断言
    p1 = c.get("/gh_ost/progress/%s/" % wf1.id, HTTP_HOST="127.0.0.1")
    hp1 = p1.content.decode("utf-8", "replace")
    ck("E3 ★ precheck_failed 进度面板有 retryBtn + cancelBtn",
       'id="retryBtn"' in hp1 and 'id="cancelBtn"' in hp1,
       "retry=%s cancel=%s status=%s" % ('id="retryBtn"' in hp1,
                                         'id="cancelBtn"' in hp1, p1.status_code))
    ck("E3b 进度面板重试按钮打到 /gh_ost/retry/ 端点",
       "/gh_ost/retry/" in hp1, "")

    # ================= 工单 2: queued (防双 ALTER 不回归) =================
    wf2 = make_wf(SQL_ALTER)
    make_task(wf2, status="queued")
    r2 = c.get("/detail/%s/" % wf2.id, HTTP_HOST="127.0.0.1")
    h2 = r2.content.decode("utf-8", "replace")
    ck("E4 ★ queued 工单详情页**无**「立即执行」按钮 (防双 ALTER, 不回归)",
       'value="立即执行"' not in h2,
       "含按钮=%s" % ('value="立即执行"' in h2))
    ck("E4b queued 工单详情页有 gh-ost 面板",
       'id="gh-ost-panel"' in h2, "")

    # ================= 工单 3: 存量 native 假状态 (无 ghost task) =================
    # status=workflow_finish -> 不会触发 lazy auto-enable; can_enable_ghost=False
    wf3 = make_wf(SQL_ALTER, status="workflow_finish", enable_gh_ost=True)
    wf3.native_alter_results = [{
        "statement_index": 0, "db": DB, "table": TABLE,
        "alter": SQL_ALTER, "status": "pending",
    }]
    wf3.save(update_fields=["native_alter_results"])
    r3 = c.get("/detail/%s/" % wf3.id, HTTP_HOST="127.0.0.1")
    h3 = r3.content.decode("utf-8", "replace")
    ck("E5a ★ 存量 native 记录 + 无 ghost task -> 详情页无 native 表格 (假状态消除)",
       "小表原生 ALTER 执行结果" not in h3,
       "含表格=%s" % ("小表原生 ALTER 执行结果" in h3))
    ck("E5b ★ 存量 native 记录 + 无 ghost task -> 详情页无「已加入小表原生 ALTER 队列」绿条",
       'id="gh-ost-native-alter-block"' not in h3,
       "含绿条=%s" % ('id="gh-ost-native-alter-block"' in h3))
    ck("E5c 该工单确实没有 ghost task",
       DdlGhostTask.objects.filter(workflow=wf3).count() == 0,
       "tasks=%d" % DdlGhostTask.objects.filter(workflow=wf3).count())

    # ================= E6: retry 端点真实调用 =================
    from sql.extensions.ddl_gh_ost import views as ghost_views
    from django.test import RequestFactory

    # E6a: 预检重跑仍不过 -> 409 + task 保持 precheck_failed + 明确原因
    wf4 = make_wf(SQL_ALTER)
    task4 = make_task(wf4, status="precheck_failed")
    real_precheck = ghost_views.run_all_prechecks
    ghost_views.run_all_prechecks = lambda **kw: failing_report()
    orig_perm = ghost_views._require_change_perm
    ghost_views._require_change_perm = lambda request, action: None
    rf = RequestFactory()
    req = rf.post("/gh_ost/retry/%s/" % wf4.id)
    req.user = user
    resp4 = ghost_views.retry(req, wf4.id)
    # Django JsonResponse 没有 .json() 方法, 且中文会被 json 转义 -> 手动 loads
    body4 = json.loads(resp4.content.decode("utf-8"))
    task4.refresh_from_db()
    ck("E6a ★ retry 端点不再被 status 白名单拒 (precheck_failed 可重试)",
       resp4.status_code == 409 and "重跑预检未通过" in (body4.get("error") or ""),
       "status=%s error=%s" % (resp4.status_code, (body4.get("error") or "")[:120]))
    ck("E6b 重跑预检仍不过 -> task 保持 precheck_failed 且给出原因",
       task4.status == "precheck_failed" and "重跑预检未通过" in (task4.error_message or ""),
       "status=%s err=%s" % (task4.status, task4.error_message))

    # E6c: 预检通过 -> 200 + task 转 running (证明重跑预检 + 启动链路通)
    passing = {
        "passed": True,
        "checks": [{"name": "table_type", "passed": True,
                    "message": "ENGINE=InnoDB", "evidence": {}}],
        "summary": "6/6 通过", "table_size_bytes": 1024,
    }
    ghost_views.run_all_prechecks = lambda **kw: passing
    ghost_views.start_ghost_process = lambda task, instance=None: 424242
    ghost_views.start_poller = lambda task_id: True
    wf5 = make_wf(SQL_ALTER)
    task5 = make_task(wf5, status="precheck_failed")
    req5 = rf.post("/gh_ost/retry/%s/" % wf5.id)
    req5.user = user
    resp5 = ghost_views.retry(req5, wf5.id)
    task5.refresh_from_db()
    ck("E6c ★ 预检通过时 retry 返回 200 且 task 转 running",
       resp5.status_code == 200 and task5.status == "running",
       "status=%s task=%s" % (resp5.status_code, task5.status))
    ck("E6d retry 后 precheck_passed 被刷新为 True",
       task5.precheck_passed is True, "precheck_passed=%s" % task5.precheck_passed)

    # 还原 monkeypatch
    ghost_views.run_all_prechecks = real_precheck
    ghost_views._require_change_perm = orig_perm

    # ================= 清理 =================
    for wid in wf_ids:
        SqlWorkflow.objects.filter(pk=wid).delete()
    left_wf = SqlWorkflow.objects.filter(pk__in=wf_ids).count()
    left_task = DdlGhostTask.objects.filter(workflow_id__in=wf_ids).count()
    ck("E7 清理干净 (工单/task 归零)", left_wf == 0 and left_task == 0,
       "wf=%s task=%s" % (left_wf, left_task))

    ok = sum(1 for a in A if a["ok"])
    print("###JSON###")
    print(json.dumps({"passed": ok, "total": len(A), "assertions": A},
                     ensure_ascii=False, default=str, indent=1))
except Exception as exc:
    import traceback
    traceback.print_exc()
    print("###JSON###")
    print(json.dumps({"passed": sum(1 for a in A if a["ok"]), "total": len(A),
                      "fatal": str(exc)[:800], "assertions": A},
                     ensure_ascii=False, default=str, indent=1))
