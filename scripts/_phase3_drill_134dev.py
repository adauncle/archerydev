# -*- coding: utf-8 -*-
"""134 dev —— Phase 3 端到端真跑演练。

跑法 (134 dev):
    cd /opt/archery/prod && cat /tmp/_phase3_drill_134dev.py \
        | PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell

前置: /tmp/_phase3_doris_pairs.py + /tmp/_phase3_manifest.py 已在机器上
      (scp 过去, 脚本靠 PHASE3_MANIFEST 指路)

真跑内容 (全部走平台**真实**代码路径):
  S1  配置脚本 dry-run —— 子进程跑真脚本, 断言: 清单 11 库对 / 161 行, 且**库没变**
  S2  配置脚本 apply  —— 断言: 11 库对全 enabled=False + 161 白名单行 + 新组 + 2 条审批流配置
  S3  幂等            —— 再 apply 一次, 断言计数**不变** (不重复创建)
  S4  白名单判定      —— 161 行逐条 _should_sync=True; 非清单表 =False
  S5  disabled 不触发 —— 真实源工单过审 -> 断言 **0 镜像工单 + 0 history**
  S6  enabled 真触发  —— 真实源工单过审 -> 断言 镜像工单生成 + 目标 Doris 表名正确
  S7  审批链打通      —— 断言 镜像工单 audit_auth_groups 非空且 == 模板组值 (证明新组审流配对了)
  S8  非清单表不触发  —— ALTER 清单外的表 -> 断言 不生成镜像工单
  S9  清理            —— 演练产物全删, 断言回到基线

不删任何库/表 (Doris / MySQL 都不动); 只删本次演练在 Archery 库里造的配置与工单记录。
"""
import json
import os
import subprocess
import sys

from django.utils import timezone

from common.utils.const import WorkflowStatus, WorkflowType
from sql.models import (
    Instance, ResourceGroup, Users, SqlWorkflow, SqlWorkflowContent, WorkflowAudit,
    WorkflowAuditSetting,
)
from sql.extensions.ddl_sync.models import (
    DdlSyncPair, DdlSyncTable, DdlSyncHistory, DdlSyncAuditLog,
)
from sql.extensions.ddl_sync.services import compute_diff as CD
from sql.extensions.ddl_sync.services import sync_trigger as ST

TAG = "phase3-drill"
CONFIG_SCRIPT = os.environ.get("PHASE3_CONFIG_SCRIPT", "/tmp/_phase3_doris_pairs.py")
MANIFEST_PATH = os.environ.get("PHASE3_MANIFEST", "/tmp/_phase3_manifest.py")
NEW_GROUP_NAME = "prod core for Doris"
DRILL_PAIR = "drill_%s" % TAG

p = print
FAILED = []
CHECKS = []


def check(label, ok, extra=""):
    CHECKS.append((label, ok))
    p("  %s  %s%s" % ("PASS" if ok else "FAIL", label, (" — " + extra) if extra else ""))
    if not ok:
        FAILED.append(label)
    return ok


def run_config(mode, env_extra=None):
    """子进程跑真配置脚本, 返回 (rc, stdout, stderr)。"""
    env = dict(os.environ)
    env["PHASE3_MODE"] = mode
    env["PHASE3_MANIFEST"] = MANIFEST_PATH
    env["PHASE3_GROUP_NAME"] = NEW_GROUP_NAME
    env["PYTHONIOENCODING"] = "utf-8"
    if env_extra:
        env.update(env_extra)
    with open(CONFIG_SCRIPT, encoding="utf-8") as f:
        r = subprocess.run(
            [sys.executable, "manage.py", "shell"],
            stdin=f, capture_output=True, env=env, cwd=os.getcwd(), timeout=600,
        )
    return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


p("=" * 78)
p("Phase 3 —— 11 个业务库推广到 Doris 同步路线 (134 dev 端到端真跑)")
p("=" * 78)

# ---------- S0 环境 + 基线 ----------
p("")
p("[S0] 环境与基线")
doris_inst = Instance.objects.filter(db_type="doris").order_by("id").first()
if not doris_inst:
    p("  !! 没有 Doris 实例, 终止")
    sys.exit(2)

