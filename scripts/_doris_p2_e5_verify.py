"""110 prod —— 一键配 Doris 分支 + 覆盖闸口 上线后复验 (只读为主)。

跑法 (110 prod):
    cd /dbdata/archery_v114_c9236a0 && cat /tmp/_doris_p2_e5_verify.py \
        | PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell

安全设计:
- compute_diff 是只读的 (只查 information_schema)
- 覆盖闸口的测试**整体包在外层 transaction.atomic() 里, 测完强制回滚** ——
  万一闸口没生效, DELETE 也只在事务里发生, 不会落库。
- 其它检查全是只读查询。
"""
import json

from django.db import transaction
from django.test import Client

from sql.models import SqlWorkflow, Users
from sql.extensions.ddl_sync.models import (
    DdlSyncPair, DdlSyncTable, DdlSyncHistory, DdlSyncAuditLog,
)
from sql.extensions.ddl_sync.services import compute_diff as CD
from sql.extensions.ddl_sync.services import sync_trigger as ST

p = print
FAILED = []
CHECKS = []


def check(label, ok, extra=""):
    CHECKS.append((label, ok))
    p("  %s  %s%s" % ("PASS" if ok else "FAIL", label, (" — " + extra) if extra else ""))
    if not ok:
        FAILED.append(label)
    return ok


p("=" * 78)
p("一键配 Doris 分支 + 覆盖闸口 —— 110 prod 上线后复验")
p("=" * 78)

# ------------------------------------------------------------------
# A. 库对现状
# ------------------------------------------------------------------
p()
p("[A] 库对现状")
pairs = list(DdlSyncPair.objects.all().order_by("id"))
for pr in pairs:
    if pr.target_instance.db_type == "doris":
        p("  id=%s %s  源=%s/%s 简称=%r 白=%d 黑=%d history=%d" % (
            pr.id, pr.name, pr.source_instance_id, pr.source_db,
            pr.target_table_prefix,
            pr.tables.filter(sync_type="whitelist").count(),
            pr.tables.filter(sync_type="blacklist").count(),
            pr.history.count()))
p("  库对总数 = %d (mysql目标 %d / doris目标 %d)" % (
    len(pairs),
    sum(1 for x in pairs if x.target_instance.db_type == "mysql"),
    sum(1 for x in pairs if x.target_instance.db_type == "doris")))
check("库对总数 = 21 (19 mysql + 2 doris)", len(pairs) == 21, "实际 %d" % len(pairs))
check("MySQL 目标库对仍是 19 个",
      sum(1 for x in pairs if x.target_instance.db_type == "mysql") == 19)
check("Doris 目标库对 = 2 个 (id=22 accesscard / id=23 billing)",
      sum(1 for x in pairs if x.target_instance.db_type == "doris") == 2)

d22 = DdlSyncPair.objects.get(name="doris_ods_hly_accesscard")
d23 = DdlSyncPair.objects.get(name="doris_ods_hly_billing")
check("id=22 白名单 144 张",
      d22.tables.filter(sync_type="whitelist").count() == 144,
      "实际 %d" % d22.tables.filter(sync_type="whitelist").count())
check("id=22 黑名单 0 张",
      d22.tables.filter(sync_type="blacklist").count() == 0,
      "实际 %d" % d22.tables.filter(sync_type="blacklist").count())
check("id=23 简称 = bill", d23.target_table_prefix == "bill",
      "实际 %r" % d23.target_table_prefix)
check("id=23 白名单 29 张",
      d23.tables.filter(sync_type="whitelist").count() == 29,
      "实际 %d" % d23.tables.filter(sync_type="whitelist").count())
check("id=23 黑名单 77 张",
      d23.tables.filter(sync_type="blacklist").count() == 77,
      "实际 %d" % d23.tables.filter(sync_type="blacklist").count())

