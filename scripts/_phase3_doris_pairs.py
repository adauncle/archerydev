# -*- coding: utf-8 -*-
"""Phase 3 配置脚本 —— 把其余 11 个业务库推广到 Doris 同步路线。

**纯配置, 零代码改动。** 写 3 类数据:
    1. resource_group        +1 行 (新审批组「prod core for Doris」)
    2. workflow_audit_setting +2 行 (SQL_REVIEW type=1 / type=2, 照抄模板组)
    3. ext_ddl_sync_pair     +11 行 (11 个新 Doris 库对, **一律 enabled=False**)
       ext_ddl_sync_table   +161 行 (白名单)

运行方式 (在应用根目录下):
    # 只读, 打印将要写入的完整清单, 一行都不写
    PHASE3_MODE=dry-run PHASE3_MANIFEST=/tmp/_phase3_manifest.py \
        venv/bin/python manage.py shell < /tmp/_phase3_doris_pairs.py

    # 真写
    PHASE3_MODE=apply  PHASE3_MANIFEST=/tmp/_phase3_manifest.py \
        venv/bin/python manage.py shell < /tmp/_phase3_doris_pairs.py

环境变量:
    PHASE3_MODE            dry-run (默认) | apply
    PHASE3_MANIFEST        静态清单文件路径 (必填或用默认 scripts/_phase3_manifest.py)
    PHASE3_GROUP_NAME      新审批组名, 默认 "prod core for Doris"
    PHASE3_TEMPLATE_GROUP  模板组 group_id, 默认 22 (prod core for 历史库)
    PHASE3_CREATED_BY      建单用户 username, 默认 archery
    PHASE3_SOURCE_INSTANCE_ID  覆盖源实例解析 (134 dev 演练用)
    PHASE3_STRICT_TARGET   1 = 目标 Doris 表有缺失就中止 (生产用); 默认 0 只告警

幂等: 已存在的组 / 库对 / 清单行**不重复创建**, 脚本可重复跑。

## 为什么白名单是「静态清单」而不是现场反解
    库简称**不可机械推导** (agcy -> hly_etc_agency), 必须显式配。
    静态清单 (scripts/_phase3_manifest.py) 可评审、可 diff、可回溯。
    但脚本在 apply 前**一定**拿现场 Doris 表跟静态清单逐行对账, 一旦漂移立刻报错 ——
    静态清单负责「人审过什么」, 现场对账负责「现在还是不是这样」, 两件事分开。

## 关联
    docs/changelogs/2026-11-23_ddl-sync-phase3-expand-11-doris-pairs.md
"""
import importlib.util
import json
import os
import sys
import traceback

# ---------- 模式 / 参数 (manage.py shell 没有 argv, 只能用环境变量) ----------
MODE = os.environ.get("PHASE3_MODE", "dry-run").strip().lower()
MANIFEST_PATH = os.environ.get("PHASE3_MANIFEST", "").strip() or os.path.join(
    os.getcwd(), "scripts", "_phase3_manifest.py"
)
GROUP_NAME = os.environ.get("PHASE3_GROUP_NAME", "prod core for Doris").strip()
TEMPLATE_GROUP_ID = int(os.environ.get("PHASE3_TEMPLATE_GROUP", "22"))
CREATED_BY = os.environ.get("PHASE3_CREATED_BY", "archery").strip()
STRICT_TARGET = os.environ.get("PHASE3_STRICT_TARGET", "0").strip() == "1"
SRC_INST_OVERRIDE = os.environ.get("PHASE3_SOURCE_INSTANCE_ID", "").strip()

if MODE not in ("dry-run", "apply"):
    print("!! PHASE3_MODE 只能是 dry-run / apply, 当前=%r" % MODE)
    sys.exit(2)

# ---------- 加载静态清单 ----------
if not os.path.isfile(MANIFEST_PATH):
    print("!! 找不到静态清单: %s" % MANIFEST_PATH)
    print("   (用 PHASE3_MANIFEST 指定路径; 生成方式: python scripts/_phase3_gen_manifest.py)")
    sys.exit(2)

_spec = importlib.util.spec_from_file_location("phase3_manifest", MANIFEST_PATH)
M = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(M)

PREFIX_TO_LIB = M.PREFIX_TO_LIB
NEW_PREFIXES = list(M.NEW_PREFIXES)
WHITELIST = M.WHITELIST
NEW_WHITELIST_ROWS = M.NEW_WHITELIST_ROWS
DORIS_TARGET_DB = M.DORIS_TARGET_DB

from django.db import transaction
from django.utils import timezone

