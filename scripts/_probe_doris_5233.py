"""110 prod 只读诊断: Doris 目标表 settle_status 列定义 + 是否有 NULL (Doris 侧)

只读: 只跑 DESC / SELECT ... LIMIT, 不改任何数据。
"""
import json

from sql.models import SqlWorkflow
from sql.engines import get_engine

out = {}
wf = SqlWorkflow.objects.get(pk=5233)
inst = wf.instance
out["instance"] = {"id": inst.id, "name": inst.instance_name,
                   "type": inst.type, "db_type": inst.db_type,
                   "host": inst.host, "port": inst.port}

engine = get_engine(instance=inst)
out["version"] = getattr(engine, "server_version", None) or getattr(engine, "version", None)

TBL = "ods_agcy_agency_commission_detail_new_df"
DB = "ods"

# 1) 列定义 (元数据操作, 快)
try:
    r = engine.query(db_name=DB, sql="DESC `%s`" % TBL)
    rows = getattr(r, "rows", r)
    out["desc"] = [[str(x) for x in row] for row in rows]
except Exception as exc:
    out["desc_err"] = str(exc)[:400]

# 2) 是否有 NULL 值 (Doris 上聚合扫描可能慢, 用 LIMIT 1 提前退出)
try:
    r2 = engine.query(
        db_name=DB,
        sql="SELECT `settle_status` FROM `%s` WHERE `settle_status` IS NULL LIMIT 1" % TBL)
    rows2 = getattr(r2, "rows", r2)
    out["null_probe_rows"] = len(list(rows2))
    out["has_null"] = len(list(getattr(r2, "rows", r2) or [])) > 0
except Exception as exc:
    out["null_probe_err"] = str(exc)[:400]

# 3) 表行数 (可能慢, 失败不阻塞)
try:
    r3 = engine.query(db_name=DB, sql="SELECT COUNT(*) AS c FROM `%s`" % TBL)
    rows3 = list(getattr(r3, "rows", r3) or [])
    out["count"] = str(rows3[0][0]) if rows3 else None
except Exception as exc:
    out["count_err"] = str(exc)[:300]

print("###JSON###")
print(json.dumps(out, ensure_ascii=False, indent=1, default=str))