# ------------------------------------------------------------------
# B. compute_diff Doris 分支实算
# ------------------------------------------------------------------
p()
p("[B] compute_diff Doris 分支实算 (连真实源库 + 真实 Doris)")
for pr in (d22, d23):
    d = CD.compute_diff(pr)
    p("  --- %s (id=%s, 简称=%r)" % (pr.name, pr.id, pr.target_table_prefix))
    p("      source_count=%s target_count=%s" % (d["source_count"], d["target_count"]))
    p("      whitelist=%d blacklist=%d orphans=%d" % (
        len(d["whitelist"]), len(d["blacklist"]), len(d["orphans"])))
    p("      hint=%r" % d["hint"])

    # 与「用生产映射函数独立算的真值」对照
    src_tables = CD._fetch_tables(pr.source_instance, pr.source_db)
    tgt_set = set(CD._fetch_tables(pr.target_instance, pr.target_db))
    truth_white, truth_black = [], []
    for t in src_tables:
        cands, _r = ST._doris_target_candidates(pr, t)
        found = [c for c in cands if c in tgt_set]
        (truth_white if found else truth_black).append(t)

    check("%s 建议白名单 == 真值 (老代码这里恒为 0)" % pr.name,
          sorted(d["whitelist"]) == sorted(truth_white),
          "算的 %d / 真值 %d" % (len(d["whitelist"]), len(truth_white)))
    check("%s 建议白名单非空" % pr.name, len(d["whitelist"]) > 0,
          "%d 张" % len(d["whitelist"]))
    check("%s 建议黑名单 == 真值 (老代码这里恒为全集)" % pr.name,
          sorted(d["blacklist"]) == sorted(truth_black),
          "算的 %d / 真值 %d" % (len(d["blacklist"]), len(truth_black)))
    check("%s 建议黑名单小于源表总数" % pr.name,
          len(d["blacklist"]) < len(src_tables),
          "%d / %d" % (len(d["blacklist"]), len(src_tables)))
    check("%s orphans 只含本库前缀" % pr.name,
          all(t.startswith("ods_%s_" % pr.target_table_prefix)
              for t in d["orphans"]), "%d 张" % len(d["orphans"]))
    check("%s source_count/target_count 是真实张数" % pr.name,
          d["source_count"] == len(src_tables) and d["target_count"] == len(tgt_set))
    # ★ 建议白名单 == 当前已配的白名单 (集合相等) —— 这才是「配好的清单没被动过」
    cur_white = sorted(
        pr.tables.filter(sync_type="whitelist").values_list("table_name", flat=True))
    check("%s 建议白名单 == 当前已配白名单 (集合相等)" % pr.name,
          sorted(d["whitelist"]) == cur_white,
          "建议 %d / 现配 %d" % (len(d["whitelist"]), len(cur_white)))

# 简称配错时的 hint (用内存对象, 不落库)
p()
p("[B2] 简称配错时的 hint (内存对象, 不落库)")
probe = DdlSyncPair(
    name="probe", source_instance=d22.source_instance, source_db=d22.source_db,
    target_instance=d22.target_instance, target_db=d22.target_db,
    target_group=d22.target_group, target_group_name=d22.target_group_name,
    sync_mode="blacklist", enabled=True, created_by=d22.created_by,
    target_table_prefix="wrong_prefix", target_table_suffixes="df,di",
)
d = CD.compute_diff(probe)
check("简称配错 -> 白名单 0 张", len(d["whitelist"]) == 0)
check("简称配错 -> 给出 hint", bool(d["hint"]), repr(d["hint"])[:120])
check("hint 里写出现在配的简称", "wrong_prefix" in d["hint"])

# ------------------------------------------------------------------
# C. 覆盖闸口 (整体包在事务里, 测完回滚)
# ------------------------------------------------------------------
p()
p("[C] 覆盖闸口 (外层事务包裹, 测完强制回滚 —— 万一闸口失效也不会落库)")
su = Users.objects.filter(is_superuser=True).first()
client = Client()
client.force_login(su)   # 先登录 (会话写在事务外)
url = "/ddl_sync/pair/%s/one_click_setup/" % d22.id
before = sorted(DdlSyncTable.objects.filter(pair=d22).values_list(
    "table_name", "sync_type"))