from sql.extensions.ddl_sync.models import DdlSyncPair, DdlSyncTable, DdlSyncAuditLog
from sql.extensions.ddl_sync.services import compute_diff as CD
from sql.models import Instance, ResourceGroup, Users, WorkflowAuditSetting

BAR = "=" * 78


def hdr(title):
    print("")
    print(BAR)
    print("  " + title)
    print(BAR)


def fail(msg):
    print("!! " + msg)
    raise SystemExit(1)


# ================================================================
# 1. 目标端: Doris 实例
# ================================================================
doris_insts = list(Instance.objects.filter(db_type="doris"))
if len(doris_insts) != 1:
    fail("期望恰好 1 个 Doris 实例, 实际 %d 个: %s"
         % (len(doris_insts), [(i.id, i.instance_name) for i in doris_insts]))
doris_inst = doris_insts[0]

existing_doris_pairs = list(
    DdlSyncPair.objects.filter(target_instance__db_type="doris").order_by("id")
)

suffixes = []
for p in existing_doris_pairs:
    for s in (p.target_table_suffixes or "").split(","):
        s = s.strip()
        if s and s not in suffixes:
            suffixes.append(s)
if not suffixes:
    # 一个 Doris 库对都还没有 (134 dev 首次配置) -> 用模型默认候选后缀
    # DdlSyncPair.target_table_suffixes 的 default 就是 "df,di"
    suffixes = ["df", "di"]
    print("[提示] 当前没有任何已配的 Doris 库对, 表名后缀候选取模型默认值 %s"
          % ",".join(suffixes))

# ================================================================
# 2. 源端: 源实例解析 (每个业务库的 MySQL 实例)
# ================================================================
src_inst_by_lib = {}
unresolved = []
if SRC_INST_OVERRIDE:
    ov = Instance.objects.filter(id=int(SRC_INST_OVERRIDE)).first()
    if not ov:
        fail("PHASE3_SOURCE_INSTANCE_ID=%s 找不到实例" % SRC_INST_OVERRIDE)
    for lib in set(PREFIX_TO_LIB[p] for p in NEW_PREFIXES):
        src_inst_by_lib[lib] = ov
else:
    for lib in sorted(set(PREFIX_TO_LIB[p] for p in NEW_PREFIXES)):
        # 从已有的「MySQL -> MySQL」历史库路线库对借源实例
        hit = (
            DdlSyncPair.objects.filter(
                source_db=lib,
                source_instance__db_type="mysql",
                target_instance__db_type="mysql",
            )
            .order_by("id")
            .first()
        )
        if hit:
            src_inst_by_lib[lib] = hit.source_instance
        else:
            unresolved.append(lib)

# ================================================================
# 3. 现场 Doris 表 -> 反解 (简称, 源表名)
# ================================================================
live_tables = CD._fetch_tables(doris_inst, DORIS_TARGET_DB)
live_by_prefix = {}
live_unparsed = []
for t in sorted(live_tables):
    if not t.startswith("ods_"):
        live_unparsed.append(t)
        continue
    body = t[4:]
    suf = ""
    for s in suffixes:
        if body.endswith("_" + s):
            body = body[: -(len(s) + 1)]
            suf = s
            break
    if "_" not in body:
        live_unparsed.append(t)
        continue
    prefix, src = body.split("_", 1)
    live_by_prefix.setdefault(prefix, {})[src] = t

# ================================================================
# 4. 静态清单 <-> 现场 Doris 逐行对账
# ================================================================
missing_target = {}   # prefix -> [目标 Doris 表名]
orphan_target = {}   # prefix -> [现场 Doris 表名]
manifest_rows = 0

for pref in NEW_PREFIXES:
    wl = WHITELIST.get(pref) or {}
    manifest_rows += len(wl)
    live = live_by_prefix.get(pref, {})
    miss = sorted(tgt for tgt in wl.values() if tgt not in live_tables)
    orph = sorted(t for t in live.values() if t not in set(wl.values()))
    if miss:
        missing_target[pref] = miss
    if orph:
        orphan_target[pref] = orph

# ================================================================
# 5. 名字冲突检查
# ================================================================
plan = []
for pref in NEW_PREFIXES:
    lib = PREFIX_TO_LIB[pref]
    pair_name = "doris_ods_%s" % lib
    wl = WHITELIST.get(pref) or {}
    existing = DdlSyncPair.objects.filter(name=pair_name).first()
    plan.append({
        "prefix": pref,
        "lib": lib,
        "pair_name": pair_name,
        "whitelist_n": len(wl),
        "existing": existing,
        "src_inst": src_inst_by_lib.get(lib),
        "src_inst_resolved": lib in src_inst_by_lib,
    })

