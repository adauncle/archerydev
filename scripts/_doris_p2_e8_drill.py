"""134 dev —— 源工单详情页跨库同步块 4 处展示缺陷的端到端真跑演练。

跑法 (134 dev):
    cd /opt/archery/prod && cat /tmp/_doris_p2_e8_drill.py \
        | PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell

真跑: 造**真实**源工单 + SqlWorkflowContent + WorkflowAudit + DdlSyncHistory,
      用 Django test client 打**真实路由** /detail/<id>/, 断言渲染出来的 HTML。

两种场景都验:
  A. 全部 skipped (target_workflow=None) —— 就是生产 wf#5113 的形态
  B. 一条生成了镜像工单 —— 验证计数与链接

不删任何库/表; 演练产物 (工单 + content + audit + history) 收尾清理干净。
"""
import re

from django.test import Client
from django.utils import timezone

from common.utils.const import WorkflowStatus, WorkflowType
from sql.models import (
    Instance, ResourceGroup, Users, SqlWorkflow, SqlWorkflowContent, WorkflowAudit,
)
from sql.extensions.ddl_sync.models import (
    DdlSyncPair, DdlSyncHistory, DdlSyncAuditLog,
)

TAG = "e8-drill"
p = print
FAILED = []
CHECKS = []


def check(label, ok, extra=""):
    CHECKS.append((label, ok))
    p("  %s  %s%s" % ("PASS" if ok else "FAIL", label, (" — " + extra) if extra else ""))
    if not ok:
        FAILED.append(label)
    return ok


# 生产 wf#5113 的原始 SQL (2026-11-23 从 110 prod 只读导出)
WF5113 = (
    "-- 审批编号：202611201826000392487,程阳提交的数据调用、优化;领导好！客服部同事支撑售后卡签更换的时候，"
    "将两个浙江卡车牌鲁Q100NT黄，苏DFM810黄牌的卡签信息回填我司系统时，填写反了，辛苦研发同事修改成正确的，"
    "鲁Q100NT， 黄牌，最新卡签号： 2505230361008699，3301082504900658苏DFM810 ， 黄牌，最新卡签号： 2510230261029098，"
    "3301012609900206 已告知其后面回填信息时仔细检查，避免此类错误，望领导审批为感！\n"
    "update\n"
    "  accesscard_cardaccount\n"
    "set\n"
    "  vehicle_id = 561629019049623555\n"
    "where\n"
    "  id = 1867106456340332559;\n"
    "update\n"
    "  accesscard_obuinfo\n"
    "set\n"
    "  vehicle_id = 561629019049623555\n"
    "where\n"
    "  id = 1867106456340398095;\n"
    "update\n"
    "  accesscard_cardaccount\n"
    "set\n"
    "  vehicle_id = 1417944875378737160\n"
    "where\n"
    "  id = 1867065181704683535;\n"
    "update\n"
    "  accesscard_obuinfo\n"
    "set\n"
    "  vehicle_id = 1417944875378737160\n"
    "where\n"
    "  id = 1867065181704749071;"
)

p("=" * 78)
p("详情页跨库同步块 4 处展示缺陷 —— 134 dev 端到端真跑演练")
p("=" * 78)

mysql_inst = Instance.objects.filter(db_type="mysql").order_by("id").first()
doris_inst = Instance.objects.filter(db_type="doris").order_by("id").first()
grp, _ = ResourceGroup.objects.get_or_create(
    group_name="e8 drill group %s" % TAG, defaults=dict(group_parent_id=0))
su = Users.objects.filter(is_superuser=True).first() or Users.objects.first()

p("")
p("[S0] 环境: MySQL id=%s %s | Doris id=%s %s"
  % (mysql_inst.pk, mysql_inst.instance_name, doris_inst.pk, doris_inst.instance_name))

