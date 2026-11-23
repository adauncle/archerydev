# -*- coding: utf-8 -*-
"""Phase 2-E6 只读风险评估: 修 _split_statements (先丢注释再拆) 对 MySQL 路线的影响面。

**只读**: 全程 SELECT / 只调函数, 不写库、不改配置、不重启服务。
在 110 prod 上跑, 目的是给「选项②两条路线一起修」提供量化依据。

判据:
  现状 (cur)  = 先按 ';' 拆, 后丢注释行   -> 注释里的分号会把注释劈坏
  修复 (fix)  = 先丢注释行, 再按 ';' 拆   -> 正确
两条路线各自能识别出哪些表 (ALTER 路径) / 哪些语句 (DELETE 路径)。
"""
import re

from sql.models import SqlWorkflow, SqlWorkflowContent
from sql.extensions.ddl_sync.models import DdlSyncHistory, DdlSyncPair
from sql.extensions.ddl_sync.services import sync_trigger as st

OUT = []


def p(s=""):
    print(str(s))
    OUT.append(str(s))


def split_fixed(sql_content):
    """修复版: 先丢注释行 / use 前缀, 再按 ';' 拆。"""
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


def alters_with(splitter, sql_content):
    """复用 _extract_all_alters 的正则, 只换 splitter。返回 [(db, table)] 列表。"""
    res = []
    for cleaned in splitter(sql_content):
        m = st._ALTER_PATTERN.match(cleaned)
        if not m:
            m = st._CREATE_INDEX_PATTERN.match(cleaned)
        if not m:
            continue
        db_raw = (m.group("schema") or "").replace("`", "").rstrip(".")
        db_name = db_raw.split(".")[0] if "." in db_raw else (db_raw or None)
        table = (m.group("table") or "").strip("`")
        res.append((db_name, table))
    return res


def doris_stmts_with(splitter, sql_content):
    """Doris 分支能识别出的语句 kind+table 集合 (简化版: 复用生产正则)。"""
    res = []
    for cleaned in splitter(sql_content):
        m = st._DORIS_DELETE_RE.match(cleaned)
        if m:
            res.append(("delete", m.group("table")))
            continue
        m = st._ALTER_PATTERN.match(cleaned)
        if m and "ADD COLUMN" in cleaned.upper():
            res.append(("add_column", (m.group("table") or "").strip("`")))
    return res


def has_semicolon_in_comment(sql_content):
    """触发条件: 存在一行 -- 注释且注释里带分号。"""
    if not sql_content:
        return False
    for line in sql_content.splitlines():
        s = line.strip()
        if s.startswith("--") and ";" in s:
            return True
    return False


def diff_report(label, rows):
    """rows: [(wf_id, sql_content, meta)]"""
    p("=" * 78)
    p("%s —— 共 %d 条工单" % (label, len(rows)))
    p("=" * 78)

    trigger = [r for r in rows if has_semicolon_in_comment(r[1])]
    p("A. 触发条件命中 (存在 -- 注释且注释含分号): %d 条" % len(trigger))

    alter_diff = []
    doris_diff = []
    for wf_id, content, meta in rows:
        if not content:
            continue
        cur_a = alters_with(st._split_statements, content)
        fix_a = alters_with(split_fixed, content)
        if cur_a != fix_a:
            alter_diff.append((wf_id, cur_a, fix_a, meta))
        cur_d = doris_stmts_with(st._split_statements, content)
        fix_d = doris_stmts_with(split_fixed, content)
        if cur_d != fix_d:
            doris_diff.append((wf_id, cur_d, fix_d, meta))

    p("B. MySQL 路线 (ALTER 识别结果) 会变的工单: %d 条" % len(alter_diff))
    p("C. Doris 路线 (ADD COLUMN/DELETE 识别结果) 会变的工单: %d 条" % len(doris_diff))

    if alter_diff:
        p("")
        p("--- B 明细 (最多列 20 条) ---")
        for wf_id, cur, fix, meta in alter_diff[:20]:
            p("  wf#%s %s" % (wf_id, meta))
            p("     现状识别: %s" % (cur if cur else "(无)"))
            p("     修复后  : %s" % (fix if fix else "(无)"))

    if doris_diff:
        p("")
        p("--- C 明细 (最多列 20 条) ---")
        for wf_id, cur, fix, meta in doris_diff[:20]:
            p("  wf#%s %s" % (wf_id, meta))
            p("     现状识别: %s" % (cur if cur else "(无)"))
            p("     修复后  : %s" % (fix if fix else "(无)"))
    return alter_diff, doris_diff


