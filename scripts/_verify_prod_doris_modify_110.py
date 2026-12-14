# -*- coding: utf-8 -*-
"""110 prod 生产验证 (只读 dry-run): 用**真实库对 + 真实源工单 SQL** 走一遍新判定。

⚠ 全程只读:
   - 只查 information_schema / SHOW COLUMNS / 读工单 SQL
   - 只做翻译层计算 (纯内存)
   - **不建镜像工单、不写 DdlSyncHistory、不执行任何 DDL**

用法: python scripts/_probe_run.py 110 scripts/_verify_prod_doris_modify_110.py 600
"""
from sql.models import SqlWorkflow, SqlWorkflowContent
from sql.extensions.ddl_sync.models import DdlSyncHistory, DdlSyncPair
from sql.extensions.ddl_sync.services import sync_trigger as st

PAIR_NAME = "doris_ods_hly_etc_agency"
SRC_TBL = "agency_commission_detail_new"
SRC_WF_ID = 5226
MIRROR_WF_ID = 5233

print("### ===== 发布前基线计数 (只读) =====")
wf_before = SqlWorkflow.objects.count()
hist_before = DdlSyncHistory.objects.count()
print("###   SqlWorkflow=%s  DdlSyncHistory=%s" % (wf_before, hist_before))

pair = DdlSyncPair.objects.get(name=PAIR_NAME)
print("### 库对: id=%s %s  源=%s@%s/%s  目标=%s@%s/%s prefix=%s" % (
    pair.id, pair.name, pair.source_instance.instance_name,
    pair.source_instance.host, pair.source_db,
    pair.target_instance.instance_name, pair.target_instance.host,
    pair.target_db, pair.target_table_prefix))

# ---- 1. 真实源工单 SQL
src_wf = SqlWorkflow.objects.filter(id=SRC_WF_ID).first()
content = SqlWorkflowContent.objects.filter(workflow=src_wf).first() if src_wf else None
sql = content.sql_content if content else ""
print("### 真实源工单 wf#%s SQL:\n%s" % (SRC_WF_ID, sql[:900]))
m_wf = SqlWorkflow.objects.filter(id=MIRROR_WF_ID).first()
m_content = SqlWorkflowContent.objects.filter(workflow=m_wf).first() if m_wf else None
if m_content:
    print("### 真实镜像工单 wf#%s SQL:\n%s" % (MIRROR_WF_ID, m_content.sql_content[:900]))

# ---- 2. 两侧列定义 (只读)
src_cols = st._source_table_columns(pair, SRC_TBL)
print("### 源库当前 (改动前) %s.%s = %s" % (
    SRC_TBL, "settle_status", (src_cols or {}).get("settle_status")))
cands, _ = st._doris_target_candidates(pair, SRC_TBL)
existing, _ = st._doris_existing_tables(pair, cands)
print("### Doris 目标表候选=%s 真实存在=%s" % (cands, existing))
TARGET = existing[0] if existing else (cands[0] if cands else "")
dmeta = st._doris_table_columns(pair, TARGET)
print("### Doris 目标列现值 = %s" % ((dmeta or {}).get("settle_status")))

# ---- 3. 翻译层 dry-run (纯计算)
src_fetcher = st._make_source_column_comment_fetcher(pair)
meta_fetcher = st._make_doris_column_meta_fetcher(pair)
statements = st._extract_doris_statements(sql)
print("### 语句识别: %s" % [
    (s["kind"], s["table"], s["supported"]) for s in statements])

for s in statements:
    if s["kind"] != "add_column":
        continue
    res = st._convert_doris_add_column(
        s["coldef"], TARGET,
        meta_fetcher=meta_fetcher,
        source_comment_fetcher=src_fetcher,
        source_table=s["table"],
    )
    print("### --- dry-run 生成 (源表=%s) ---" % s["table"])
    print("###   sql  = %s" % res["sql"])
    print("###   note = %s" % res["note"])
    print("###   dropped = %s" % [d[1] for d in res["dropped_parts"]])
    ok_no_notnull = "NOT NULL" not in res["sql"]
    print("###   不含 NOT NULL: %s" % ok_no_notnull)
    print("###   含 MODIFY: %s" % ("MODIFY" in res["sql"]))

# ---- 4. 假设「注释改了」会生成什么 (只在内存里构造, 不落库不执行)
if src_cols:
    old = src_cols["settle_status"]["comment"]
    changed_part = (
        "MODIFY COLUMN `settle_status` tinyint NOT NULL DEFAULT 0 COMMENT '%s'"
        % (old + " (验证用假设: 注释改了)")
    )
    res2 = st._convert_doris_add_column(
        changed_part, TARGET,
        meta_fetcher=meta_fetcher,
        source_comment_fetcher=src_fetcher,
        source_table=SRC_TBL,
    )
    print("### --- dry-run: 假设注释改了 ---")
    print("###   sql  = %s" % res2["sql"])
    print("###   note = %s" % res2["note"])
    print("###   不含 NOT NULL: %s" % ("NOT NULL" not in res2["sql"]))
    print("###   带新注释: %s" % ("验证用假设" in res2["sql"]))

# ---- 5. dry-run 不该写任何东西
wf_after = SqlWorkflow.objects.count()
hist_after = DdlSyncHistory.objects.count()
print("### ===== dry-run 后计数 =====")
print("###   SqlWorkflow %s -> %s ; DdlSyncHistory %s -> %s" % (
    wf_before, wf_after, hist_before, hist_after))
print("###   未写库: %s" % (wf_before == wf_after and hist_before == hist_after))