HIST_BEFORE = DdlSyncHistory.objects.count()
WF_BEFORE = SqlWorkflow.objects.count()
p("  基线: 工单 %d 条 / history %d 条" % (WF_BEFORE, HIST_BEFORE))

# 找一个 Doris 库对 (134 dev 上演练完会清掉, 没有就建一个演练用的)
from sql.extensions.ddl_sync.services import compute_diff as _CD
pair = DdlSyncPair.objects.filter(target_instance__db_type="doris").first()
if not pair:
    src_db = None
    for cand in ("hly_accesscard", "archery"):
        try:
            t = _CD._fetch_tables(mysql_inst, cand)
        except Exception:
            t = []
        if len(t) >= 2:
            src_db = cand
            break
    tgt_db = "ods"
    try:
        _CD._fetch_tables(doris_inst, tgt_db)
    except Exception:
        tgt_db = "archery"
        _CD._fetch_tables(doris_inst, tgt_db)
    tgt_tables = _CD._fetch_tables(doris_inst, tgt_db)
    prefixes = sorted({t.split("_")[1] for t in tgt_tables
                       if t.startswith("ods_") and len(t.split("_")) >= 4})
    prefix = prefixes[0] if prefixes else "accard"
    pair = DdlSyncPair.objects.create(
        name="drill_e8_doris",
        source_instance=mysql_inst, source_db=src_db,
        target_instance=doris_inst, target_db=tgt_db,
        target_group=grp, target_group_name=grp.group_name,
        sync_mode="whitelist", enabled=True, created_by=su,
        target_table_prefix=prefix, target_table_suffixes="df,di",
    )
    p("  (新建演练 Doris 库对 id=%s, 源库=%s, 目标库=%s, prefix=%s)"
      % (pair.id, src_db, tgt_db, prefix))
else:
    p("  Doris 库对 id=%s %s" % (pair.id, pair.name))
DRILL_PAIR_CREATED = DdlSyncPair.objects.filter(name="drill_e8_doris").exists()


def make_workflow(name):
    wf = SqlWorkflow.objects.create(
        workflow_name=name,
        group_id=grp.group_id, group_name=grp.group_name,
        engineer=su.username, engineer_display="drill",
        audit_auth_groups="", status="workflow_finish",
        syntax_type=2, is_backup=0,
        instance=mysql_inst, db_name=pair.source_db,
    )
    SqlWorkflowContent.objects.create(workflow=wf, sql_content=WF5113, review_content="[]")
    WorkflowAudit.objects.create(
        group_id=grp.group_id, group_name=grp.group_name,
        workflow_id=wf.id, workflow_type=WorkflowType.SQL_REVIEW,
        workflow_title=name, workflow_remark="drill",
        audit_auth_groups=str(grp.group_id), current_audit=str(grp.group_id),
        next_audit="", current_status=WorkflowStatus.PASSED,
        create_user=su.username, create_time=timezone.now(), sys_time=timezone.now(),
    )
    return wf


def render(wf):
    client = Client()
    client.force_login(su)
    # 134 dev 的 ALLOWED_HOSTS 里没有 'testserver' -> 必须显式给一个在列表里的 Host
    r = client.get("/detail/%s/" % wf.id, HTTP_HOST="127.0.0.1")
    return r


def block_of(html):
    """抠出「DDL 跨库同步 - 已配置」那一段 alert 块。"""
    i = html.find("DDL 跨库同步 - 已配置")
    if i < 0:
        return ""
    start = html.rfind("<div class=\"alert", 0, i)
    end = html.find("</div>", i)
    return html[start:end] if start >= 0 else html[i:i + 2000]