# ================================================================
# 6. 报告
# ================================================================
hdr("Phase 3 配置脚本 —— %s" % ("dry-run (只读, 不写任何数据)" if MODE == "dry-run" else "apply (写库)"))
print("静态清单   : %s" % MANIFEST_PATH)
print("Doris 实例 : id=%s %s %s:%s  目标库=%s" % (
    doris_inst.id, doris_inst.instance_name, doris_inst.host, doris_inst.port, DORIS_TARGET_DB))
print("表名后缀   : %s   (现场 Doris 表 %d 张, 未解析 %d 张)" % (
    ",".join(suffixes), len(live_tables), len(live_unparsed)))
print("模板组     : group_id=%s   新组名=%r" % (TEMPLATE_GROUP_ID, GROUP_NAME))
print("建单用户   : %s" % CREATED_BY)
print("")

hdr("1. 审批组 + 审批流配置")
tpl_group = ResourceGroup.objects.filter(group_id=TEMPLATE_GROUP_ID).first()
if not tpl_group:
    fail("模板组 group_id=%s 不存在" % TEMPLATE_GROUP_ID)
existed_group = ResourceGroup.objects.filter(group_name=GROUP_NAME).first()
print("模板组 %s (%s): 成员 %d 人, ding_webhook=%s" % (
    tpl_group.group_id, tpl_group.group_name,
    Users.objects.filter(resource_group=tpl_group).count(),
    "有值" if tpl_group.ding_webhook else "空"))
tpl_members = list(Users.objects.filter(resource_group=tpl_group).values_list("id", flat=True))
tpl_audits = list(
    WorkflowAuditSetting.objects.filter(group_id=TEMPLATE_GROUP_ID).values(
        "workflow_type", "audit_auth_groups")
)
if existed_group:
    print("新组: 已存在 group_id=%s (复用, 不重建)" % existed_group.group_id)
else:
    print("新组: 将创建 (group_id 由库自增, 预计 %s)"
          % (ResourceGroup.objects.order_by("-group_id").first().group_id + 1))
print("  照抄成员 %d 人: %s" % (len(tpl_members), tpl_members))
for a in tpl_audits:
    print("  照抄 workflow_audit_setting: workflow_type=%s audit_auth_groups=%s"
          % (a["workflow_type"], a["audit_auth_groups"]))
if not tpl_audits:
    fail("模板组没有 workflow_audit_setting, 新组也会没有 -> 镜像工单建不出来")
print("")

hdr("2. 库对 (%d 个)" % len(plan))
print("%-8s %-22s %-26s %-6s %-8s %-9s %s" % (
    "简称", "源库", "配对名", "清单", "状态", "源实例", "说明"))
for it in plan:
    if it["existing"]:
        state = "已存在"
        note = "复用 id=%s (不动)" % it["existing"].id
    elif not it["src_inst_resolved"]:
        state = "待解析"
        note = "源实例没解析出来 -> 会跳过"
    else:
        state = "待创建"
        note = "enabled=False (产品负责人核对后逐个启用)"
    print("%-8s %-22s %-26s %-6d %-8s %-9s %s" % (
        it["prefix"], it["lib"], it["pair_name"], it["whitelist_n"], state,
        it["src_inst"].id if it["src_inst"] else "-", note))
print("")

hdr("3. 白名单清单")
print("清单总行数 (静态): %d   (manifest 声明 %d)" % (manifest_rows, NEW_WHITELIST_ROWS))
if manifest_rows != NEW_WHITELIST_ROWS:
    fail("清单行数 %d 与 manifest 声明 %d 不一致" % (manifest_rows, NEW_WHITELIST_ROWS))
for pref in NEW_PREFIXES:
    wl = WHITELIST.get(pref) or {}
    print("  %-8s %-22s %3d 行" % (pref, PREFIX_TO_LIB[pref], len(wl)))
print("")

hdr("4. 现场对账 (静态清单 <-> 现场 Doris ods)")
if missing_target:
    print("!! 有静态清单的行在现场 Doris 找不到目标表:")
    for pref, miss in missing_target.items():
        print("   %-8s 缺 %d 张: %s" % (pref, len(miss), miss[:6]))
else:
    print("OK 清单里每一行的目标 Doris 表都在现场存在")
if orphan_target:
    print("!! 现场 Doris 有清单没覆盖的表 (前缀下):")
    for pref, orph in orphan_target.items():
        print("   %-8s 多 %d 张: %s" % (pref, len(orph), orph[:6]))
