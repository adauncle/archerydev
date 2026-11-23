"""134 dev —— Doris 路线漏识别 DELETE 的端到端真跑演练 (含 A/B 对照)。

跑法 (134 dev):
    cd /opt/archery/prod && cat /tmp/_doris_p2_e6_drill.py \
        | PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell

真跑: 造**真实** SqlWorkflow + SqlWorkflowContent + WorkflowAudit(PASSED),
      走平台自己的 post_save 信号 -> workflow_passed_handler -> _sync_doris_pair,
      连真实 dev MySQL 源库 + 真实 dev Doris, 产出**真实**镜像工单 + 真实 history。

A/B 对照: 同一份 SQL, 分别在「改前(legacy 拆法)」与「改后(新拆法)」下各跑一遍,
          证明因果 —— 改前漏掉 / 改后同步。

不删任何库/表; 演练产物 (库对 + 清单 + 工单 + history + audit) 收尾清理干净。
"""
import re

from django.utils import timezone

from common.utils.const import WorkflowStatus, WorkflowType
from sql.models import (
    Instance, ResourceGroup, Users, SqlWorkflow, SqlWorkflowContent, WorkflowAudit,
)
from sql.extensions.ddl_sync.models import (
    DdlSyncPair, DdlSyncTable, DdlSyncHistory, DdlSyncAuditLog,
)
from sql.extensions.ddl_sync.services import compute_diff as CD
from sql.extensions.ddl_sync.services import sync_trigger as ST

TAG = "e6-drill"
DRILL_PAIR = "drill_%s" % TAG
MYSQL_PAIR = "drill_mysql_%s" % TAG

p = print
FAILED = []
CHECKS = []


def check(label, ok, extra=""):
    CHECKS.append((label, ok))
    p("  %s  %s%s" % ("PASS" if ok else "FAIL", label, (" — " + extra) if extra else ""))
    if not ok:
        FAILED.append(label)
    return ok


def legacy_split(sql_content):
    """改前的拆法 (先按 ';' 拆, 后逐行丢注释) —— A/B 对照用。"""
    if not sql_content:
        return []
    result = []
    for raw_stmt in sql_content.split(";"):
        cleaned_lines = []
        for line in raw_stmt.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("--") or stripped.startswith("##"):
                continue
            if re.match(r"^\s*use\s+", stripped, re.IGNORECASE):
                continue
            cleaned_lines.append(stripped)
        cleaned = "\n".join(cleaned_lines).strip()
        if not cleaned:
            continue
        result.append(cleaned)
    return result


def legacy_extract_doris_statements(sql_content):
    """改前的 Doris 语句识别 (用 legacy 拆法 + 同样的正则)。"""
    result = []
    for cleaned in legacy_split(sql_content):
        item = {
            "kind": "other", "supported": False, "table": "",
            "full": cleaned, "coldef": "", "rest": "", "reason": "",
        }
        m = ST._DORIS_ADD_COLUMN_RE.match(cleaned)
        if m:
            coldef = (m.group("coldef") or "").strip()
            head = coldef.split()[0].upper() if coldef.split() else ""
            item["table"] = (m.group("table") or "").strip("`")
            if head in ST._DORIS_NOT_ADD_COLUMN_HEADS:
                item["reason"] = "Doris 的 ADD/CREATE INDEX 建的是 inverted index, 与 MySQL B-tree 索引语义不同, 已跳过"
            else:
                item["kind"] = "add_column"
                item["supported"] = True
                item["coldef"] = coldef
            result.append(item)
            continue
        if ST._DORIS_MULTI_DELETE_RE.match(cleaned):
            item["kind"] = "delete_multi"
            item["reason"] = "Doris 不支持多表 DELETE (DELETE t1,t2 FROM ...), 已跳过"
            result.append(item)
            continue
        m = ST._DORIS_DELETE_RE.match(cleaned)
        if m:
            rest = (m.group("rest") or "").strip()
            item["kind"] = "delete"
            item["table"] = (m.group("table") or "").strip("`")
            if re.match(r"^USING\b", rest, re.IGNORECASE):
                item["reason"] = "Doris 不支持多表 DELETE (DELETE ... USING), 已跳过"
            elif re.search(r"\bORDER\s+BY\b", rest, re.IGNORECASE):
                item["reason"] = "Doris 的 DELETE 不支持 ORDER BY (删的行无法与源库对齐), 已跳过"
            else:
                item["supported"] = True
                item["rest"] = rest
            result.append(item)
            continue
        alt = ST._ALTER_PATTERN.match(cleaned)
        if alt:
            item["table"] = (alt.group("table") or "").strip("`")
        item["reason"] = "Doris 侧只同步 ADD COLUMN 与 DELETE, 该语句已跳过"
        result.append(item)
    return result