# ---------- A. 全部 skipped (生产 wf#5113 形态) ----------
p("")
p("[S1] 场景 A: 4 条全 skipped (target_workflow=None) —— 生产 wf#5113 的形态")
wf_a = make_workflow("[e8-drill-A] 全部跳过")
# 用生产真实的 4 条 history 形态写库 (table_name 故意写成 '(未识别)', 模拟历史脏数据)
for i in range(4):
    DdlSyncHistory.objects.create(
        pair=pair, source_workflow=wf_a,
        table_name="(未识别)",
        ddl_text="update accesscard_x set a = 1 where id = %d" % i,
        sync_status="skipped",
        error_message="Doris 侧只同步 ADD COLUMN 与 DELETE, 该语句已跳过",
        finished_at=timezone.now(),
    )

r = render(wf_a)
p("  HTTP %s, content-type=%s" % (r.status_code, r.headers.get("Content-Type", "")))
check("场景A: 详情页 HTTP 200", r.status_code == 200, "status=%s" % r.status_code)
html = r.content.decode("utf-8", errors="replace")
blk = block_of(html)
p("  --- 渲染出来的跨库同步块 ---")
for line in (blk.splitlines() or ["(空)"]):
    if line.strip():
        p("    %s" % line.strip()[:150])

check("场景A: 渲染出真实跳过原因 (D1)",
      "Doris 侧只同步 ADD COLUMN 与 DELETE" in blk,
      "块里没找到真实原因")
check("场景A: 不再出现 'wf#None' (D2)", "wf#None" not in html)
check("场景A: 显示 '未生成镜像工单' (D2)", "未生成镜像工单" in blk)
check("场景A: 文案是「条同步判定」+「条已生成镜像工单」 (D3)",
      "条同步判定" in blk and "条已生成镜像工单" in blk)
check("场景A: 旧的错误文案已消失 (D3)",
      "共触发 <strong>4</strong> 个镜像工单" not in html
      and "个镜像工单:" not in blk)
check("场景A: 徽标是「已判定」而不是「联动中」 (D3)", "已判定" in blk)
check("场景A: 表名不再显示 (未识别) (D4)", "(未识别)" not in blk)
check("场景A: 表名是真实表名 (D4)", "accesscard_x" in blk,
      "块里没有真实表名")
check("场景A: 计数正确 —— 4 条判定 / 0 条镜像工单",
      re.search(r"共 <strong>4</strong> 条同步判定", blk) is not None
      and re.search(r"其中 <strong>0</strong> 条已生成镜像工单", blk) is not None,
      re.sub(r"\s+", " ", blk)[:180])

# ---------- B. 一条生成了镜像工单 ----------
p("")
p("[S2] 场景 B: 1 条 syncing (有镜像工单) —— 验证计数与链接")
wf_b = make_workflow("[e8-drill-B] 有镜像工单")
mirror = SqlWorkflow.objects.create(
    workflow_name="[镜像] [e8-drill-B] 有镜像工单",
    group_id=grp.group_id, group_name=grp.group_name,
    engineer=su.username, engineer_display="drill",
    audit_auth_groups="", status="workflow_manreviewing",
    syntax_type=2, is_backup=0,
    instance=doris_inst, db_name=pair.target_db,
)
SqlWorkflowContent.objects.create(
    workflow=mirror, sql_content="DELETE FROM t WHERE id = 1;", review_content="[]")
DdlSyncHistory.objects.create(
    pair=pair, source_workflow=wf_b, target_workflow=mirror,
    table_name="accesscard_cardaccount",
    ddl_text="delete from accesscard_cardaccount where id = 1",
    sync_status="syncing", transformed_ddl_text="DELETE FROM t WHERE id = 1;",
)
DdlSyncHistory.objects.create(
    pair=pair, source_workflow=wf_b,
    table_name="accesscard_obuinfo",
    ddl_text="update accesscard_obuinfo set a = 1 where id = 2",
    sync_status="skipped",
    error_message="Doris 侧只同步 ADD COLUMN 与 DELETE, 该语句已跳过",
    finished_at=timezone.now(),
)

