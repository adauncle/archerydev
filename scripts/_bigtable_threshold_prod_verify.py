"""110 prod 复验: 大表告警的判定依据必须与实际判定口径一致 (2026-12-10)

## 关联: docs/changelogs/2026-12-10_big-table-alert-threshold-display-mismatch.md

## 纪律 (生产红线)
- **不写生产数据**：临时工单 / ghost task 在一个事务里造, 结束前
  `transaction.set_rollback(True)` 整体回滚, 回滚后核对计数归零。
- **不删任何库表**；**不改任何真实业务表**（只读 information_schema 拿表大小）。
- **不连业务实例做写操作**：`build_big_table_alert` 只查表大小。

## 断言
P1 用**生产真实工单 #5226 的真实 SQL + 真实实例** -> 告警阈值 = 30 (COPY 类),
   口径描述含「COPY 类操作」「阈值 30 MB」「34.6 MB」, 且**不出现**旧阈值 100MB/100000 行
P2 事务内造工单 -> 详情页出现「判定依据:」, **不出现**「阈值: 100000 行 或 100 MB」
P3 详情页多表块显示真实 ALTER 条数 (不再「共 多条 ALTER」)
P4 事务内调 column_diff 端点 -> big_table_alert 带 threshold_desc, 阈值 = 30
P5 事务回滚 -> 临时工单 / ghost task 归零 (生产数据零变化)
"""
import json
import time

from django.db import transaction
from django.test import Client
from django.test.utils import setup_test_environment

from sql.models import Instance, ResourceGroup, SqlWorkflow, SqlWorkflowContent, Users
from sql.extensions.ddl_gh_ost.models import DdlGhostTask
from sql.extensions.ddl_gh_ost.services.table_risk import build_big_table_alert

# ★ manage.py shell 里默认没开 test environment, response.context 会是 None
try:
    setup_test_environment()
except RuntimeError:
    pass

A = []
wf_ids = []
TAG = "pdv-bt"


def ck(name, cond, detail=""):
    A.append({"name": name, "ok": bool(cond), "detail": str(detail)[:300]})