# ==================================================================
p("=" * 78)
p("Doris 路线漏识别 DELETE (注释分号劈坏) —— 134 dev 端到端真跑演练")
p("=" * 78)

# ---------- S0 环境 ----------
doris_inst = Instance.objects.filter(db_type="doris").order_by("id").first()
mysql_inst = Instance.objects.filter(db_type="mysql").order_by("id").first()
p()
p("[S0] 环境")
MIRROR_BEFORE = SqlWorkflow.objects.filter(workflow_name__contains="[镜像]").count()
HIST_BEFORE = DdlSyncHistory.objects.count()
p("  镜像工单基线 = %d 条 / history 基线 = %d 条" % (MIRROR_BEFORE, HIST_BEFORE))
p("  Doris 实例: id=%s %s" % (doris_inst.pk, doris_inst.instance_name))
p("  MySQL 实例: id=%s %s" % (mysql_inst.pk, mysql_inst.instance_name))

src_db = None
from sql.extensions.ddl_sync.services import compute_diff as _CD
for cand in ("hly_accesscard", "archery"):
    try:
        t = _CD._fetch_tables(mysql_inst, cand)
    except Exception:
        t = []
    if len(t) >= 2:
        src_db = cand
        break
if not src_db:
    p("  !! 找不到可用源库, 终止")
    import sys
    sys.exit(2)
p("  源库 = %s" % src_db)

tgt_db = "ods"
try:
    _CD._fetch_tables(doris_inst, tgt_db)
except Exception:
    tgt_db = "archery"
    try:
        _CD._fetch_tables(doris_inst, tgt_db)
    except Exception as exc:
        p("  !! Doris 目标库不可读: %s" % exc)
        import sys
        sys.exit(2)
p("  Doris 目标库 = %s" % tgt_db)

tgt_tables = _CD._fetch_tables(doris_inst, tgt_db)
prefixes = sorted({t.split("_")[1] for t in tgt_tables
                   if t.startswith("ods_") and len(t.split("_")) >= 4})
p("  Doris %d 张表, 前缀组 = %s" % (len(tgt_tables), prefixes))

grp, _ = ResourceGroup.objects.get_or_create(
    group_name="drill group %s" % TAG, defaults=dict(group_parent_id=0))
su = Users.objects.filter(is_superuser=True).first() or Users.objects.first()

# ---------- S1 建演练库对 ----------
p()
p("[S1] 建演练库对")
for nm in (DRILL_PAIR, MYSQL_PAIR):
    lo = DdlSyncPair.objects.filter(name=nm)
    if lo.exists():
        DdlSyncAuditLog.objects.filter(pair__in=lo).delete()
        DdlSyncTable.objects.filter(pair__in=lo).delete()
        lo.delete()

prefix = prefixes[0] if prefixes else "accard"
pair = DdlSyncPair.objects.create(
    name=DRILL_PAIR,
    source_instance=mysql_inst, source_db=src_db,
    target_instance=doris_inst, target_db=tgt_db,
    target_group=grp, target_group_name=grp.group_name,
    sync_mode="whitelist", enabled=True, created_by=su,
    target_table_prefix=prefix, target_table_suffixes="df,di",
)
p("  Doris 演练库对 id=%s (prefix=%s)" % (pair.id, prefix))

mysql_pair = DdlSyncPair.objects.create(
    name=MYSQL_PAIR,
    source_instance=mysql_inst, source_db=src_db,
    target_instance=mysql_inst, target_db=src_db,
    target_group=grp, target_group_name=grp.group_name,
    sync_mode="whitelist", enabled=False, created_by=su,
)
p("  MySQL 演练库对 id=%s (先 disabled, S4 再启用)" % mysql_pair.id)

