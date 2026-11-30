"""110 prod 复验: 形态门修复后的分流判定 (只读)

用**生产真实实例 + 生产真实工单 #5156 的 6 条语句**跑 evaluate_ddl_risk,
证明这条工单现在会被判成走原生 INSTANT (修复前是 gh-ost)。
"""
import json

from sql.models import SqlWorkflow, SqlWorkflowContent
from sql.extensions.ddl_gh_ost.services.table_risk import evaluate_ddl_risk
from sql.extensions.ddl_gh_ost.services.instant_add_column import check_alter_shape
from sql.extensions.ddl_gh_ost.views import _parse_all_statements

out = {}
wf = SqlWorkflow.objects.get(pk=5156)
inst = wf.instance
sql_text = SqlWorkflowContent.objects.get(workflow=wf).sql_content or ""
out["wf"] = {"id": wf.id, "name": wf.workflow_name, "instance": inst.instance_name,
             "db": wf.db_name}

stmts = [s for s in _parse_all_statements(sql_text) if s.get("stmt_type") == "ALTER"]
out["alter_count"] = len(stmts)
rows = []
for s in stmts:
    db = s.get("db") or wf.db_name
    tbl = s.get("table")
    sql = s.get("full")
    ok, msg, ev = check_alter_shape(sql)
    d = evaluate_ddl_risk(inst, db, tbl, sql)
    rows.append({
        "table": tbl,
        "cols": ev.get("column_count"),
        "shape_ok": ok,
        "use_ghost": d["use_ghost"],
        "threshold_source": d["threshold_source"],
        "risk_level": d["risk_level"],
        "size_mb": d.get("size_mb"),
        "rows": d.get("rows"),
        "version": d.get("version"),
        "table_gate": (d.get("table_gate") or {}).get("passed"),
        "reason": d["reason"],
    })
out["decisions"] = rows
out["all_native"] = all(r["use_ghost"] is False for r in rows)
out["all_instant"] = all(r["threshold_source"] == "instant" for r in rows)
print("###JSON###")
print(json.dumps(out, ensure_ascii=False, default=str, indent=1))
