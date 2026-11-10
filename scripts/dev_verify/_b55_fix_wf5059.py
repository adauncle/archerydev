# -*- coding: utf-8 -*-
"""DBA-bug 55/56 —— 修正 wf#5059 / task #62 的存量状态行（生产数据修正）。

跑法: cd /dbdata/archery_v114_c9236a0 && \
      PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell < /tmp/_b55_fix_wf5059.py

背景: task #62 的 gh-ost 其实**真跑成功了**（idx_project_id 已落地 / 205233 行无损 /
      无影子表残留），但因为 DBA-bug 55（retry 不重置工单状态）+ DBA-bug 56
      （终态不刷进度快照），工单状态停在 workflow_exception、进度停在 86%。

本脚本**带护栏**，任何一条前提不成立就中止，不写任何数据：
  1. task #62 存在且 status == success
  2. wf#5059 只挂了这一个 ghost task
  3. **目标库上 idx_project_id 真的存在**（查 information_schema.STATISTICS）
  4. wf.status 当前是 workflow_exception（不覆盖别的状态）

修正内容（各 1 行）：
  DdlGhostTask #62 : progress_pct / current_stage / progress_rows_copied /
                     progress_eta_seconds / progress_message
  SqlWorkflow #5059: status -> workflow_finish, finish_time -> task.finished_at

不碰任何业务表数据，只改 Archery 元库里的状态字段。
"""
import traceback

from django.utils import timezone

from sql.models import SqlWorkflow
from sql.extensions.ddl_gh_ost.models import DdlGhostTask
from sql.extensions.ddl_gh_ost.services import db as db_svc

import os

# 默认指向生产的 wf#5059 / task#62；可用环境变量覆盖, 便于在 134 dev 上用合成数据演练
TASK_ID = int(os.environ.get("B55_TASK_ID", "62"))
WF_ID = int(os.environ.get("B55_WF_ID", "5059"))
TARGET_DB = os.environ.get("B55_DB", "hly_platform")
TARGET_TABLE = os.environ.get("B55_TABLE", "waybill_union_carrier")
TARGET_INDEX = os.environ.get("B55_INDEX", "idx_project_id")

fail_reasons = []


def guard(cond, msg):
    if not cond:
        fail_reasons.append(msg)
    return cond


print("=" * 72)
print("DBA-bug 55/56 —— wf#%s / task #%s 存量状态修正" % (WF_ID, TASK_ID))
print("=" * 72)

try:
    task = DdlGhostTask.objects.get(id=TASK_ID)
except DdlGhostTask.DoesNotExist:
    print("[FAIL] task #%s 不存在" % TASK_ID)
    raise SystemExit(1)

wf = task.workflow
print("  目标: task#%s / wf#%s / %s.%s / index=%s"
      % (TASK_ID, WF_ID, TARGET_DB, TARGET_TABLE, TARGET_INDEX))
print("--- 修正前 ---")
print("  task#%s: status=%s stage=%s pct=%s rows=%s/%s eta=%s"
      % (task.id, task.status, task.current_stage, task.progress_pct,
         task.progress_rows_copied, task.progress_rows_total, task.progress_eta_seconds))
print("  wf#%s  : status=%s finish_time=%s"
      % (wf.id, wf.status, wf.finish_time))

# ---------- 护栏 ----------
guard(task.status == "success", "task 状态不是 success（当前 %s），不修正" % task.status)
guard(task.workflow_id == WF_ID,
      "task 不属于 wf#%s（当前 wf#%s）" % (WF_ID, task.workflow_id))
same_type = DdlGhostTask.objects.filter(workflow_id=WF_ID, task_type="ghost")
guard(same_type.count() == 1,
      "wf#%s 挂了 %s 个 ghost task，不唯一，不自动修正" % (WF_ID, same_type.count()))
guard(wf.status == "workflow_exception",
      "wf 状态不是 workflow_exception（当前 %s），不覆盖" % wf.status)

# ★ 最关键的一条: DDL 必须真的落地了
index_exists = False
try:
    inst = wf.instance
    conn = db_svc._connect_instance(inst, TARGET_DB)
    cur = conn.cursor()
    cur.execute(
        "SELECT COUNT(*) AS c FROM information_schema.STATISTICS "
        "WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s AND INDEX_NAME=%s",
        (TARGET_DB, TARGET_TABLE, TARGET_INDEX),
    )
    row = cur.fetchone()
    index_exists = bool(row) and int(row.get("c") or 0) > 0
    cur.execute("SELECT COUNT(*) AS c FROM `%s`.`%s`" % (TARGET_DB, TARGET_TABLE))
    live_rows = cur.fetchone().get("c")
    conn.close()
except Exception as exc:  # noqa: BLE001
    traceback.print_exc()
    fail_reasons.append("查目标库失败：%s" % exc)
    live_rows = None

print("  目标库 %s.%s 上 %s: %s（当前行数 %s）"
      % (TARGET_DB, TARGET_TABLE, TARGET_INDEX,
         "存在 ✅" if index_exists else "不存在 ❌", live_rows))
guard(index_exists,
      "目标库上 %s 不存在 —— DDL 没真落地，不能把工单标成成功" % TARGET_INDEX)

if fail_reasons:
    print("")
    print("!!! 护栏未通过, 中止, 未写任何数据:")
    for r in fail_reasons:
        print("   -", r)
    print("!!! FIX_ABORTED")
    raise SystemExit(1)

# ---------- 修正 ----------
# task 进度快照刷成成功态（DBA-bug 56）
task.progress_pct = 100
task.current_stage = "done"
task.progress_message = "迁移完成（cut-over 成功）"
task.progress_eta_seconds = 0
if task.progress_rows_total:
    task.progress_rows_copied = task.progress_rows_total
task.save(update_fields=["progress_pct", "current_stage", "progress_message",
                          "progress_eta_seconds", "progress_rows_copied"])

# 工单状态同步成完成（DBA-bug 55）
wf.status = "workflow_finish"
wf.finish_time = task.finished_at or timezone.now()
wf.save(update_fields=["status", "finish_time"])

task.refresh_from_db()
wf.refresh_from_db()
print("")
print("--- 修正后 ---")
print("  task#%s: status=%s stage=%s pct=%s rows=%s/%s"
      % (task.id, task.status, task.current_stage, task.progress_pct,
         task.progress_rows_copied, task.progress_rows_total))
print("  wf#%s  : status=%s finish_time=%s"
      % (wf.id, wf.status, wf.finish_time))
print("")
print("FIX_ALL_PASS")