# 找源库: 哪个 MySQL 实例上有 hly_accesscard (>=2 张表)
src_inst = None
src_db = None
for inst in Instance.objects.filter(db_type="mysql").order_by("id"):
    for db in ("hly_accesscard", "archery"):
        try:
            ts = CD._fetch_tables(inst, db)
        except Exception:
            ts = []
        if len(ts) >= 2:
            src_inst, src_db = inst, db
            break
    if src_inst:
        break
if not src_inst:
    p("  !! 找不到可用源库, 终止")
    sys.exit(2)

su = Users.objects.filter(is_superuser=True).first() or Users.objects.first()
tgt_db = "ods"
tgt_tables = CD._fetch_tables(doris_inst, tgt_db)
p("  Doris 实例 id=%s %s  目标库 %s (%d 张表)" % (
    doris_inst.id, doris_inst.instance_name, tgt_db, len(tgt_tables)))
p("  源: MySQL 实例 id=%s %s / 库 %s" % (src_inst.id, src_inst.instance_name, src_db))
p("  运维用户: %s" % su.username)
p("  配置脚本: %s" % CONFIG_SCRIPT)
p("  静态清单: %s" % MANIFEST_PATH)

# ---------- 清掉上次演练残留 ----------
# 基线必须在清残留之后取 —— 否则上次崩溃留下的东西会被算进基线,
# 收尾对比就会出现「少了 1 个组」这种假失败。
for nm in (DRILL_PAIR,):
    for old in DdlSyncPair.objects.filter(name=nm):
        DdlSyncAuditLog.objects.filter(pair=old).delete()
        DdlSyncTable.objects.filter(pair=old).delete()
        old.delete()
old_grp = ResourceGroup.objects.filter(group_name=NEW_GROUP_NAME).first()
if old_grp:
    for pr in DdlSyncPair.objects.filter(target_group=old_grp):
        DdlSyncAuditLog.objects.filter(pair=pr).delete()
        DdlSyncTable.objects.filter(pair=pr).delete()
        pr.delete()
    WorkflowAuditSetting.objects.filter(group_id=old_grp.group_id).delete()
    old_grp.users_set.clear()
    old_grp.delete()
    p("  (清掉上次演练残留组 %s)" % NEW_GROUP_NAME)

# ---------- 基线 (清残留之后取) ----------
BASE = {
    "wf": SqlWorkflow.objects.count(),
    "mirror": SqlWorkflow.objects.filter(workflow_name__contains="[镜像]").count(),
    "hist": DdlSyncHistory.objects.count(),
    "pair": DdlSyncPair.objects.count(),
    "tbl": DdlSyncTable.objects.count(),
    "grp": ResourceGroup.objects.count(),
    "audit": WorkflowAuditSetting.objects.count(),
}
p("  基线: 工单 %d / 镜像 %d / history %d / 库对 %d / 清单行 %d / 组 %d / 审流配置 %d" % (
    BASE["wf"], BASE["mirror"], BASE["hist"], BASE["pair"], BASE["tbl"],
    BASE["grp"], BASE["audit"]))

# ---------- 加载静态清单 ----------
import importlib.util

spec = importlib.util.spec_from_file_location("phase3_manifest", MANIFEST_PATH)
M = importlib.util.module_from_spec(spec)
spec.loader.exec_module(M)
NEW_PREFIXES = list(M.NEW_PREFIXES)
WHITELIST = M.WHITELIST
PREFIX_TO_LIB = M.PREFIX_TO_LIB
EXPECT_PAIRS = len(NEW_PREFIXES)
EXPECT_ROWS = sum(len(WHITELIST.get(x) or {}) for x in NEW_PREFIXES)

# ================================================================
# S1 配置脚本 dry-run
# ================================================================
p("")
p("[S1] 跑真配置脚本 (dry-run) —— 必须一行都不写")
rc, out, err = run_config("dry-run", {"PHASE3_SOURCE_INSTANCE_ID": str(src_inst.id),
                                       "PHASE3_CREATED_BY": su.username})
