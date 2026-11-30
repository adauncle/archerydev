"""110 prod 复验: gh-ost 两个尾巴修复 (precheck_failed 死锁 + native 假状态)

## 关联: docs/changelogs/2026-11-30_ddl-ghost-precheck-failed-deadlock.md

## 纪律 (生产红线)
- **不写生产数据**：所有临时工单 / ghost task 都在一个事务里造, 结束前
  `transaction.set_rollback(True)` 整体回滚, 回滚后核对计数归零。
- **不删任何库表**。
- **不连业务实例**：大表检测 `build_big_table_alert` 在进程内 mock 掉
  (它会去连实例查表大小), 本次改动不涉及该路径。
- 形态门不回归复验走**只读**脚本 `_shape_gate_prod_verify.py` (真实实例 + 真实工单 #5156)。

## 断言
A1 precheck_failed task -> 工单详情页有「立即执行」按钮 (死锁解除)
A2 precheck_failed task -> 详情页有预检失败告警块, 且列出失败项 + 标红锁表提示
A3 queued task -> 详情页**无**「立即执行」按钮 (防双 ALTER 不回归)
A4 存量 native 记录 + 无 ghost task -> 详情页**无** native 表格 / **无**绿条 (假状态消除)
A5 precheck_failed -> 进度面板有「重新预检并重试」+「取消迁移」两个按钮
A6 事务回滚 -> 临时工单 / ghost task 全部归零 (生产数据零变化)
"""
import json
import time

from django.db import transaction
from django.test import Client

from sql.models import Instance, ResourceGroup, SqlWorkflow, SqlWorkflowContent, Users
from sql.extensions.ddl_gh_ost.models import DdlGhostTask
from sql.extensions.ddl_gh_ost.services import table_risk

A = []
wf_ids = []


def ck(name, cond, detail=""):
    A.append({"name": name, "ok": bool(cond), "detail": str(detail)[:300]})


SQL_ALTER = "ALTER TABLE t_prod_verify_precheck ADD sg_a int NULL DEFAULT NULL"

# 生产 SqlWorkflow.workflow_name 上限较短 (max_length=50), 用短 tag
TAG = "pdv"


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


def make_wf(status="workflow_review_pass", enable_gh_ost=True, suffix=""):
    rg = ResourceGroup.objects.first()
    inst = Instance.objects.first()
    wf = SqlWorkflow.objects.create(
        workflow_name="%s-%s-%s" % (TAG, suffix, int(time.time()))[:50],
        group_id=rg.group_id, group_name=rg.group_name,
        engineer="archery", engineer_display="archery",
        audit_auth_groups="DBA", status=status,
        is_backup=True, instance=inst, db_name="hly_platform", syntax_type=1,
        enable_gh_ost=enable_gh_ost, gh_ost_mode="smart",
    )
    SqlWorkflowContent.objects.create(
        workflow=wf, sql_content=SQL_ALTER, review_content="{}",
    )
    wf_ids.append(wf.id)
    return wf


def make_task(wf, status="precheck_failed", index=0):
    return DdlGhostTask.objects.create(
        workflow=wf, task_type="ghost", statement_index=index,
        db_name=wf.db_name, table_name="t_prod_verify_precheck",
        alter_statement=SQL_ALTER,
        precheck_passed=False, precheck_report=failing_report(),
        status=status, error_message="预检未通过: table_type",
    )


