# -*- coding: utf-8 -*-
"""Phase 2-E6 只读深挖: 评估出的 3 条 MySQL 工单, 修复后会不会真的改变同步行为。

**只读**: 全程 SELECT, 不写库、不改配置、不重启。
"""
import re

from sql.models import SqlWorkflow, SqlWorkflowContent
from sql.extensions.ddl_sync.models import DdlSyncHistory, DdlSyncPair, DdlSyncTable

OUT = []


def p(s=""):
    print(str(s))
    OUT.append(str(s))


def split_fixed(sql_content):
    if not sql_content:
        return []
    lines = []
    for line in sql_content.splitlines():
        s = line.strip()
        if not s or s.startswith("--") or s.startswith("##"):
            continue
        if re.match(r"^\s*use\s+", s, re.IGNORECASE):
            continue
        lines.append(s)
    joined = "\n".join(lines)
    out = []
    for raw in joined.split(";"):
        c = raw.strip()
        if c:
            out.append(c)
    return out


p("=" * 78)
p("# 1. 原始 SQL 样本 (证明触发形态)")
p("=" * 78)
for wf_id in (4608, 4612, 4627, 5040, 5111):
    c = SqlWorkflowContent.objects.filter(workflow_id=wf_id).first()
    if not c:
        p("wf#%s -> 无内容" % wf_id)
        continue
    p("")
    p("--- wf#%s  instance=%s  db=%s ---"
      % (wf_id, c.workflow.instance.instance_name, c.workflow.db_name))
    raw = c.sql_content or ""
    p("原文长度 %d 字符" % len(raw))
    p("原文 (前 400 字符):")
    p(raw[:400])
    p("现状切分结果:")
    from sql.extensions.ddl_sync.services import sync_trigger as st
    for i, s in enumerate(st._split_statements(raw)):
        p("   [%d] %r" % (i, s[:120]))
    p("修复后切分结果:")
    for i, s in enumerate(split_fixed(raw)):
        p("   [%d] %r" % (i, s[:120]))

p("")
p("=" * 78)
p("# 2. 这些表在各库对清单里的归属 (决定修复后是否真会新增同步)")
p("=" * 78)

targets = [
    ("hly_accesscard", "accesscard_ztk_abnormal_appeal"),
    ("hly_usercenter", "usercenter_protocol_guarantor"),
    ("hly_usercenter", "usercenter_protocol_order"),
]

for db, tbl in targets:
    p("")
    p("### 表 %s.%s" % (db, tbl))
    pairs = DdlSyncPair.objects.filter(source_db=db).select_related(
        "source_instance", "target_instance"
    )
    if not pairs:
        p("   没有源库为 %s 的库对" % db)
        continue
    for pair in pairs:
        wl = DdlSyncTable.objects.filter(pair=pair, table_name=tbl, sync_type="whitelist")
        bl = DdlSyncTable.objects.filter(pair=pair, table_name=tbl, sync_type="blacklist")
        p("   库对 id=%s %s | 源 inst=%s(%s) -> 目标 inst=%s(%s) db_type=%s enabled=%s"
          % (pair.id, pair.name, pair.source_instance.instance_name,
             pair.source_db, pair.target_instance.instance_name,
             pair.target_db, pair.target_instance.db_type, pair.enabled))
        p("      白名单命中=%d 黑名单命中=%d" % (wl.count(), bl.count()))
        p("      该库对白名单总数=%d 黑名单总数=%d"
          % (DdlSyncTable.objects.filter(pair=pair, sync_type="whitelist").count(),
             DdlSyncTable.objects.filter(pair=pair, sync_type="blacklist").count()))

p("")
p("=" * 78)
p("# 3. Doris 两个试点库对的白名单里有没有这几张表")
p("=" * 78)
for pair in DdlSyncPair.objects.filter(target_instance__db_type="doris").select_related(
    "source_instance", "target_instance"
):
    p("")
    p("库对 id=%s %s  prefix=%s suffixes=%s enabled=%s"
      % (pair.id, pair.name, pair.target_table_prefix, pair.target_table_suffixes, pair.enabled))
    p("   白名单总数=%d 黑名单总数=%d"
      % (DdlSyncTable.objects.filter(pair=pair, sync_type="whitelist").count(),
         DdlSyncTable.objects.filter(pair=pair, sync_type="blacklist").count()))
    for db, tbl in targets:
        wl = DdlSyncTable.objects.filter(pair=pair, table_name=tbl, sync_type="whitelist")
        bl = DdlSyncTable.objects.filter(pair=pair, table_name=tbl, sync_type="blacklist")
        if wl.count() or bl.count():
            p("   -> %s 白=%d 黑=%d" % (tbl, wl.count(), bl.count()))

p("")
p("=" * 78)
p("# 4. 这 4 条工单当时的状态 (是否已结束, 修复会不会追溯生效)")
p("=" * 78)
for wf_id in (4608, 4612, 4627, 5040, 5111):
    wf = SqlWorkflow.objects.filter(id=wf_id).first()
    if not wf:
        continue
    hist = DdlSyncHistory.objects.filter(source_workflow_id=wf_id)
    p("wf#%-5s status=%-16s finish=%-20s 工单名=%s"
      % (wf_id, wf.status, str(wf.finish_time), (wf.workflow_name or "")[:40]))
    p("        该工单产生的 history 条数 = %d" % hist.count())
    for h in hist.select_related("pair"):
        p("          pair=%s table=%s status=%s err=%s"
          % (h.pair_id, h.table_name, h.sync_status, (h.error_message or "")[:60]))

p("")
p("__RESULT_BEGIN__")
p("__RESULT_END__")