if rc != 0:
    p("  !! 配置脚本 dry-run 退出码 %s" % rc)
    p(out[-3000:])
    p(err[-2000:])
    check("S1 配置脚本 dry-run 正常退出", False, "rc=%s" % rc)
else:
    check("S1 配置脚本 dry-run 正常退出", True)
    check("S1 dry-run 报告了 11 个库对", ("配对名" in out) and ("doris_ods_hly_usercenter" in out))
    check("S1 dry-run 报告了 161 行清单", "161" in out)
    check("S1 dry-run 明说一行没写", "一行都没写" in out)
    after = {
        "pair": DdlSyncPair.objects.count(),
        "tbl": DdlSyncTable.objects.count(),
        "grp": ResourceGroup.objects.count(),
        "audit": WorkflowAuditSetting.objects.count(),
    }
    check("S1 dry-run 后库对/清单/组/审流配置计数全不变",
          after == {"pair": BASE["pair"], "tbl": BASE["tbl"],
                    "grp": BASE["grp"], "audit": BASE["audit"]},
          "%s vs 基线 %s" % (after, {k: BASE[k] for k in after}))

# ================================================================
# S2 配置脚本 apply
# ================================================================
p("")
p("[S2] 跑真配置脚本 (apply)")
rc, out, err = run_config("apply", {"PHASE3_SOURCE_INSTANCE_ID": str(src_inst.id),
                                    "PHASE3_CREATED_BY": su.username})
if rc != 0:
    p("  !! 配置脚本 apply 退出码 %s" % rc)
    p(out[-4000:])
    p(err[-3000:])
    check("S2 配置脚本 apply 正常退出", False, "rc=%s" % rc)
else:
    check("S2 配置脚本 apply 正常退出", True, out.strip().splitlines()[-1][:80] if out.strip() else "")
    check("S2 自检通过", "OK 全部自检通过" in out)

new_pairs = list(DdlSyncPair.objects.filter(name__startswith="doris_ods_"))
check("S2 新建 11 个 Doris 库对", len(new_pairs) == EXPECT_PAIRS,
      "实际 %d 个" % len(new_pairs))
check("S2 全部 enabled=False", all(not x.enabled for x in new_pairs),
      "enabled 的有 %d 个" % sum(1 for x in new_pairs if x.enabled))
check("S2 库对名与清单一致",
      sorted(x.name for x in new_pairs) ==
      sorted("doris_ods_%s" % PREFIX_TO_LIB[x] for x in NEW_PREFIXES))

n_rows = 0
bad_prefix = []
for x in new_pairs:
    pref = x.target_table_prefix
    wl = WHITELIST.get(pref) or {}
    got = set(DdlSyncTable.objects.filter(
        pair=x, sync_type="whitelist").values_list("table_name", flat=True))
    if set(wl) != got:
        bad_prefix.append("%s: 缺 %s 多 %s" % (pref, sorted(set(wl) - got)[:3],
                                              sorted(got - set(wl))[:3]))
    n_rows += len(got)
check("S2 白名单 161 行且逐个库对完全对得上", n_rows == EXPECT_ROWS and not bad_prefix,
      "实际 %d 行; %s" % (n_rows, bad_prefix))
check("S2 白名单行没带目标表覆盖 (target_table_name 留空)",
      DdlSyncTable.objects.filter(pair__in=new_pairs,
                                  sync_type="whitelist").exclude(target_table_name="").count() == 0)
check("S2 新库对没建黑名单行",
      DdlSyncTable.objects.filter(pair__in=new_pairs,
                                  sync_type="blacklist").count() == 0)