# ---------- S2 挑一张 Doris 里真有对应表的源表 ----------
p()
p("[S2] 用真实映射规则挑一张能同步的源表")
src_tables = _CD._fetch_tables(mysql_inst, src_db)
tgt_set = set(tgt_tables)
good = []
for t in src_tables:
    cands, _r = ST._doris_target_candidates(pair, t)
    found = [c for c in cands if c in tgt_set]
    if found:
        good.append((t, found))
if not good:
    p("  !! 没有源表在 Doris 有对应表, 终止")
    import sys
    sys.exit(2)
TBL, CAND = good[0]
p("  源表 = %s -> Doris 候选 %s" % (TBL, CAND))
DdlSyncTable.objects.create(pair=pair, table_name=TBL, sync_type="whitelist")
p("  已把 %s 放进 Doris 库对白名单" % TBL)

# 造 WF5111 形态的 SQL: 注释里有中文分号
DRILL_SQL = (
    "-- 审批编号：E6DRILL20261123001,测试数据调用、优化;已咨询研发，无法处理，只能走数据优化审批，谢谢\r\n"
    "delete from\r\n"
    "  %s\r\n"
    "where\r\n"
    "  id = 999999999999\r\n" % TBL
)


def make_source_workflow(sql, name):
    """造一个真实的源工单 + 内容 + 审核记录 (PASSED), 然后触发 post_save 信号。"""
    wf = SqlWorkflow.objects.create(
        workflow_name=name,
        group_id=grp.group_id, group_name=grp.group_name,
        engineer=su.username, engineer_display="drill",
        audit_auth_groups="", status="workflow_manreviewing",
        syntax_type=1, is_backup=0,
        instance=mysql_inst, db_name=src_db,
    )
    SqlWorkflowContent.objects.create(workflow=wf, sql_content=sql, review_content="[]")
    WorkflowAudit.objects.create(
        group_id=grp.group_id, group_name=grp.group_name,
        workflow_id=wf.id, workflow_type=WorkflowType.SQL_REVIEW,
        workflow_title=name, workflow_remark="drill",
        audit_auth_groups=str(grp.group_id), current_audit=str(grp.group_id),
        next_audit="", current_status=WorkflowStatus.PASSED,
        create_user=su.username, create_time=timezone.now(), sys_time=timezone.now(),
    )
    return wf


def trigger(wf):
    """把工单状态改成 workflow_review_pass —— post_save 信号会走真实同步逻辑。"""
    wf.status = "workflow_review_pass"
    wf.save()
    return wf


# ---------- S3 A/B 对照 ----------
p()
p("[S3] A/B 对照: 同一份 SQL, 改前 vs 改后")

# --- 改前 (legacy) ---
# 注意: 用「存取还原」而不是 importlib.reload —— reload 会把 post_save 信号**重复注册**,
#       同一个 handler 跑两遍, 演练结果会被污染。
ORIG_EXTRACT_DORIS = ST._extract_doris_statements
ST._extract_doris_statements = legacy_extract_doris_statements
wf_a = make_source_workflow(DRILL_SQL, "[e6-drill-A] 改前")
trigger(wf_a)
hist_a = list(DdlSyncHistory.objects.filter(source_workflow=wf_a, pair=pair))
mirror_a = list(SqlWorkflow.objects.filter(workflow_name__contains="[镜像] [e6-drill-A]"))
p("  [改前] history=%d 条, 镜像工单=%d 条" % (len(hist_a), len(mirror_a)))
if hist_a:
    p("           history.table_name=%r status=%r err=%r"
      % (hist_a[0].table_name, hist_a[0].sync_status, (hist_a[0].error_message or "")[:60]))
check("改前: 识别不出表名 (记成「(未识别)」)",
      len(hist_a) == 1 and hist_a[0].table_name == "(未识别)",
      "table_name=%r" % (hist_a[0].table_name if hist_a else None))
check("改前: 不建镜像工单 (DELETE 被静默漏掉)", len(mirror_a) == 0,
      "镜像工单 %d 条" % len(mirror_a))