r = render(wf_b)
check("场景B: 详情页 HTTP 200", r.status_code == 200, "status=%s" % r.status_code)
html = r.content.decode("utf-8", errors="replace")
blk = block_of(html)
p("  --- 渲染出来的跨库同步块 ---")
for line in (blk.splitlines() or ["(空)"]):
    if line.strip():
        p("    %s" % line.strip()[:150])

check("场景B: 有镜像工单时显示 wf# 链接",
      ("wf#%s" % mirror.id) in blk, "没找到 wf#%s" % mirror.id)
check("场景B: 有镜像工单时显示目标实例/库",
      doris_inst.instance_name in blk and pair.target_db in blk)
check("场景B: 不出现 'wf#None' (D2)", "wf#None" not in html)
check("场景B: 计数正确 —— 2 条判定 / 1 条镜像工单",
      re.search(r"共 <strong>2</strong> 条同步判定", blk) is not None
      and re.search(r"其中 <strong>1</strong> 条已生成镜像工单", blk) is not None,
      re.sub(r"\s+", " ", blk)[:180])
check("场景B: 徽标是「联动中」", "联动中" in blk)
check("场景B: 跳过那条也显示了真实原因",
      "Doris 侧只同步 ADD COLUMN 与 DELETE" in blk)
check("场景B: 跳过那条显示 '未生成镜像工单'", "未生成镜像工单" in blk)
check("场景B: 历史 '(未识别)' 行被渲染前兜底补成真实表名",
      "(未识别)" not in blk and "accesscard_obuinfo" in blk)

# ---------- C. 同步判定零变化 ----------
p("")
p("[S3] 同步判定零变化")
from sql.extensions.ddl_sync.services import sync_trigger as ST
stmts = ST._extract_doris_statements(WF5113)
check("UPDATE 仍然 unsupported (放行矩阵没动)",
      all(s["supported"] is False for s in stmts))
check("UPDATE 的跳过原因没变",
      all(s["reason"] == "Doris 侧只同步 ADD COLUMN 与 DELETE, 该语句已跳过" for s in stmts))
check("补表名后 kind 仍是 other",
      all(s["kind"] == "other" for s in stmts))

# ---------- D. 清理 ----------
p("")
p("[S4] 清理演练产物")
wf_ids = list(SqlWorkflow.objects.filter(workflow_name__contains="[e8-drill-")
              .values_list("id", flat=True))
DdlSyncHistory.objects.filter(source_workflow_id__in=wf_ids).delete()
DdlSyncHistory.objects.filter(target_workflow_id__in=wf_ids).delete()
WorkflowAudit.objects.filter(workflow_id__in=wf_ids).delete()
SqlWorkflowContent.objects.filter(workflow_id__in=wf_ids).delete()
SqlWorkflow.objects.filter(id__in=wf_ids).delete()
if DRILL_PAIR_CREATED:
    DdlSyncAuditLog.objects.filter(pair=pair).delete()
    DdlSyncPair.objects.filter(name="drill_e8_doris").delete()
ResourceGroup.objects.filter(group_name="e8 drill group %s" % TAG).delete()

check("演练工单已删", not SqlWorkflow.objects.filter(
    workflow_name__contains="[e8-drill-").exists())
check("history 回到基线", DdlSyncHistory.objects.count() == HIST_BEFORE,
      "基线 %d / 现在 %d" % (HIST_BEFORE, DdlSyncHistory.objects.count()))
check("工单数回到基线", SqlWorkflow.objects.count() == WF_BEFORE,
      "基线 %d / 现在 %d" % (WF_BEFORE, SqlWorkflow.objects.count()))

p()
p("=" * 78)
passed = len([c for c in CHECKS if c[1]])
p("通过 %d / %d" % (passed, len(CHECKS)))
if FAILED:
    p("DRILL_FAILED: %s" % FAILED)
    import sys
    sys.exit(2)
p("DRILL_OK —— 详情页跨库同步块 4 处展示缺陷已修复")