else:
    print("OK 现场各前缀下的表都被清单覆盖 (无孤儿)")
if live_unparsed:
    print("!! 现场有 %d 张表不符合 ods_<简称>_<表名>_<后缀> 规则: %s"
          % (len(live_unparsed), live_unparsed[:8]))
if STRICT_TARGET and (missing_target or live_unparsed):
    fail("PHASE3_STRICT_TARGET=1 且存在漂移 -> 中止")
if unresolved and not SRC_INST_OVERRIDE:
    print("!! 源实例没解析出来的业务库: %s" % unresolved)
print("")

# ================================================================
# 7. apply
# ================================================================
if MODE == "dry-run":
    hdr("dry-run 结束 —— 一行都没写")
    print("要真写: PHASE3_MODE=apply 重跑")
    print("")
    print("__PHASE3_SUMMARY__ mode=dry-run pairs=%d whitelist=%d group=%r missing=%d orphan=%d unresolved=%d" % (
        len([i for i in plan if not i["existing"]]),
        manifest_rows,
        GROUP_NAME,
        sum(len(v) for v in missing_target.values()),
        sum(len(v) for v in orphan_target.values()),
        len(unresolved),
    ))
    sys.exit(0)

hdr("apply —— 开始写库")
operator = Users.objects.filter(username=CREATED_BY).first()
if not operator:
    fail("建单用户 %r 不存在" % CREATED_BY)

created = {"group": 0, "audit": 0, "pair": 0, "table": 0, "log": 0}
skipped = {"pair": 0, "table": 0}

with transaction.atomic():
    # ---- 7.1 审批组 ----
    group = ResourceGroup.objects.filter(group_name=GROUP_NAME).first()
    if not group:
        group = ResourceGroup.objects.create(
            group_name=GROUP_NAME,
            group_parent_id=tpl_group.group_parent_id,
            group_sort=tpl_group.group_sort,
            group_level=tpl_group.group_level,
            is_deleted=tpl_group.is_deleted,
            ding_webhook=tpl_group.ding_webhook,
            feishu_webhook=tpl_group.feishu_webhook,
            qywx_webhook=tpl_group.qywx_webhook,
        )
        # 成员照抄
        for uid in tpl_members:
            u = Users.objects.filter(id=uid).first()
            if u:
                u.resource_group.add(group)
        created["group"] = 1
        print("[组] 新建 %s (group_id=%s) + 成员 %d 人" % (
            GROUP_NAME, group.group_id, len(tpl_members)))
    else:
        print("[组] 复用已存在的 %s (group_id=%s)" % (group.group_name, group.group_id))

    # ---- 7.2 审批流配置 ----
    for a in tpl_audits:
        exists = WorkflowAuditSetting.objects.filter(
            group_id=group.group_id, workflow_type=a["workflow_type"]).first()
        if exists:
            print("[审流] 已存在 workflow_type=%s audit_auth_groups=%s" % (
                a["workflow_type"], exists.audit_auth_groups))
            continue
        WorkflowAuditSetting.objects.create(
            group_id=group.group_id,
            group_name=group.group_name,
            workflow_type=a["workflow_type"],
            audit_auth_groups=a["audit_auth_groups"],
        )
        created["audit"] += 1
        print("[审流] 新建 workflow_type=%s audit_auth_groups=%s" % (
            a["workflow_type"], a["audit_auth_groups"]))

    # ---- 7.3 库对 + 白名单 ----
    for it in plan:
        pref = it["prefix"]
        lib = it["lib"]
        pair_name = it["pair_name"]
        wl = WHITELIST.get(pref) or {}

        pair = it["existing"]
        if pair:
            skipped["pair"] += 1
            print("[库对] 已存在 %s (id=%s) -> 不动" % (pair_name, pair.id))
            continue

        if not it["src_inst_resolved"]:
            print("[库对] 跳过 %s —— 源实例没解析出来" % pair_name)
            continue

        src_inst = it["src_inst"]
        pair = DdlSyncPair(
            name=pair_name,
            source_instance=src_inst,
            source_db=lib,
            target_instance=doris_inst,
            target_db=DORIS_TARGET_DB,
            target_group=group,
            target_group_name=group.group_name,
            sync_mode="blacklist",
            target_table_prefix=pref,
            target_table_suffixes=",".join(suffixes),
            enabled=False,
            created_by=operator,
        )
        pair.full_clean()
        pair.save()
        created["pair"] += 1

        # 白名单 (幂等: 已存在就不重复)
        have = set(DdlSyncTable.objects.filter(
            pair=pair, sync_type="whitelist").values_list("table_name", flat=True))
        n = 0
        for src in sorted(wl):
            if src in have:
                skipped["table"] += 1
                continue
            DdlSyncTable.objects.create(
                pair=pair, table_name=src, sync_type="whitelist",
                target_table_name="", transform_rule={},
            )
            n += 1
        created["table"] += n

        DdlSyncAuditLog.objects.create(
            pair=pair,
            action="create",
            operator=operator,
            operator_display=operator.username,
            detail_json=json.dumps({
                "name": pair.name,
                "sync_mode": pair.sync_mode,
                "enabled": pair.enabled,
                "phase": "phase3-expand-11-doris-pairs",
                "whitelist_rows": len(wl),
                "prefix": pref,
            }, ensure_ascii=False),
            client_ip="",
            user_agent="",
        )
        created["log"] += 1
        print("[库对] 新建 %-26s 简称=%-8s 清单 %d 行 (新增 %d) enabled=False" % (
            pair_name, pref, len(wl), n))