grp = ResourceGroup.objects.filter(group_name=NEW_GROUP_NAME).first()
check("S2 新审批组已建", grp is not None, "group_id=%s" % (grp.group_id if grp else "-"))
if grp:
    n_member = Users.objects.filter(resource_group=grp).count()
    tpl_member = Users.objects.filter(
        resource_group=ResourceGroup.objects.get(group_id=22)).count()
    check("S2 新组成员数与模板组一致", n_member == tpl_member,
          "%d vs 模板 %d" % (n_member, tpl_member))
    audits = WorkflowAuditSetting.objects.filter(group_id=grp.group_id)
    check("S2 新组配了 2 条审批流配置 (type=1/2)", audits.count() == 2,
          "实际 %d 条" % audits.count())
    tpl_audits = WorkflowAuditSetting.objects.filter(group_id=22)
    same = True
    for a in tpl_audits:
        b = audits.filter(workflow_type=a.workflow_type).first()
        if not b or b.audit_auth_groups != a.audit_auth_groups:
            same = False
    check("S2 新组审流的 audit_auth_groups 与模板组一致", same)
    check("S2 库对的 target_group 指向新组",
          all(x.target_group_id == grp.group_id for x in new_pairs))
    check("S2 库对的 target_instance 指向 Doris 实例",
          all(x.target_instance_id == doris_inst.id for x in new_pairs))
    check("S2 库对 target_db = ods", all(x.target_db == "ods" for x in new_pairs))
    check("S2 库对 source_db 与清单映射一致",
          all(x.source_db == PREFIX_TO_LIB[x.target_table_prefix] for x in new_pairs))

# 配置脚本没建出组/库对 -> 后面没法演练, 直接停 (别带着 None 往下跑)
if grp is None or not new_pairs:
    p("  !! 配置脚本没建出新审批组或库对, 后续演练无法进行, 终止")
    sys.exit(2)

# ================================================================
# S3 幂等
# ================================================================
p("")
p("[S3] 幂等: 再 apply 一次")
rc, out2, err2 = run_config("apply", {"PHASE3_SOURCE_INSTANCE_ID": str(src_inst.id),
                                       "PHASE3_CREATED_BY": su.username})
check("S3 第二次 apply 正常退出", rc == 0, "rc=%s" % rc)
check("S3 库对数不变", DdlSyncPair.objects.count() == BASE["pair"] + EXPECT_PAIRS,
      "%d" % DdlSyncPair.objects.count())
check("S3 白名单行数不变",
      DdlSyncTable.objects.count() == BASE["tbl"] + EXPECT_ROWS,
      "%d" % DdlSyncTable.objects.count())
check("S3 组数不变", ResourceGroup.objects.count() == BASE["grp"] + 1)
check("S3 审流配置数不变", WorkflowAuditSetting.objects.count() == BASE["audit"] + 2)

# ================================================================
# S4 白名单判定
# ================================================================
p("")
p("[S4] 白名单判定 (DBA-bug-49: 白名单 = 同步范围)")
bad_true = []
bad_false = []
checked_n = 0
for x in new_pairs:
    wl = set(DdlSyncTable.objects.filter(
        pair=x, sync_type="whitelist").values_list("table_name", flat=True))
    checked_n += len(wl)
    for t in wl:
        if not ST._should_sync(x, t):
            bad_true.append("%s:%s" % (x.target_table_prefix, t))
    for t in ("__not_in_whitelist__", "zzz_definitely_not_whitelisted"):
        if ST._should_sync(x, t):
            bad_false.append("%s:%s" % (x.target_table_prefix, t))
check("S4 161 行白名单逐条判定=同步", not bad_true and checked_n == EXPECT_ROWS,
      "实际判定 %d 行 (期望 %d); 异常 %s" % (checked_n, EXPECT_ROWS, bad_true[:5]))
check("S4 非清单表判定=不同步", not bad_false, "异常 %s" % bad_false[:5])

# ================================================================
# S5/S6/S7/S8 —— 真实工单跑同步判定
# ================================================================
p("")
p("[S5-S8] 真实源工单过审 -> 平台真实同步逻辑")

# 挑一张 Doris 里真有对应表的源表
drill_pair = DdlSyncPair.objects.create(
    name=DRILL_PAIR,
    source_instance=src_inst, source_db=src_db,
    target_instance=doris_inst, target_db=tgt_db,
    target_group=grp, target_group_name=grp.group_name,
    sync_mode="blacklist", enabled=False, created_by=su,
    target_table_prefix="accard", target_table_suffixes="df,di",
)
src_tables = CD._fetch_tables(src_inst, src_db)
tgt_set = set(tgt_tables)
good = []
for t in src_tables:
    cands, _r = ST._doris_target_candidates(drill_pair, t)
    found = [c for c in cands if c in tgt_set]
    if found:
        good.append((t, found))
