"""Phase 2-E3 —— 110 prod Doris 试点库对上线前的**只读**前置核查。

跑法 (110 prod):
    cd /dbdata/archery_v114_c9236a0 && cat /tmp/_doris_p2_e3_preflight.py \
        | PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell

只读: 本脚本不写库、不改配置、不重启服务。只出事实。

输出:
  - 现状基线 (19 个库对逐字段 + 表清单条数 + history 条数), 供上线后逐字段比对
  - 实例 5 / 39 事实
  - 资源组 22 事实 + 实例 39 是否在该组
  - 组 22 的 SQL_REVIEW 审流配置 (镜像工单要靠它)
  - migration 状态
"""
import json

from django.db.migrations.recorder import MigrationRecorder

from sql.models import Instance, ResourceGroup, Users
from sql.extensions.ddl_sync.models import DdlSyncPair, DdlSyncTable, DdlSyncHistory

try:
    from sql.models import WorkflowAuditSetting
except Exception:  # noqa: BLE001
    WorkflowAuditSetting = None

SRC_INST = 5
DORIS_INST = 39
GROUP_PK = 22
PAIR_NAME = "doris_ods_hly_accesscard"

out = {}


def p(s=""):
    print(s)


p("=" * 78)
p("Phase 2-E3 前置核查 —— 110 prod (只读)")
p("=" * 78)

# ---------------------------------------------------------------
# A. 实例
# ---------------------------------------------------------------
p()
p("[A] 实例事实")
insts = {}
for iid in (SRC_INST, DORIS_INST):
    try:
        ins = Instance.objects.get(pk=iid)
    except Exception as exc:  # noqa: BLE001
        p("  inst=%s 取不到: %s" % (iid, exc))
        continue
    insts[iid] = ins
    p("  inst=%s name=%r db_type=%r host=%s port=%s" % (
        ins.pk, ins.instance_name, ins.db_type, ins.host, ins.port))
    p("        所属资源组 group_id=%s" % sorted(
        g.group_id for g in ins.resource_group.all()))
out["instances"] = {
    str(k): {
        "pk": v.pk, "instance_name": v.instance_name, "db_type": v.db_type,
        "host": v.host, "port": v.port,
        "groups": sorted(g.group_id for g in v.resource_group.all()),
    } for k, v in insts.items()
}

# ---------------------------------------------------------------
# B. 资源组 22
# ---------------------------------------------------------------
p()
p("[B] 资源组事实")
try:
    grp = ResourceGroup.objects.get(pk=GROUP_PK)
    p("  group pk=%s group_id=%s name=%r is_deleted=%s" % (
        grp.pk, grp.group_id, grp.group_name, getattr(grp, "is_deleted", "?")))
    p("        关联实例 pk = %s" % sorted(
        i.pk for i in grp.instance_set.all()))
    p("        关联实例名 = %s" % sorted(
        i.instance_name for i in grp.instance_set.all()))
    out["group"] = {
        "pk": grp.pk, "group_id": grp.group_id, "group_name": grp.group_name,
        "instance_pks": sorted(i.pk for i in grp.instance_set.all()),
        "doris_inst_in_group": DORIS_INST in [i.pk for i in grp.instance_set.all()],
    }
except Exception as exc:  # noqa: BLE001
    p("  !! 资源组取不到: %s" % exc)
    out["group"] = {"error": str(exc)}

# ---------------------------------------------------------------
# C. 组 22 的 SQL_REVIEW 审流配置 (镜像工单靠它)
# ---------------------------------------------------------------
p()
p("[C] 组 22 的 WorkflowAuditSetting")
if WorkflowAuditSetting is None:
    p("  !! 找不到 WorkflowAuditSetting 模型")
    out["audit_setting"] = {"error": "model not importable"}
else:
    rows = list(WorkflowAuditSetting.objects.filter(group_id=GROUP_PK))
    if not rows:
        p("  !! 组 22 没有任何审流配置 —— 镜像工单会 fallback 留空 audit_auth_groups")
    for r in rows:
        p("  workflow_type=%r (%s) audit_auth_groups=%r" % (
            r.workflow_type,
            WorkflowAuditSetting._meta.get_field("workflow_type")
            .choices[int(r.workflow_type) - 1][1]
            if r.workflow_type in dict(
                WorkflowAuditSetting._meta.get_field("workflow_type").choices)
            else "?",
            r.audit_auth_groups))
    out["audit_setting"] = [
        {
            "workflow_type": r.workflow_type,
            "audit_auth_groups": r.audit_auth_groups,
        } for r in rows
    ]

