# -*- coding: utf-8 -*-
"""110 prod: 只读排查 —— Doris 镜像工单 #5275 "ADD COLUMN ADD" 双重拼接。

⚠ 生产只读: 只 SELECT, 不写任何数据。

查:
  1. 源工单 wf#5218 的原始 SQL (SqlWorkflowContent)
  2. 镜像工单 #5275 的 SQL (SqlWorkflowContent)
  3. DdlSyncHistory 里这次同步的记录 (transformed_ddl_text / detail / reason)
  4. 本地用同一份输入跑一遍 _extract_doris_statements + _to_doris_add_column
     -> 看是不是**翻译层**把 ADD COLUMN 拼了两遍
"""
import re

from sql.extensions.ddl_sync.models import DdlSyncHistory
from sql.models import SqlWorkflow, SqlWorkflowContent

SRC_WF = 5218
MIRROR_WF = 5275


def dump_sql(wf_id, tag):
    print("=========== %s: 工单 #%s 的 SQL ===========" % (tag, wf_id))
    try:
        wf = SqlWorkflow.objects.get(id=wf_id)
        print("### workflow: id=%s workflow_name=%s status=%s instance=%s db=%s"
              % (wf.id, wf.workflow_name, wf.status, wf.instance_id, wf.db_name))
    except Exception as exc:  # noqa: BLE001
        print("### !! 取 workflow 失败: %s" % exc)
        return []
    try:
        content = SqlWorkflowContent.objects.get(workflow_id=wf_id)
        text = content.sql_content or ""
    except Exception as exc:  # noqa: BLE001
        print("### !! 取 sql_content 失败: %s" % exc)
        return []
    stmts = [s for s in re.split(r";\s*\n|\n\s*\n", text) if s.strip()]
    for i, s in enumerate(stmts, 1):
        print("--- 源语句 %d ---" % i)
        print(s.strip())
    return stmts


src_stmts = dump_sql(SRC_WF, "源工单")
dump_sql(MIRROR_WF, "镜像工单")

print("=========== DdlSyncHistory 最近记录 ===========")
qs = DdlSyncHistory.objects.order_by("-id")[:6]
for h in qs:
    print("--- history id=%s src_wf=%s target_wf=%s status=%s instance=%s db=%s table=%s"
          % (h.id, getattr(h, "source_workflow_id", "?"),
             getattr(h, "target_workflow_id", "?"), h.status,
             getattr(h, "instance_id", "?"), getattr(h, "db_name", "?"),
             getattr(h, "table_name", "?")))
    for attr in ("transformed_ddl_text", "detail", "reason", "error_message",
                 "sql_content", "mirror_sql"):
        v = getattr(h, attr, None)
        if v:
            print("    %s = %s" % (attr, str(v)[:600]))

print("=========== 本地复现: 翻译层是否拼了两遍 ADD COLUMN ===========")
from sql.extensions.ddl_sync.services.sync_trigger import (
    _extract_doris_statements,
    _to_doris_add_column,
)

for i, s in enumerate(src_stmts, 1):
    stmt = s.strip().rstrip(";")
    print("--- 输入语句 %d: %s" % (i, stmt[:200]))
    try:
        items = _extract_doris_statements(stmt)
    except Exception as exc:  # noqa: BLE001
        print("    !! _extract_doris_statements 异常: %s" % exc)
        continue
    for it in items:
        print("    kind=%s supported=%s table=%s" % (it["kind"], it["supported"], it["table"]))
        print("    coldef=%r" % (it.get("coldef") or "")[:300])
        if it["kind"] == "add_column" and it["supported"]:
            sql, note = _to_doris_add_column(it["coldef"], "ods_xxx_tbl")
            print("    >>> 翻译结果: %s" % sql)
            print("    >>> note: %s" % note)
            if re.search(r"ADD\s+COLUMN\s+ADD\s+COLUMN", sql, re.IGNORECASE):
                print("    !!! 复现: ADD COLUMN 拼了两遍 !!!")
