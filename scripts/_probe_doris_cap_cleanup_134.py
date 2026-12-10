"""134 dev: 清理探查残留 (临时库 archery_probe_ddl / 临时表 probe_ddl_cap)

顺序: CANCEL ALTER (解除 SCHEMA_CHANGE) -> DROP TABLE -> DROP DATABASE
"""
import json

from sql.models import Instance
from sql.engines import get_engine

out = {}
inst = Instance.objects.filter(db_type="doris").first()
eng = get_engine(instance=inst)
DB = "archery_probe_ddl"
TBL = "probe_ddl_cap"


def run(sql, db=None):
    try:
        r = eng.query(db_name=db, sql=sql)
    except Exception as exc:
        return {"ok": False, "err": str(exc)[:300]}
    err = getattr(r, "error", None)
    if err:
        return {"ok": False, "err": str(err)[:300]}
    raw = getattr(r, "rows", r)
    return {"ok": True, "rows": [[str(x) for x in row] for row in (raw or [])][:10]}


out["cancel_alter"] = run("CANCEL ALTER TABLE `%s`.`%s`" % (DB, TBL))
out["show_alter_jobs"] = run("SHOW ALTER TABLE COLUMN `%s`.`%s`" % (DB, TBL))
out["drop_table"] = run("DROP TABLE IF EXISTS `%s`.`%s`" % (DB, TBL))
out["drop_db"] = run("DROP DATABASE IF EXISTS `%s`" % DB)
out["verify_db_gone"] = run("SHOW DATABASES")

print("###JSON###")
print(json.dumps(out, ensure_ascii=False, separators=(",", ":"), default=str))