if not good:
    p("  !! 134 dev Doris 里没有可映射的源表, 终止")
    sys.exit(2)
TBL, CAND = good[0]
DdlSyncTable.objects.create(pair=drill_pair, table_name=TBL, sync_type="whitelist")
p("  演练库对 id=%s (disabled) 源表=%s -> Doris %s" % (drill_pair.id, TBL, CAND))

DRILL_SQL = (
    "ALTER TABLE %s\n  ADD COLUMN phase3_drill_col INT NOT NULL DEFAULT 0 COMMENT 'phase3 drill';" % TBL
)


def make_source_workflow(sql, name):
    wf = SqlWorkflow.objects.create(
        workflow_name=name,
        group_id=grp.group_id, group_name=grp.group_name,
        engineer=su.username, engineer_display="drill",
        audit_auth_groups="", status="workflow_manreviewing",
        syntax_type=1, is_backup=0,
        instance=src_inst, db_name=src_db,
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
    wf.status = "workflow_review_pass"
    wf.save()
    return wf


# ---------- S5 disabled -> 不触发 ----------
wf5 = make_source_workflow(DRILL_SQL, "[phase3-drill-S5] disabled")
trigger(wf5)
m5 = list(SqlWorkflow.objects.filter(workflow_name__contains="[镜像] [phase3-drill-S5]"))
h5 = list(DdlSyncHistory.objects.filter(source_workflow=wf5))
check("S5 disabled 库对 -> 0 镜像工单", len(m5) == 0, "实际 %d 条" % len(m5))
check("S5 disabled 库对 -> 0 history (不写审计)", len(h5) == 0, "实际 %d 条" % len(h5))

# ---------- S6 enabled -> 真触发 ----------
drill_pair.enabled = True
drill_pair.save(update_fields=["enabled"])
wf6 = make_source_workflow(DRILL_SQL, "[phase3-drill-S6] enabled")
trigger(wf6)
m6 = list(SqlWorkflow.objects.filter(workflow_name__contains="[镜像] [phase3-drill-S6]"))
h6 = list(DdlSyncHistory.objects.filter(source_workflow=wf6))
check("S6 enabled 库对 -> 生成 1 个镜像工单", len(m6) == 1, "实际 %d 条" % len(m6))
check("S6 enabled 库对 -> 写 1 条 history", len(h6) == 1, "实际 %d 条" % len(h6))
if m6:
    mw = m6[0]
    p("    镜像工单 id=%s 实例=%s 库=%s 组=%s audit_auth_groups=%r" % (
        mw.id, mw.instance.instance_name, mw.db_name, mw.group_id, mw.audit_auth_groups))
    try:
        mcontent = mw.sqlworkflowcontent.sql_content
    except SqlWorkflowContent.DoesNotExist:
        mcontent = ""
    p("    镜像 SQL: %s" % mcontent.replace("\n", " ")[:160])
    check("S6 镜像工单目标是 Doris 实例 + ods 库",
          mw.instance_id == doris_inst.id and mw.db_name == tgt_db,
          "%s / %s" % (mw.instance.instance_name, mw.db_name))
    check("S6 镜像 SQL 指向正确的 Doris 表名 (%s)" % CAND[0],
          CAND[0] in mcontent, mcontent.replace("\n", " ")[:120])
    check("S6 镜像 SQL 里没有残留源表名",
          ("ALTER TABLE %s" % TBL) not in mcontent and ("ALTER TABLE `%s`" % TBL) not in mcontent)
    check("S6 镜像工单强制 disable gh-ost (Doris 不能用 gh-ost)", not mw.enable_gh_ost)
    # ---------- S7 审批链 ----------
    tpl_a = WorkflowAuditSetting.objects.filter(
        group_id=22, workflow_type=WorkflowType.SQL_REVIEW).first()
    expect = tpl_a.audit_auth_groups if tpl_a else ""
    check("S7 镜像工单 audit_auth_groups 非空 (新组审流配对了, 没走 fallback 留空)",
          bool(mw.audit_auth_groups), "实际 %r" % mw.audit_auth_groups)
    check("S7 镜像工单 audit_auth_groups == 模板组值 (%r)" % expect,
          mw.audit_auth_groups == expect, "实际 %r" % mw.audit_auth_groups)
    check("S7 镜像工单 group_id == 新组 (%s)" % (grp.group_id if grp else "-"),
          mw.group_id == (grp.group_id if grp else -1))

# ---------- S8 非清单表不触发 ----------
NON_WL = "zzz_not_in_whitelist_table"
wf8 = make_source_workflow(
    "ALTER TABLE %s ADD COLUMN phase3_drill_col2 INT NOT NULL DEFAULT 0;" % NON_WL,
    "[phase3-drill-S8] 非清单表")
trigger(wf8)
m8 = list(SqlWorkflow.objects.filter(workflow_name__contains="[镜像] [phase3-drill-S8]"))
h8 = list(DdlSyncHistory.objects.filter(source_workflow=wf8))
check("S8 清单外的表 -> 不生成镜像工单", len(m8) == 0, "实际 %d 条" % len(m8))
check("S8 清单外的表 -> history 记 skipped (可追溯)",
      len(h8) == 1 and h8[0].sync_status == "skipped",
      "实际 %s" % ([(x.table_name, x.sync_status) for x in h8],))

# ================================================================
# S9 清理
# ================================================================
p("")
p("[S9] 清理演练产物")
drill_wf_ids = list(SqlWorkflow.objects.filter(
    workflow_name__contains="phase3-drill").values_list("id", flat=True))
n_hist = DdlSyncHistory.objects.filter(source_workflow_id__in=drill_wf_ids).delete()[0]
n_audit = WorkflowAudit.objects.filter(workflow_id__in=drill_wf_ids).delete()[0]
n_cont = SqlWorkflowContent.objects.filter(workflow_id__in=drill_wf_ids).delete()[0]
n_wf = SqlWorkflow.objects.filter(id__in=drill_wf_ids).delete()[0]
p("  删: history %s / audit %s / content %s / 工单 %s" % (n_hist, n_audit, n_cont, n_wf))

for pr in DdlSyncPair.objects.filter(
        name__in=["doris_ods_%s" % PREFIX_TO_LIB[x] for x in NEW_PREFIXES]):
    DdlSyncAuditLog.objects.filter(pair=pr).delete()
    DdlSyncTable.objects.filter(pair=pr).delete()
    pr.delete()
DdlSyncAuditLog.objects.filter(pair=drill_pair).delete()
DdlSyncTable.objects.filter(pair=drill_pair).delete()
drill_pair.delete()
p("  删: 11 个新库对 + 161 白名单行 + 演练库对")

if grp:
    WorkflowAuditSetting.objects.filter(group_id=grp.group_id).delete()
    grp.users_set.clear()
    grp.delete()
    p("  删: 新审批组 %s + 2 条审流配置" % NEW_GROUP_NAME)

p("")
p("[S9] 清理后基线对比")
now = {
    "wf": SqlWorkflow.objects.count(),
    "mirror": SqlWorkflow.objects.filter(workflow_name__contains="[镜像]").count(),
    "hist": DdlSyncHistory.objects.count(),
    "pair": DdlSyncPair.objects.count(),
    "tbl": DdlSyncTable.objects.count(),
    "grp": ResourceGroup.objects.count(),
    "audit": WorkflowAuditSetting.objects.count(),
}
for k in BASE:
    check("S9 %s 回到基线" % k, now[k] == BASE[k], "%d vs 基线 %d" % (now[k], BASE[k]))

# ================================================================
# 汇总
# ================================================================
p("")
p("=" * 78)
p("Phase 3 演练汇总: 通过 %d / 共 %d" % (
    sum(1 for _, ok in CHECKS if ok), len(CHECKS)))
if FAILED:
    p("失败项:")
    for f in FAILED:
        p("  - %s" % f)
p("=" * 78)
print("__PHASE3_DRILL__ pass=%d fail=%d" % (
    sum(1 for _, ok in CHECKS if ok), len(FAILED)))
if FAILED:
    sys.exit(1)
