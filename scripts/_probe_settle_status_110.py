# -*- coding: utf-8 -*-
"""110 prod 只读: settle_status 在源库与 Doris 两侧的当前定义 + 完整镜像 SQL"""
import pymysql

from sql.models import Instance, SqlWorkflow, SqlWorkflowContent
from sql.extensions.ddl_sync.models import DdlSyncPair

print("=== 镜像工单 content#5229 的完整 SQL ===")
c = SqlWorkflowContent.objects.get(id=5229)
import json
for row in json.loads(c.execute_result):
    print("  sql:", row.get("sql"))
    print("  err:", row.get("errormessage"))
print()

pair = DdlSyncPair.objects.get(name="doris_ods_hly_etc_agency")
SRC_DB, SRC_TB = pair.source_db, "agency_commission_detail_new"
DORIS_TB = "ods_agcy_agency_commission_detail_new_df"
print("=== 同步对 ===", pair.name, pair.source_instance.instance_name, SRC_DB, "->", pair.target_instance.instance_name, pair.target_db)
print("  前缀:", pair.target_table_prefix, "后缀:", pair.target_table_suffixes)

src = pair.source_instance
u, p = src.get_username_password()
conn = pymysql.connect(host=src.host, port=src.port, user=u, password=p,
                       database=SRC_DB, connect_timeout=10, autocommit=True, charset="utf8mb4")
cur = conn.cursor()
print("=== 源库 %s.%s.settle_status ===" % (SRC_DB, SRC_TB))
cur.execute(
    "SELECT COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE, COLUMN_DEFAULT, COLUMN_COMMENT "
    "FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s "
    "AND COLUMN_NAME='settle_status'", (SRC_DB, SRC_TB))
for r in cur.fetchall():
    print("  ", r)
conn.close()

ti = pair.target_instance
u2, p2 = ti.get_username_password()
conn2 = pymysql.connect(host=ti.host, port=ti.port, user=u2, password=p2,
                        database=pair.target_db, connect_timeout=10, autocommit=True, charset="utf8mb4")
cur2 = conn2.cursor()
print("=== Doris %s.%s.settle_status ===" % (pair.target_db, DORIS_TB))
cur2.execute(
    "SELECT COLUMN_NAME, DATA_TYPE, IS_NULLABLE, COLUMN_DEFAULT, COLUMN_COMMENT "
    "FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s "
    "AND COLUMN_NAME='settle_status'", (pair.target_db, DORIS_TB))
rows = cur2.fetchall()
for r in rows:
    print("  ", r)
if not rows:
    print("   [Doris 侧该列不存在]")
    cur2.execute(
        "SELECT COLUMN_NAME, DATA_TYPE, IS_NULLABLE, COLUMN_DEFAULT, COLUMN_COMMENT "
        "FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s "
        "ORDER BY ORDINAL_POSITION", (pair.target_db, DORIS_TB))
    print("   Doris 现有列:")
    for r in cur2.fetchall():
        print("     ", r)
conn2.close()

print("=== 源工单 wf#5226 的原始 SQL ===")
c2 = SqlWorkflowContent.objects.filter(workflow_id=5226).first()
if c2:
    for row in json.loads(c2.execute_result or "[]"):
        print("  sql:", row.get("sql"))
