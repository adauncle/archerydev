# -*- coding: utf-8 -*-
"""134 dev 复查: 本特性 E2E 在 134 dev 留下的残留 (工单/库对/白名单/资源组/审计/源表)。

用法: python scripts/_probe_run.py 134 scripts/_check_134_leftovers_134.py 300
"""
from sql.models import Instance, ResourceGroup, SqlWorkflow, SqlWorkflowContent
from sql.extensions.ddl_sync.models import DdlSyncHistory, DdlSyncPair, DdlSyncTable

wf_e2e = list(SqlWorkflow.objects.filter(workflow_name__startswith="[E2E]").values_list("id", "workflow_name"))
mir_e2e = list(SqlWorkflow.objects.filter(workflow_name__startswith="[镜像] [E2E]").values_list("id", "workflow_name"))
pair_e2e = list(DdlSyncPair.objects.filter(name__startswith="[E2E]").values_list("id", "name"))
tbl_e2e = list(DdlSyncTable.objects.filter(target_table_name="ods_accard_t1_df").values_list("id", "table_name"))
grp_e2e = list(ResourceGroup.objects.filter(group_name__startswith="[E2E]").values_list("group_id", "group_name"))
hist_e2e = list(DdlSyncHistory.objects.filter(source_workflow__workflow_name__startswith="[E2E]").values_list("id", "sync_status"))

print("### 残留 E2E 工单: %s" % (wf_e2e + mir_e2e or "0"))
print("### 残留 E2E 库对: %s" % (pair_e2e or "0"))
print("### 残留白名单(ods_accard_t1_df): %s" % (tbl_e2e or "0"))
print("### 残留 E2E 资源组: %s" % (grp_e2e or "0"))
print("### 残留 E2E 审计: %s" % (hist_e2e or "0"))

# 源表 (MySQL archery 库)
mysql_inst = Instance.objects.filter(id=1).first()
user, pwd = mysql_inst.get_username_password()
import pymysql  # noqa: E402
conn = pymysql.connect(host=mysql_inst.host, port=mysql_inst.port, user=user, password=pwd,
                       database="archery", connect_timeout=5, autocommit=True, charset="utf8mb4")
with conn.cursor() as cur:
    cur.execute("SHOW TABLES LIKE 'e2e%'")
    print("### 残留源表 e2e%%: %s" % (cur.fetchall(),))
    cur.execute("SHOW TABLES LIKE 't1'")
    print("### 残留探针表 t1: %s" % (cur.fetchall(),))
conn.close()
