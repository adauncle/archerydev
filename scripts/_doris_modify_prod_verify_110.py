"""110 prod 生产复验 —— #5233 修复上线后的真实验收 (只读业务数据)

P1  翻译层: 用生产**真实源工单 #5226** 的 SQL -> 生成的 Doris SQL 不含 MODIFY, 5 个新列都在
P2  实证: 生产**真实镜像工单 #5233** 的 sql_content 里确实烙着 MODIFY (旧翻译结果)
P3  历史行: #452/#453/#454 回填后 error_message = 真实 Doris 报错, sync_note = 联动说明
P4  详情页: /detail/5233/ 渲染后「错误信息」是真实报错、「联动说明」是联动说明, 两者不串位
P5  零副作用: DdlSyncHistory / SqlWorkflow 总数与部署前一致
"""
import json

from django.test.utils import setup_test_environment

from sql.models import SqlWorkflow, SqlWorkflowContent, Users
from sql.extensions.ddl_sync.models import DdlSyncHistory
from sql.extensions.ddl_sync.services import sync_trigger as st

setup_test_environment()

out = {}
results = []


def check(name, ok, detail=""):
    results.append({"name": name, "ok": bool(ok), "detail": str(detail)[:500]})
    print("### %s %s :: %s" % ("PASS" if ok else "FAIL", name, str(detail)[:300]))
    return bool(ok)


NEW_COLS = ["withdrawable_amount", "settle_rule", "commission_type",
            "tier_rule_id", "assess_rule_id"]

# ==================== P1 翻译层 (用生产真实源工单 SQL)
src = SqlWorkflow.objects.get(pk=5226)
src_sql = SqlWorkflowContent.objects.get(workflow=src).sql_content
stmts = st._extract_doris_statements(src_sql)
add_stmts = [s for s in stmts if s.get("kind") == "add_column" and s.get("supported")]
check("P1.0 源工单 #5226 解析出 %d 条可同步的 ADD COLUMN" % len(add_stmts),
      len(add_stmts) >= 3, len(add_stmts))

gen_sqls = []
dropped_all = []
for s in add_stmts:
    conv = st._convert_doris_add_column(s["coldef"], s["table"])
    gen_sqls.append((s["table"], conv["sql"]))
    dropped_all.extend(conv["dropped_parts"])

all_sql = "\n".join(x[1] for x in gen_sqls)
check("P1.1 ★ 生成给 Doris 的 SQL 里不含 MODIFY", "MODIFY" not in all_sql,
      all_sql[:400])
check("P1.2 ★ 生成给 Doris 的 SQL 里不含 settle_status", "settle_status" not in all_sql,
      all_sql[:400])
check("P1.3 ★ 5 个新列都在生成的 SQL 里",
      all(c in all_sql for c in NEW_COLS),
      [c for c in NEW_COLS if c not in all_sql] or "all present")
check("P1.4 被剥掉的子句报出来了", bool(dropped_all), len(dropped_all))
check("P1.5 ★ 剥掉原因点明 value column 不支持 NOT NULL",
      any("NOT NULL" in r for _p, r in dropped_all), dropped_all[:2])
out["generated_sqls"] = [{"table": t, "sql": s} for t, s in gen_sqls]

# ==================== P2 实证: 真实镜像工单 #5233 里烙着 MODIFY
mirror = SqlWorkflow.objects.get(pk=5233)
mirror_sql = SqlWorkflowContent.objects.get(workflow=mirror).sql_content
check("P2.1 ★ 真实镜像工单 #5233 的 SQL 确实烙着 MODIFY (旧翻译结果)",
      "MODIFY COLUMN `settle_status`" in mirror_sql, mirror_sql[:200])
check("P2.2 ★ 真实镜像工单的报错是 nullable->non-nullable",
      "Can not change from nullable to non-nullable"
      in (SqlWorkflowContent.objects.get(workflow=mirror).execute_result or ""),
      (SqlWorkflowContent.objects.get(workflow=mirror).execute_result or "")[:200])

# ==================== P3 历史行回填结果
for hid in (452, 453, 454):
    h = DdlSyncHistory.objects.get(pk=hid)
    check("P3.%d error_message = 真实 Doris 报错" % hid,
          "Can not change from nullable to non-nullable" in (h.error_message or ""),
          h.error_message)
    check("P3.%d sync_note = 联动说明" % hid,
          "联动切 failed" in (h.sync_note or ""), h.sync_note)
    check("P3.%d error_message 里不再有联动说明" % hid,
          "联动切" not in (h.error_message or ""), h.error_message)

# ==================== P4 详情页渲染
try:
    su = Users.objects.filter(is_superuser=True).order_by("id").first()
    from django.test import Client
    c = Client()
    c.force_login(su)
    r = c.get("/detail/5233/")
    html = r.content.decode("utf-8", errors="replace")
    check("P4.0 /detail/5233/ HTTP 200", r.status_code == 200, r.status_code)
    check("P4.1 页面出现「错误信息:」", "错误信息:" in html)
    check("P4.2 页面出现「联动说明:」", "联动说明:" in html)
    i_err = html.index("错误信息:")
    i_note = html.index("联动说明:")
    seg = html[i_err:i_note]
    check("P4.3 ★ 真实报错显示在「错误信息」后面",
          "Can not change from nullable to non-nullable" in seg, seg[:300])
    check("P4.4 ★ 联动说明没有串到「错误信息」位置",
          "联动切" not in seg, seg[:300])
    check("P4.5 「联动说明」后面是联动文案",
          "联动切 failed" in html[i_note:i_note + 300], html[i_note:i_note + 200])
except Exception as exc:
    import traceback
    check("P4.0 详情页渲染异常", False, traceback.format_exc()[:400])

# ==================== P5 零副作用对账
check("P5.1 DdlSyncHistory 总数 = 464 (部署前基线)",
      DdlSyncHistory.objects.count() == 464, DdlSyncHistory.objects.count())
check("P5.2 SqlWorkflow 总数 = 5224 (部署前基线)",
      SqlWorkflow.objects.count() == 5224, SqlWorkflow.objects.count())
check("P5.3 DdlSyncAuditLog 总数 = 39 (部署前基线)",
      __import__("sql.extensions.ddl_sync.models", fromlist=["x"]).DdlSyncAuditLog.objects.count() == 39,
      __import__("sql.extensions.ddl_sync.models", fromlist=["x"]).DdlSyncAuditLog.objects.count())

print("###JSON###")
print(json.dumps({
    "passed": sum(1 for r in results if r["ok"]),
    "total": len(results),
    "results": results,
}, ensure_ascii=False, separators=(",", ":"), default=str))