# --- 改后 (新代码) ---
ST._extract_doris_statements = ORIG_EXTRACT_DORIS
wf_b = make_source_workflow(DRILL_SQL, "[e6-drill-B] 改后")
trigger(wf_b)
hist_b = list(DdlSyncHistory.objects.filter(source_workflow=wf_b, pair=pair))
mirror_b = list(SqlWorkflow.objects.filter(workflow_name__contains="[镜像] [e6-drill-B]"))
p("  [改后] history=%d 条, 镜像工单=%d 条" % (len(hist_b), len(mirror_b)))
for h in hist_b:
    p("           history.table_name=%r status=%r" % (h.table_name, h.sync_status))
    p("           transformed=%r" % (h.transformed_ddl_text or "")[:120])

check("改后: 表名正确解析出来",
      len(hist_b) == 1 and hist_b[0].table_name == TBL,
      "table_name=%r (期望 %r)" % (hist_b[0].table_name if hist_b else None, TBL))
check("改后: 镜像工单建出来了", len(mirror_b) == 1, "镜像工单 %d 条" % len(mirror_b))
if mirror_b:
    p("  镜像工单 #%s instance=%s db=%s gh_ost=%s"
      % (mirror_b[0].id, mirror_b[0].instance.instance_name,
         mirror_b[0].db_name, mirror_b[0].enable_gh_ost))
    check("改后: 镜像工单落在 Doris 实例上",
          mirror_b[0].instance_id == doris_inst.id,
          "instance=%s" % mirror_b[0].instance.instance_name)
    check("改后: Doris 路线强制关 gh-ost", mirror_b[0].enable_gh_ost is False)
    content = SqlWorkflowContent.objects.filter(workflow=mirror_b[0]).first()
    msql = (content.sql_content if content else "")
    p("  镜像工单 SQL: %r" % msql[:160])
    check("改后: 镜像工单 SQL 指向 Doris 目标表 (ods_<简称>_<表名>_<后缀>)",
          any(c in msql for c in CAND),
          "候选 %s" % CAND)
    check("改后: 镜像工单 SQL 是 DELETE (不是被劈坏的碎片)",
          msql.strip().upper().startswith("DELETE"),
          msql[:60])
check("改后: history 状态是 syncing (进了同步流程)",
      len(hist_b) == 1 and hist_b[0].sync_status == "syncing",
      "status=%r" % (hist_b[0].sync_status if hist_b else None))

# ---------- S4 MySQL 路线零变化 ----------
p()
p("[S4] MySQL 路线零变化 (同一份 SQL, 打到 MySQL 库对)")
# 隔离: 两个演练库对源库/源实例相同, handler 会把两个库对一起匹配上。
# S4 只验 MySQL 路线 -> 临时把 Doris 库对停用、MySQL 库对启用。
pair.enabled = False
pair.save(update_fields=["enabled"])
mysql_pair.enabled = True
mysql_pair.save(update_fields=["enabled"])
DdlSyncTable.objects.create(pair=mysql_pair, table_name=TBL, sync_type="whitelist")
wf_c = make_source_workflow(DRILL_SQL, "[e6-drill-C] mysql路线")
trigger(wf_c)
hist_c = list(DdlSyncHistory.objects.filter(source_workflow=wf_c, pair=mysql_pair))
mirror_c = list(SqlWorkflow.objects.filter(workflow_name__contains="[镜像] [e6-drill-C]"))
p("  MySQL 路线: history=%d 条, 镜像工单=%d 条" % (len(hist_c), len(mirror_c)))
check("MySQL 路线: 这份 SQL 不建镜像工单 (DELETE 不是 ALTER, 改前改后一致)",
      len(mirror_c) == 0, "镜像工单 %d 条" % len(mirror_c))
check("MySQL 路线: 这份 SQL 连 history 都不写 (改前改后一致)",
      len(hist_c) == 0, "history %d 条" % len(hist_c))

