"""110 prod 只读: Doris 侧另外两张目标表的当前列 (确认 #5233 第 1 条失败后第 2/3 条没执行)"""
import json

from sql.models import SqlWorkflow
from sql.engines import get_engine

out = {}
wf = SqlWorkflow.objects.get(pk=5233)
eng = get_engine(instance=wf.instance)

WANT = {
    "ods_agcy_agency_commission_detail_new_df": [
        "withdrawable_amount", "settle_rule", "commission_type", "tier_rule_id", "assess_rule_id"],
    "ods_agcy_agency_reward_detail_new_df": [
        "withdrawable_amount", "settle_rule", "deduct_type", "again_settle",
        "tier_rule_id", "assess_rule_id"],
    "ods_agcy_agency_advance_commission_df": ["advance_type"],
}


def run(sql, db):
    try:
        r = eng.query(db_name=db, sql=sql)
    except Exception as exc:
        return {"ok": False, "err": str(exc)[:300]}
    err = getattr(r, "error", None)
    if err:
        return {"ok": False, "err": str(err)[:300]}
    raw = getattr(r, "rows", r)
    return {"ok": True, "rows": [[str(x) for x in row] for row in (raw or [])]}


for tbl, want_cols in WANT.items():
    r = run("DESC `%s`" % tbl, "ods")
    if not r.get("ok"):
        out[tbl] = {"err": r.get("err")}
        continue
    have = [row[0] for row in r["rows"]]
    out[tbl] = {
        "total_cols": len(have),
        "want": {c: ("HAVE" if c in have else "MISSING") for c in want_cols},
        "missing": [c for c in want_cols if c not in have],
    }

print("###JSON###")
print(json.dumps(out, ensure_ascii=False, separators=(",", ":"), default=str))