guard_status = None
guard_body = None
try:
    with transaction.atomic():
        r = client.post(url, data=json.dumps({
            "accept_whitelist": ["__probe_delete_me__"], "accept_blacklist": [],
        }), content_type="application/json", HTTP_HOST="127.0.0.1")
        guard_status = r.status_code
        ctype = r.headers.get("Content-Type", "")
        # 别截断 body —— 截断点可能落在 JSON 的 \uXXXX 转义中间, json.loads 会炸
        raw = r.content.decode("utf-8", "replace")
        check("闸口响应是 JSON (不是错误页)", "application/json" in ctype, ctype)
        if "application/json" in ctype:
            body = json.loads(raw)
            guard_body = body.get("error") or ""
            check("覆盖未确认 -> 400", guard_status == 400, "status=%s" % guard_status)
            check("错误消息写明将删除的条数",
                  str(len(before)) in guard_body, guard_body[:140])
            check("错误消息提示 confirm_overwrite / incremental",
                  "confirm_overwrite" in guard_body and "incremental" in guard_body)
        raise RuntimeError("__ROLLBACK_PROBE__")
except RuntimeError as e:
    if "__ROLLBACK_PROBE__" not in str(e):
        raise

after = sorted(DdlSyncTable.objects.filter(pair=d22).values_list(
    "table_name", "sync_type"))
check("闸口测试后 id=22 清单逐条一致 (事务已回滚)", after == before,
      "测试前 %d 条 / 现在 %d 条" % (len(before), len(after)))
check("没有多出 __probe_delete_me__",
      not DdlSyncTable.objects.filter(
          table_name="__probe_delete_me__").exists())

# ------------------------------------------------------------------
# D. 全局副产物
# ------------------------------------------------------------------
p()
p("[D] 全局副产物")
check("history 总数 = 50 (含 wf#5111 那条)",
      DdlSyncHistory.objects.count() == 50,
      "实际 %d" % DdlSyncHistory.objects.count())
mw = SqlWorkflow.objects.filter(workflow_name__contains="[镜像]")
check("镜像工单仍是 34 条", mw.count() == 34, "实际 %d" % mw.count())
check("没有镜像工单指向 Doris 实例 39",
      mw.filter(instance_id=39).count() == 0,
      "实际 %d" % mw.filter(instance_id=39).count())
check("审计日志 = 13 条 (历史 9 + id=22 的 2 + id=23 的 2)",
      DdlSyncAuditLog.objects.count() == 13,
      "实际 %d" % DdlSyncAuditLog.objects.count())
check("id=22 审计日志 2 条 (create + bulk_import)",
      DdlSyncAuditLog.objects.filter(pair=d22).count() == 2,
      "实际 %d" % DdlSyncAuditLog.objects.filter(pair=d22).count())
check("id=23 审计日志 >= 2 条 (含我改简称的 edit)",
      DdlSyncAuditLog.objects.filter(pair=d23).count() >= 2
      and DdlSyncAuditLog.objects.filter(
          pair=d23, action="edit").exists(),
      "实际 %d 条, edit=%d" % (
          DdlSyncAuditLog.objects.filter(pair=d23).count(),
          DdlSyncAuditLog.objects.filter(pair=d23, action="edit").count()))

p()
p("=" * 78)
passed = len([c for c in CHECKS if c[1]])
p("通过 %d / %d" % (passed, len(CHECKS)))
if FAILED:
    p("VERIFY_FAILED: %s" % FAILED)
    import sys
    sys.exit(2)
p("VERIFY_OK —— 一键配 Doris 分支 + 覆盖闸口 生产复验通过")