# MySQL 路线的正常 ALTER 仍要能同步 (证明路线没被改坏)
ALTER_SQL = "ALTER TABLE %s ADD COLUMN e6_drill_col int DEFAULT NULL;" % TBL
wf_d = make_source_workflow(ALTER_SQL, "[e6-drill-D] mysql正常alter")
trigger(wf_d)
hist_d = list(DdlSyncHistory.objects.filter(source_workflow=wf_d, pair=mysql_pair))
mirror_d = list(SqlWorkflow.objects.filter(workflow_name__contains="[镜像] [e6-drill-D]"))
p("  MySQL 路线正常 ALTER: history=%d 条, 镜像工单=%d 条" % (len(hist_d), len(mirror_d)))
check("MySQL 路线: 正常 ALTER 照常同步 (路线没被改坏)",
      len(mirror_d) == 1, "镜像工单 %d 条" % len(mirror_d))

# MySQL 路线 + 带分号注释的 ALTER —— 本次**故意不改** (选项①), 行为与改前一致
wf_e = make_source_workflow(
    "-- 备注; 里面有分号\n" + ALTER_SQL, "[e6-drill-E] mysql带分号注释")
trigger(wf_e)
hist_e = list(DdlSyncHistory.objects.filter(source_workflow=wf_e, pair=mysql_pair))
mirror_e = list(SqlWorkflow.objects.filter(workflow_name__contains="[镜像] [e6-drill-E]"))
p("  MySQL 路线带分号注释 ALTER: history=%d 条, 镜像工单=%d 条"
  % (len(hist_e), len(mirror_e)))
check("MySQL 路线: 带分号注释的 ALTER 仍识别不到 (选项① 保持现状, 与改前一致)",
      len(mirror_e) == 0, "镜像工单 %d 条" % len(mirror_e))

# ---------- S5 清理 ----------
p()
p("[S5] 清理演练产物")
drill_wf_ids = list(SqlWorkflow.objects.filter(
    workflow_name__contains="[e6-drill-").values_list("id", flat=True))
mirror_ids = list(SqlWorkflow.objects.filter(
    workflow_name__contains="[镜像] [e6-drill-").values_list("id", flat=True))
all_ids = list(drill_wf_ids) + list(mirror_ids)
DdlSyncHistory.objects.filter(source_workflow_id__in=drill_wf_ids).delete()
DdlSyncHistory.objects.filter(target_workflow_id__in=mirror_ids).delete()
DdlSyncHistory.objects.filter(pair__in=[pair, mysql_pair]).delete()
DdlSyncAuditLog.objects.filter(pair__in=[pair, mysql_pair]).delete()
DdlSyncTable.objects.filter(pair__in=[pair, mysql_pair]).delete()
WorkflowAudit.objects.filter(workflow_id__in=all_ids).delete()
SqlWorkflowContent.objects.filter(workflow_id__in=all_ids).delete()
SqlWorkflow.objects.filter(id__in=all_ids).delete()
DdlSyncPair.objects.filter(name__in=[DRILL_PAIR, MYSQL_PAIR]).delete()
ResourceGroup.objects.filter(group_name="drill group %s" % TAG).delete()

check("演练库对已删", not DdlSyncPair.objects.filter(
    name__in=[DRILL_PAIR, MYSQL_PAIR]).exists())
check("没有残留 history", not DdlSyncHistory.objects.filter(
    pair__name__in=[DRILL_PAIR, MYSQL_PAIR]).exists())
check("镜像工单数回到基线",
      SqlWorkflow.objects.filter(workflow_name__contains="[镜像]").count() == MIRROR_BEFORE,
      "基线 %d / 现在 %d" % (MIRROR_BEFORE, SqlWorkflow.objects.filter(
          workflow_name__contains="[镜像]").count()))
check("history 总数回到基线", DdlSyncHistory.objects.count() == HIST_BEFORE,
      "基线 %d / 现在 %d" % (HIST_BEFORE, DdlSyncHistory.objects.count()))
check("没留下 [e6-drill 残留工单", not SqlWorkflow.objects.filter(
    workflow_name__contains="[e6-drill-").exists())

p()
p("=" * 78)
passed = len([c for c in CHECKS if c[1]])
p("通过 %d / %d" % (passed, len(CHECKS)))
if FAILED:
    p("DRILL_FAILED: %s" % FAILED)
    import sys
    sys.exit(2)
p("DRILL_OK —— Doris 路线漏识别 DELETE 已修复 (A/B 对照成立)")
