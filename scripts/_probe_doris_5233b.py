"""110 prod 只读诊断: Doris nullable->not-null 失败的精确原因 + MySQL 源表对照

只读: DESC / SELECT COUNT / SHOW ALTER TABLE COLUMN, 不改任何数据。
"""
import json

from sql.models import SqlWorkflow, SqlWorkflowContent
from sql.engines import get_engine

out = {}


def _rows(engine, db, sql):
    """跑一条查询, 返回 (行列表, 错误)。行列表是 list of list。"""
    try:
        r = engine.query(db_name=db, sql=sql)
        raw = getattr(r, "rows", r)
        if raw is None:
            return [], None
        return [[str(x) for x in row] for row in raw], None
    except Exception as exc:
        return [], str(exc)[:400]


# ================= Doris 目标表 =================
wf = SqlWorkflow.objects.get(pk=5233)
inst = wf.instance
doris = get_engine(instance=inst)
DB = "ods"
TBL = "ods_agcy_agency_commission_detail_new_df"

out["doris_instance"] = {"id": inst.id, "name": inst.instance_name,
                         "host": inst.host, "port": inst.port}

rows, err = _rows(doris, DB, "SELECT COUNT(*) FROM `%s` WHERE `settle_status` IS NULL" % TBL)
out["doris_null_count"] = rows[0][0] if rows else ("ERR:" + err if err else "EMPTY")

rows, err = _rows(doris, DB, "SELECT COUNT(*) FROM `%s` WHERE `settle_status` IS NOT NULL" % TBL)
out["doris_notnull_count"] = rows[0][0] if rows else ("ERR:" + err if err else "EMPTY")

# 对照组: 随便查一列, 确认查询链路通
rows, err = _rows(doris, DB, "SELECT `id` FROM `%s` LIMIT 1" % TBL)
out["doris_control_query_rows"] = rows if rows else ("ERR:" + err if err else "EMPTY")

# schema change 任务历史 (Doris 语法: 已 USE 库, 表名不带库前缀)
rows, err = _rows(doris, DB, "SHOW ALTER TABLE COLUMN `%s`" % TBL)
out["doris_alter_history"] = rows[:12] if rows else ("ERR:" + err if err else "EMPTY")

# ================= MySQL 源表对照 =================
src_wf = SqlWorkflow.objects.get(pk=5226)
src_inst = src_wf.instance
mysql = get_engine(instance=src_inst)
out["mysql_instance"] = {"id": src_inst.id, "name": src_inst.instance_name,
                          "host": src_inst.host, "port": src_inst.port,
                          "db_type": src_inst.db_type}
out["mysql_db"] = src_wf.db_name
out["mysql_sql"] = (SqlWorkflowContent.objects.get(workflow=src_wf).sql_content or "")[:1200]

# 源 SQL 里涉及的表
src_tables = ["agency_commission_detail_new", "agency_reward_detail_new",
               "agency_advance_commission"]
out["mysql_tables"] = {}
for t in src_tables:
    try:
        rows, err = _rows(mysql, src_wf.db_name, "DESC `%s`" % t)
        if rows:
            cols = [r for r in rows if r and r[0] == "settle_status"]
            out["mysql_tables"][t] = {"settle_status_desc": cols, "col_count": len(rows)}
        else:
            out["mysql_tables"][t] = {"err": err or "EMPTY"}
    except Exception as exc:
        out["mysql_tables"][t] = {"exc": str(exc)[:200]}

print("###JSON###")
print(json.dumps(out, ensure_ascii=False, indent=1, default=str))