try:
    user = Users.objects.get(username="archery")
    c = Client()
    c.force_login(user)

    # ================= P1: 生产真实工单 #5226 =================
    wf5226 = SqlWorkflow.objects.get(pk=5226)
    inst = wf5226.instance
    sql_text = SqlWorkflowContent.objects.get(workflow=wf5226).sql_content or ""
    from sql.extensions.ddl_gh_ost.views import _parse_all_statements

    stmts = [s for s in _parse_all_statements(sql_text) if s.get("stmt_type") == "ALTER"]
    # 找那条 COPY 类 (含 MODIFY) 的语句
    target = None
    for s in stmts:
        if "MODIFY" in (s.get("full") or "").upper():
            target = s
            break
    ck("P0 找到 wf#5226 里含 MODIFY 的那条 ALTER", target is not None,
       "alter_count=%s" % len(stmts))

    if target is not None:
        db = target.get("db") or wf5226.db_name
        tbl = target.get("table")
        alert = build_big_table_alert(inst, db, tbl, target.get("full"))
        ck("P1a 生产真实表判 COPY 并产告警",
           alert is not None and alert.get("threshold_source") == "copy",
           "table=%s alert=%s" % (tbl, alert))
        ck("P1b ★ 告警的字节阈值 = 30 (实际判定用的 COPY 阈值), 不是旧的 100",
           alert and alert.get("size_threshold_mb") == 30,
           "size_threshold_mb=%s" % (alert or {}).get("size_threshold_mb"))
        ck("P1c ★ 告警的行数阈值 = 0 (非 legacy 口径不按行数判)",
           alert and alert.get("row_threshold") == 0,
           "row_threshold=%s" % (alert or {}).get("row_threshold"))
        desc = (alert or {}).get("threshold_desc") or ""
        ck("P1d ★ 口径描述含「COPY 类操作」+「阈值 30 MB」+ 本表实测大小",
           "COPY 类操作" in desc and "阈值 30 MB" in desc and "34.6" in desc,
           "desc=%s" % desc)
        ck("P1e ★ 口径描述里**不出现**旧的 100MB / 100000 行",
           "100 MB" not in desc and "100000" not in desc, "desc=%s" % desc)

    # ================= P2/P3/P4: 页面渲染 (事务内) =================
    with transaction.atomic():
        rg = ResourceGroup.objects.first()
        wfx = SqlWorkflow.objects.create(
            workflow_name="%s-%s" % (TAG, int(time.time()))[:50],
            group_id=rg.group_id, group_name=rg.group_name,
            engineer="archery", engineer_display="archery",
            audit_auth_groups="DBA", status="workflow_manreviewing",
            is_backup=True, instance=inst, db_name=wf5226.db_name,
            syntax_type=1, enable_gh_ost=True, gh_ost_mode="smart",
        )
        SqlWorkflowContent.objects.create(
            workflow=wfx,
            sql_content=(
                "ALTER TABLE `hly_etc_agency`.`agency_commission_detail_new`\n"
                "  MODIFY COLUMN `settle_status` tinyint NOT NULL DEFAULT 0;\n"
                "ALTER TABLE `hly_etc_agency`.`agency_reward_detail_new`\n"
                "  MODIFY COLUMN `settle_status` tinyint NOT NULL DEFAULT 0"
            ),
            review_content="{}",
        )
        wf_ids.append(wfx.id)

        rx = c.get("/detail/%s/" % wfx.id, HTTP_HOST="127.0.0.1")
        hx = rx.content.decode("utf-8", "replace")
        ck("P2a ★ 详情页出现「判定依据:」", "判定依据:" in hx,
           "含=%s" % ("判定依据:" in hx))
        ck("P2b ★ 详情页**不出现**「阈值: 100000 行 或 100 MB」",
           "阈值: 100000 行 或 100 MB" not in hx,
           "含旧阈值=%s" % ("阈值: 100000 行 或 100 MB" in hx))
        ck("P2c ★ 详情页显示实际生效的 COPY 阈值 30 MB",
           "阈值 30 MB" in hx, "含=%s" % ("阈值 30 MB" in hx))
        ck("P2d ★ 详情页显示本表实测大小 34.6 MB",
           "34.6 MB" in hx, "含=%s" % ("34.6 MB" in hx))
        ck("P3a ★ 多表告警块显示真实 ALTER 条数",
           "共 2 条 ALTER" in hx, "含=%s" % ("共 2 条 ALTER" in hx))
        ck("P3b ★ 不再显示「共 多条 ALTER」",
           "共 多条 ALTER" not in hx, "含=%s" % ("共 多条 ALTER" in hx))
        try:
            ck("P3c alter_count 进了 context 且是真实值",
               rx.context.get("alter_count") == 2,
               "alter_count=%s" % rx.context.get("alter_count"))
        except AttributeError:
            ck("P3c alter_count 进了 context 且是真实值", False, "context 不可用")

        # P4: 提交页 column_diff 端点
        cd = c.post("/gh_ost/column_diff/", {
            "instance_id": inst.id, "db_name": wf5226.db_name,
            "sql_content": ("ALTER TABLE `hly_etc_agency`.`agency_commission_detail_new`\n"
                            "  MODIFY COLUMN `settle_status` tinyint NOT NULL DEFAULT 0"),
        }, HTTP_HOST="127.0.0.1")
        try:
            cdj = cd.json()
        except Exception:
            cdj = {}
        bta = cdj.get("big_table_alert") or {}
        ck("P4a ★ 提交页 column_diff 返回的 big_table_alert 带 threshold_desc",
           bool(bta.get("threshold_desc")), "bta_keys=%s" % sorted(bta.keys()))
        ck("P4b ★ 提交页返回的阈值 = 实际判定阈值 (30), 不是旧全局阈值 (100)",
           bta.get("size_threshold_mb") == 30,
           "size_threshold_mb=%s" % bta.get("size_threshold_mb"))
        ck("P4c ★ 提交页口径描述含「阈值 30 MB」",
           "阈值 30 MB" in (bta.get("threshold_desc") or ""),
           "desc=%s" % bta.get("threshold_desc"))

        # ★ 显式回滚: atomic 块正常结束会提交, 必须 set_rollback
        transaction.set_rollback(True)
        ck("P4d 已标记事务回滚", True, "")

    # ================= P5: 回滚后归零 =================
    left_wf = SqlWorkflow.objects.filter(workflow_name__startswith=TAG).count()
    left_task = DdlGhostTask.objects.filter(
        table_name__contains="agency_commission_detail_new").count()
    ck("P5 ★ 事务回滚, 临时工单 / ghost task 全部归零 (生产数据零变化)",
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