try:
    # 大表检测会连实例 -> 进程内 mock 掉, 本次改动不涉及该路径
    table_risk.build_big_table_alert = lambda **kw: None

    user = Users.objects.get(username="archery")
    c = Client()
    c.force_login(user)

    with transaction.atomic():
        # ---------- A1 / A2: precheck_failed ----------
        wf1 = make_wf(suffix="precheck_failed")
        make_task(wf1, status="precheck_failed")
        r1 = c.get("/detail/%s/" % wf1.id, HTTP_HOST="127.0.0.1")
        h1 = r1.content.decode("utf-8", "replace")
        ck("A0 prod 详情页 200", r1.status_code == 200, "status=%s" % r1.status_code)
        ck("A1 ★ precheck_failed 工单详情页出现「立即执行」按钮 (死锁解除)",
           'value="立即执行"' in h1, "含按钮=%s" % ('value="立即执行"' in h1))
        ck("A2a precheck_failed 工单详情页出现预检失败告警块",
           'id="gh-ost-precheck-failed-block"' in h1,
           "含告警块=%s" % ('id="gh-ost-precheck-failed-block"' in h1))
        ck("A2b 告警块列出失败的预检项 table_type + 原因",
           "table_type" in h1 and "ENGINE=MyISAM" in h1,
           "name=%s msg=%s" % ("table_type" in h1, "ENGINE=MyISAM" in h1))
        ck("A2c table_type 失败额外标红提示锁表风险",
           "走普通 ALTER 同样会锁表重建" in h1,
           "含锁表提示=%s" % ("走普通 ALTER 同样会锁表重建" in h1))

        # ---------- A3: queued 仍挡住按钮 ----------
        wf2 = make_wf(suffix="queued")
        make_task(wf2, status="queued")
        r2 = c.get("/detail/%s/" % wf2.id, HTTP_HOST="127.0.0.1")
        h2 = r2.content.decode("utf-8", "replace")
        ck("A3 ★ queued 工单详情页**无**「立即执行」按钮 (防双 ALTER, 不回归)",
           'value="立即执行"' not in h2,
           "含按钮=%s" % ('value="立即执行"' in h2))

        # ---------- A4: 存量 native 假状态 (无 ghost task) ----------
        wf3 = make_wf(status="workflow_finish", enable_gh_ost=True, suffix="native")
        wf3.native_alter_results = [{
            "statement_index": 0, "db": "hly_platform",
            "table": "t_prod_verify_precheck", "alter": SQL_ALTER, "status": "pending",
        }]
        wf3.save(update_fields=["native_alter_results"])
        r3 = c.get("/detail/%s/" % wf3.id, HTTP_HOST="127.0.0.1")
        h3 = r3.content.decode("utf-8", "replace")
        ck("A4a ★ 存量 native 记录 + 无 ghost task -> 无 native 表格 (假状态消除)",
           "小表原生 ALTER 执行结果" not in h3,
           "含表格=%s" % ("小表原生 ALTER 执行结果" in h3))
        ck("A4b ★ 存量 native 记录 + 无 ghost task -> 无「已加入小表原生 ALTER 队列」绿条",
           'id="gh-ost-native-alter-block"' not in h3,
           "含绿条=%s" % ('id="gh-ost-native-alter-block"' in h3))

        # ---------- A5: 进度面板两个出口 ----------
        wf5 = make_wf(suffix="progress")
        make_task(wf5, status="precheck_failed")
        p5 = c.get("/gh_ost/progress/%s/" % wf5.id, HTTP_HOST="127.0.0.1")
        hp5 = p5.content.decode("utf-8", "replace")
        ck("A5 ★ precheck_failed 进度面板有 retryBtn + cancelBtn",
           'id="retryBtn"' in hp5 and 'id="cancelBtn"' in hp5,
           "retry=%s cancel=%s status=%s" % ('id="retryBtn"' in hp5,
                                             'id="cancelBtn"' in hp5, p5.status_code))
        ck("A5b 进度面板重试按钮打到 /gh_ost/retry/ 端点",
           "/gh_ost/retry/" in hp5, "")

        # ★ 显式回滚: atomic 块正常结束会**提交**, 必须 set_rollback 才能把
        #   上面造的临时工单 / ghost task 全部丢掉 (生产红线: 不写生产数据)
        transaction.set_rollback(True)
        ck("A5c 已标记事务回滚 (临时数据将全部丢弃)", True, "")

    # ---------- A6: 事务已回滚, 生产数据零变化 ----------
    left_wf = SqlWorkflow.objects.filter(workflow_name__startswith=TAG).count()
    left_task = DdlGhostTask.objects.filter(
        table_name="t_prod_verify_precheck").count()
    ck("A6 ★ 事务回滚, 临时工单 / ghost task 全部归零 (生产数据零变化)",
       left_wf == 0 and left_task == 0, "wf=%s task=%s" % (left_wf, left_task))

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
