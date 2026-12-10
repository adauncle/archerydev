"""110 prod 只读: 源工单 #5226 当前状态 + Doris 目标表模型/列定义"""
import json

from sql.models import SqlWorkflow, SqlWorkflowContent
from sql.engines import get_engine

out = {}

for wid in (5226, 5233):
    wf = SqlWorkflow.objects.filter(pk=wid).first()
    if not wf:
        out["wf_%s" % wid] = "NOT FOUND"
        continue
    out["wf_%s" % wid] = {
        "id": wf.id, "name": wf.workflow_name, "status": wf.status,
        "instance": wf.instance.instance_name if wf.instance else None,
        "db_name": wf.db_name, "engineer": wf.engineer,
        "create_time": str(wf.create_time), "finish_time": str(wf.finish_time),
        "is_backup": getattr(wf, "is_backup", None),
        "is_manual": getattr(wf, "is_manual", None),
    }

wf = SqlWorkflow.objects.get(pk=5226)
eng = get_engine(instance=wf.instance)


def run(sql, db):
    try:
        r = eng.query(db_name=db, sql=sql)
    except Exception as exc:
        return {"ok": False, "err": str(exc)[:300]}
    err = getattr(r, "error", None)
    if err:
        return {"ok": False, "err": str(err)[:300]}
    raw = getattr(r, "rows", r)
    return {"ok": True, "rows": [[str(x) for x in row] for row in (raw or [])][:12]}


out["mysql_desc_settle_status"] = run(
    "DESC `agency_commission_detail_new`", wf.db_name)

# Doris 目标表模型 (只读)
doris_wf = SqlWorkflow.objects.get(pk=5233)
deng = get_engine(instance=doris_wf.instance)
out["doris_instance"] = {"id": doris_wf.instance.id, "name": doris_wf.instance.instance_name,
                         "host": doris_wf.instance.host, "port": doris_wf.instance.port}


def drun(sql, db):
    try:
        r = deng.query(db_name=db, sql=sql)
    except Exception as exc:
        return {"ok": False, "err": str(exc)[:300]}
    err = getattr(r, "error", None)
    if err:
        return {"ok": False, "err": str(err)[:300]}
    raw = getattr(r, "rows", r)
    return {"ok": True, "rows": [[str(x) for x in row] for row in (raw or [])][:12]}


out["doris_show_create"] = drun(
    "SHOW CREATE TABLE `ods_agcy_agency_commission_detail_new_df`", "ods")
out["doris_desc"] = drun("DESC `ods_agcy_agency_commission_detail_new_df`", "ods")
out["doris_null_count"] = drun(
    "SELECT COUNT(*) FROM `ods_agcy_agency_commission_detail_new_df` "
    "WHERE `settle_status` IS NULL", "ods")

print("###JSON###")
print(json.dumps(out, ensure_ascii=False, separators=(",", ":"), default=str))