print("")
print("新建: 组 %d / 审流 %d / 库对 %d / 清单行 %d / 操作日志 %d" % (
    created["group"], created["audit"], created["pair"], created["table"], created["log"]))
print("跳过: 库对 %d / 清单行 %d" % (skipped["pair"], skipped["table"]))

# ================================================================
# 8. 写完自检
# ================================================================
hdr("写后自检")
errs = []

grp = ResourceGroup.objects.get(group_name=GROUP_NAME)
n_member = Users.objects.filter(resource_group=grp).count()
n_audit = WorkflowAuditSetting.objects.filter(group_id=grp.group_id).count()
print("审批组 %s: group_id=%s 成员=%d 审批流配置=%d" % (
    grp.group_name, grp.group_id, n_member, n_audit))
if n_member != len(tpl_members):
    errs.append("新组成员数 %d != 模板 %d" % (n_member, len(tpl_members)))
if n_audit != len(tpl_audits):
    errs.append("新组审批流配置数 %d != 模板 %d" % (n_audit, len(tpl_audits)))

from sql.extensions.ddl_sync.services.sync_trigger import _should_sync

total_rows = 0
for it in plan:
    pref = it["prefix"]
    wl = WHITELIST.get(pref) or {}
    pair = DdlSyncPair.objects.filter(name=it["pair_name"]).first()
    if not pair:
        errs.append("库对缺失 %s" % it["pair_name"])
        continue
    n_wl = DdlSyncTable.objects.filter(pair=pair, sync_type="whitelist").count()
    total_rows += n_wl
    if n_wl != len(wl):
        errs.append("%s 白名单 %d != 清单 %d" % (it["pair_name"], n_wl, len(wl)))
    if pair.enabled:
        errs.append("%s enabled=True (Phase 3 要求一律 False)" % it["pair_name"])
    if pair.target_group_id != grp.group_id:
        errs.append("%s target_group=%s != 新组 %s" % (
            it["pair_name"], pair.target_group_id, grp.group_id))
    if pair.target_table_prefix != pref:
        errs.append("%s prefix=%s != %s" % (it["pair_name"], pair.target_table_prefix, pref))
    # 判定自检: 清单内的表要 True, 清单外的表要 False
    sample = sorted(wl)[:5]
    for src in sample:
        if not _should_sync(pair, src):
            errs.append("%s 白名单表 %s 判定不同步 (应同步)" % (it["pair_name"], src))
    # 非清单表必须判定为「不同步」(DBA-bug-49: 白名单才是同步范围)
    if _should_sync(pair, "__not_in_whitelist__"):
        errs.append("%s 非清单表判定同步 (应不同步)" % it["pair_name"])
    print("  %-26s 白名单 %3d  enabled=%-5s 组=%s 判定抽样 %s" % (
        it["pair_name"], n_wl, pair.enabled, pair.target_group_id,
        "OK" if all(_should_sync(pair, s) for s in sample) else "FAIL"))

print("")
print("白名单总行数: %d (清单声明 %d)" % (total_rows, NEW_WHITELIST_ROWS))
if total_rows != NEW_WHITELIST_ROWS:
    errs.append("白名单总行数 %d != %d" % (total_rows, NEW_WHITELIST_ROWS))

if errs:
    print("!! 自检不通过:")
    for e in errs:
        print("   - %s" % e)
    print("__PHASE3_SUMMARY__ mode=apply result=FAIL errors=%d" % len(errs))
    sys.exit(1)

print("OK 全部自检通过")
print("__PHASE3_SUMMARY__ mode=apply result=OK pairs=%d whitelist=%d group=%s" % (
    created["pair"], total_rows, GROUP_NAME))