# ---------------------------------------------------------------
# D. 库对现状基线 (逐字段)
# ---------------------------------------------------------------
p()
p("[D] DdlSyncPair 现状基线")
pairs = list(DdlSyncPair.objects.all().order_by("id"))
p("  库对总数 = %d" % len(pairs))
baseline = []
for pr in pairs:
    snap = {
        "id": pr.id,
        "name": pr.name,
        "source_instance_id": pr.source_instance_id,
        "source_db": pr.source_db,
        "target_instance_id": pr.target_instance_id,
        "target_db": pr.target_db,
        "target_group_id": pr.target_group_id,
        "target_group_name": pr.target_group_name,
        "sync_mode": pr.sync_mode,
        "enabled": pr.enabled,
        "target_table_prefix": pr.target_table_prefix,
        "target_table_suffixes": pr.target_table_suffixes,
        "tables": pr.tables.count(),
        "history": pr.history.count(),
    }
    baseline.append(snap)
    p("  id=%-3s name=%-28s src=%s/%s -> tgt=%s/%s grp=%s mode=%s en=%s prefix=%r tables=%s hist=%s" % (
        snap["id"], snap["name"], snap["source_instance_id"], snap["source_db"],
        snap["target_instance_id"], snap["target_db"], snap["target_group_id"],
        snap["sync_mode"], snap["enabled"], snap["target_table_prefix"],
        snap["tables"], snap["history"]))
out["pairs_baseline"] = baseline
out["pair_count"] = len(pairs)

# 目标实例 db_type 汇总 —— 确认现在有没有 Doris 路线
tgt_types = {}
for pr in pairs:
    t = pr.target_instance.db_type
    tgt_types.setdefault(t, []).append(pr.id)
p()
p("  按目标实例 db_type 汇总: %s" % {k: len(v) for k, v in tgt_types.items()})
out["pairs_by_target_dbtype"] = {k: len(v) for k, v in tgt_types.items()}

# ---------------------------------------------------------------
# E. 目标配对名是否已被占用
# ---------------------------------------------------------------
p()
p("[E] 目标配对名占用检查")
ex = DdlSyncPair.objects.filter(name=PAIR_NAME).count()
p("  DdlSyncPair name=%r 已有条数 = %d (期望 0)" % (PAIR_NAME, ex))
out["pair_name_exists"] = ex
# 「源+目标全同」也要查 (clean() 语义)
same = DdlSyncPair.objects.filter(
    source_instance_id=SRC_INST, source_db="hly_accesscard",
    target_instance_id=DORIS_INST, target_db="ods",
).count()
p("  「源5/hly_accesscard -> 目标39/ods」已有条数 = %d (期望 0)" % same)
out["same_source_target"] = same

# ---------------------------------------------------------------
# F. 表清单 / history 总量
# ---------------------------------------------------------------
p()
p("[F] 表清单与历史总量")
tc = DdlSyncTable.objects.count()
hc = DdlSyncHistory.objects.count()
p("  DdlSyncTable  总数 = %d" % tc)
p("  DdlSyncHistory 总数 = %d" % hc)
out["table_count"] = tc
out["history_count"] = hc

# ---------------------------------------------------------------
# G. 用户 (建库对要用 created_by, PROTECT)
# ---------------------------------------------------------------
p()
p("[G] 用户 (created_by 候选)")
users = list(Users.objects.all().order_by("id")[:20])
for u in users:
    p("  id=%s username=%r display=%r is_active=%s" % (
        u.id, u.username, getattr(u, "display", ""), u.is_active))
out["users"] = [
    {"id": u.id, "username": u.username, "display": getattr(u, "display", "")}
    for u in users
]
# 现有库对的创建人是谁 —— 沿用同一个
if pairs:
    p("  现有库对 id=1 的 created_by = %r" % (
        DdlSyncPair.objects.get(pk=pairs[0].id).created_by.username,))
    out["existing_created_by"] = DdlSyncPair.objects.get(pk=pairs[0].id).created_by.username

# ---------------------------------------------------------------
# H. migration 状态
# ---------------------------------------------------------------
p()
p("[H] ddl_sync migration 状态")
rec = MigrationRecorder.Migration.objects.filter(app="ddl_sync").order_by("id")
for m in rec:
    p("  %-12s %s" % (m.name, "applied" if m.applied else "PENDING"))
out["migrations"] = [{"name": m.name, "applied": m.applied} for m in rec]

# ---------------------------------------------------------------
# I. 结论
# ---------------------------------------------------------------
p()
p("=" * 78)
checks = [
    ("源实例 5 存在且 db_type=mysql",
     insts.get(SRC_INST) is not None and insts[SRC_INST].db_type == "mysql"),
    ("Doris 实例 39 存在且 db_type=doris",
     insts.get(DORIS_INST) is not None and insts[DORIS_INST].db_type == "doris"),
    ("实例 39 已加入资源组 22", bool(out.get("group", {}).get("doris_inst_in_group"))),
    ("组 22 有 SQL_REVIEW 审流配置",
     any(r["workflow_type"] == 2 for r in out.get("audit_setting", []))),
    ("目标配对名未被占用", ex == 0),
    ("「源+目标全同」无重复", same == 0),
    ("当前 0 个 Doris 目标库对",
     out["pairs_by_target_dbtype"].get("doris", 0) == 0),
    ("migration 0005 已应用",
     any(m["name"].startswith("0005") and m["applied"] for m in out["migrations"])),
    ("migration 0006 尚未应用 (待本次应用)",
     not any(m["name"].startswith("0006") and m["applied"] for m in out["migrations"])),
]
for label, ok in checks:
    p("  %s  %s" % ("PASS" if ok else "FAIL", label))
p()
p("PREFLIGHT_DONE")