# ---------- 1. 总体盘点 ----------
p("#" * 78)
p("# Phase 2-E6 影响面评估 (只读)")
p("#" * 78)
p("SqlWorkflow 总数        : %d" % SqlWorkflow.objects.count())
p("SqlWorkflowContent 总数 : %d" % SqlWorkflowContent.objects.count())
p("DdlSyncHistory 总数     : %d" % DdlSyncHistory.objects.count())
p("DdlSyncPair 总数        : %d" % DdlSyncPair.objects.count())
p("")

# 库对按目标类型分布
mysql_pairs = list(DdlSyncPair.objects.filter(target_instance__db_type="mysql"))
doris_pairs = list(DdlSyncPair.objects.filter(target_instance__db_type="doris"))
p("库对: MySQL 目标 %d 个 / Doris 目标 %d 个" % (len(mysql_pairs), len(doris_pairs)))
p("")

# ---------- 2. Population A: 真正走过同步路线的源工单 ----------
hist_wf_ids = list(
    DdlSyncHistory.objects.values_list("source_workflow_id", flat=True).distinct()
)
p("走过同步路线的源工单 (去重) : %d 个" % len(hist_wf_ids))
p("")

pop_a = []
for c in SqlWorkflowContent.objects.filter(workflow_id__in=hist_wf_ids).select_related("workflow").iterator():
    pop_a.append((c.workflow_id, c.sql_content or "", "instance=%s" % c.workflow.instance.instance_name))
alter_a, doris_a = diff_report("Population A —— 已走过同步路线的源工单", pop_a)

# ---------- 3. Population B: 全部工单 (潜在面) ----------
p("")
pop_b = []
for c in SqlWorkflowContent.objects.all().select_related("workflow").iterator():
    pop_b.append((c.workflow_id, c.sql_content or "", "instance=%s" % c.workflow.instance.instance_name))
alter_b, doris_b = diff_report("Population B —— 全量工单", pop_b)

# ---------- 4. 结论 ----------
p("")
p("#" * 78)
p("# 结论")
p("#" * 78)
p("选项② (两条路线一起修) 的行为变更面:")
p("  已走过同步路线的工单中: ALTER 识别变化 %d 条 / Doris 语句识别变化 %d 条"
  % (len(alter_a), len(doris_a)))
p("  全量工单中          : ALTER 识别变化 %d 条 / Doris 语句识别变化 %d 条"
  % (len(alter_b), len(doris_b)))
p("")

# 新增识别 (修复后才认出来的 ALTER) —— 这是「行为变更」的真身
new_alters = [(w, c, f) for (w, c, f, _m) in alter_b if len(f) > len(c)]
lost_alters = [(w, c, f) for (w, c, f, _m) in alter_b if len(f) < len(c)]
p("  修复后**新增**识别到的 ALTER: %d 条" % len(new_alters))
for w, c, f in new_alters[:10]:
    p("     wf#%s  现状 %s -> 修复后 %s" % (w, c, f))
p("  修复后**不再**识别到的 ALTER: %d 条" % len(lost_alters))
for w, c, f in lost_alters[:10]:
    p("     wf#%s  现状 %s -> 修复后 %s" % (w, c, f))

p("")
p("__RESULT_BEGIN__")
p("\n".join(OUT))
p("__RESULT_END__")
