"""110 prod 只读诊断: 工单 #5226 为什么被判大表 (阈值显示与实际判定不一致)

## 关联: 待新建 changelog (大表告警阈值口径不一致)

只读: 不写任何数据。
"""
import json

from sql.models import SqlWorkflow, SqlWorkflowContent
from sql.extensions.ddl_gh_ost.services import table_risk
from sql.extensions.ddl_gh_ost.services.table_risk import (
    build_big_table_alert,
    classify_alter_operation,
    evaluate_ddl_risk,
    copy_threshold_mb,
    inplace_threshold_mb,
)
from sql.extensions.ddl_gh_ost.views import _parse_all_statements

WF_ID = 5226

out = {}
wf = SqlWorkflow.objects.get(pk=WF_ID)
inst = wf.instance
sql_text = SqlWorkflowContent.objects.get(workflow=wf).sql_content or ""
out["wf"] = {"id": wf.id, "name": wf.workflow_name, "engineer": wf.engineer,
             "status": wf.status, "instance": inst.instance_name,
             "instance_type": inst.type, "db": wf.db_name,
             "gh_ost_mode": getattr(wf, "gh_ost_mode", None),
             "enable_gh_ost": getattr(wf, "enable_gh_ost", None)}
out["thresholds"] = {
    "copy_mb": copy_threshold_mb(),
    "inplace_mb": inplace_threshold_mb(),
    "legacy_row": table_risk._setting_int("CUSTOM_BIG_TABLE_ROW_THRESHOLD",
                                          table_risk.DEFAULT_ROW_THRESHOLD),
    "legacy_size_mb": table_risk._setting_int("CUSTOM_BIG_TABLE_SIZE_THRESHOLD_MB",
                                               table_risk.DEFAULT_SIZE_THRESHOLD_MB),
    "byte_based_enabled": table_risk.byte_based_enabled(),
}

stmts = [s for s in _parse_all_statements(sql_text) if s.get("stmt_type") == "ALTER"]
out["alter_count"] = len(stmts)
out["sql_head"] = sql_text[:1500]

rows = []
for s in stmts:
    db = s.get("db") or wf.db_name
    tbl = s.get("table")
    sql = s.get("full")
    try:
        cls = classify_alter_operation(sql)
    except Exception as exc:
        cls = ("ERR", str(exc)[:200])
    try:
        d = evaluate_ddl_risk(inst, db, tbl, sql)
    except Exception as exc:
        d = {"error": str(exc)[:200]}
    try:
        alert = build_big_table_alert(inst, db, tbl, sql)
    except Exception as exc:
        alert = {"error": str(exc)[:200]}
    rows.append({
        "db": db, "table": tbl,
        "sql_head": (sql or "")[:180],
        "classify": {"risk_level": cls[0], "matched": cls[1]} if isinstance(cls, tuple) else cls,
        "decision": {k: v for k, v in (d or {}).items() if k != "risk_report"},
        "alert": alert,
    })
out["rows"] = rows

# 表大小原始值 (对照告警显示)
sizes = []
for s in stmts:
    db = s.get("db") or wf.db_name
    tbl = s.get("table")
    try:
        sizes.append({"db": db, "table": tbl,
                      "size": table_risk.fetch_table_size(inst, db, tbl)})
    except Exception as exc:
        sizes.append({"db": db, "table": tbl, "err": str(exc)[:200]})
out["sizes"] = sizes

print("###JSON###")
print(json.dumps(out, ensure_ascii=False, indent=1, default=str))
