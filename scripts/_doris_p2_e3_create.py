"""Phase 2-E3 —— 110 prod 建 Doris 试点库对 `doris_ods_hly_accesscard`。

跑法 (110 prod):
    cd /dbdata/archery_v114_c9236a0 && cat /tmp/_doris_p2_e3_create.py \
        | PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell

三段式:
  P1 只读: dump 19 个现有库对基线 -> 读白名单 -> 校验源表存在 -> **用生产代码本身**
           (_doris_target_candidates / _doris_existing_tables) 算 Doris 目标表命中率
           任何一项不达标 -> 直接 exit, 一行都不写
  P2 写:   一个事务里建库对 + 144 条白名单 + 操作审计日志
  P3 只读: 拿 P1 的基线逐字段比对 19 个库对, 确认一个字节都没被碰

重要口径:
  - 目标表命中率校验**直接调用线上 sync_trigger 的函数**, 不另写推导逻辑,
    保证「校验用的规则」和「真正执行时用的规则」是同一份代码。
  - 全程不删任何东西 (生产红线: 不删库表)。
"""
import io
import json
import sys

from django.db import transaction

from sql.models import Instance, ResourceGroup, Users
from sql.extensions.ddl_sync.models import (
    DdlSyncPair, DdlSyncTable, DdlSyncHistory, DdlSyncAuditLog,
)
from sql.extensions.ddl_sync.services import sync_trigger as ST

WHITELIST_FILE = "/tmp/_doris_accard_whitelist.txt"
PAIR_NAME = "doris_ods_hly_accesscard"
SRC_INST_ID = 5
DORIS_INST_ID = 39
SRC_DB = "hly_accesscard"
DORIS_DB = "ods"
GROUP_ID = 22
PREFIX = "accard"
SUFFIXES = "df,di"
OPERATOR_USERNAME = "mkq"   # 与生产现有 19 个库对同一个创建人

FAILED = []


def p(s=""):
    print(s)


def check(label, ok, extra=""):
    p("  %s  %s%s" % ("PASS" if ok else "FAIL", label, (" — " + extra) if extra else ""))
    if not ok:
        FAILED.append(label)
    return ok


def dump_pairs():
    out = {}
    for pr in DdlSyncPair.objects.all().order_by("id"):
        out[str(pr.id)] = {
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
            "created_by": pr.created_by.username if pr.created_by_id else None,
        }
    return out


p("=" * 78)
p("Phase 2-E3 建 Doris 试点库对 —— 110 prod")
p("=" * 78)

# ============================================================
# P1 只读校验
# ============================================================
p()
p("[P1] 只读校验 (任何一项不过, 一行都不写)")

baseline_pairs = dump_pairs()
baseline_tables = DdlSyncTable.objects.count()
baseline_history = DdlSyncHistory.objects.count()
p("  基线: 库对 %d 条 / 表清单 %d 条 / history %d 条" % (
    len(baseline_pairs), baseline_tables, baseline_history))

check("现有库对数 = 19", len(baseline_pairs) == 19, "实际 %d" % len(baseline_pairs))
check("现有库对全是 MySQL 目标",
      all(pr.target_instance.db_type == "mysql"
          for pr in DdlSyncPair.objects.all()),
      "%d 个 Doris 目标" % sum(
          1 for pr in DdlSyncPair.objects.all() if pr.target_instance.db_type == "doris"))
check("目标配对名未被占用", not DdlSyncPair.objects.filter(name=PAIR_NAME).exists())

# --- 白名单文件 ---
try:
    with io.open(WHITELIST_FILE, encoding="utf-8") as f:
        raw_lines = f.read().splitlines()
    wl = [ln.strip() for ln in raw_lines if ln.strip()]
except Exception as exc:  # noqa: BLE001
    wl = []
    p("  !! 读白名单失败: %s" % exc)

check("白名单文件可读", bool(wl))
check("白名单条数 = 144", len(wl) == 144, "实际 %d" % len(wl))
check("白名单无重复", len(set(wl)) == len(wl),
      "去重后 %d" % len(set(wl)))
check("白名单表名合法 (无空格/点/反引号)",
      all(" " not in t and "." not in t and "`" not in t for t in wl))
if FAILED:
    p()
    p("!! P1 未过, 终止, 未写任何数据: %s" % FAILED)
    sys.exit(2)

# --- 源库表是否真的存在 ---
src_inst = Instance.objects.get(pk=SRC_INST_ID)
su, sp = src_inst.get_username_password()
import pymysql
src_conn = pymysql.connect(
    host=src_inst.host, port=src_inst.port, user=su, password=sp,
    database=SRC_DB, connect_timeout=10, autocommit=True, charset="utf8mb4",
)
with src_conn.cursor() as cur:
    ph = ", ".join(["%s"] * len(wl))
    cur.execute(
        "SELECT TABLE_NAME FROM information_schema.TABLES "
        "WHERE TABLE_SCHEMA=%%s AND TABLE_TYPE='BASE TABLE' "
        "AND TABLE_NAME IN (%s)" % ph,
        [SRC_DB] + wl,
    )
    src_found = {r[0] for r in cur.fetchall()}
src_conn.close()
src_missing = [t for t in wl if t not in src_found]
p("  源库 %s@%s 命中源表 %d/%d" % (SRC_DB, src_inst.host, len(src_found), len(wl)))
if src_missing:
    p("     源库缺失 %d 张: %s" % (len(src_missing), src_missing[:10]))
check("白名单表在源库全部存在", not src_missing,
      "缺 %d 张" % len(src_missing))

# --- ★ 用生产代码本身算 Doris 目标表命中率 ---
group = ResourceGroup.objects.get(group_id=GROUP_ID)
operator = Users.objects.get(username=OPERATOR_USERNAME)
probe_pair = DdlSyncPair(
    name=PAIR_NAME,
    source_instance=src_inst, source_db=SRC_DB,
    target_instance=Instance.objects.get(pk=DORIS_INST_ID), target_db=DORIS_DB,
    target_group=group, target_group_name=group.group_name,
    sync_mode="blacklist", enabled=True, created_by=operator,
    target_table_prefix=PREFIX, target_table_suffixes=SUFFIXES,
)

hit = 0
hit_map = {}
multi = []
miss = []
for t in wl:
    cands, reason = ST._doris_target_candidates(probe_pair, t)
    if not cands:
        miss.append((t, reason))
        continue
    existing, reason = ST._doris_existing_tables(probe_pair, cands)
    if existing:
        hit += 1
        hit_map[t] = existing
        if len(existing) > 1:
            multi.append((t, existing))
    else:
        miss.append((t, reason or "目标表不存在"))

p("  Doris 目标表命中 %d/%d (用线上 sync_trigger 的函数算的)" % (hit, len(wl)))
if multi:
    p("     多命中 (源表->多张 Doris 表): %s" % multi[:5])
if miss:
    p("     未命中 前 10 条: %s" % miss[:10])
check("Doris 目标表命中率 = 144/144", hit == len(wl), "实际 %d" % hit)
check("无一对多 (每张源表只对应 1 张 Doris 表)", not multi, "多命中 %d 条" % len(multi))

# --- 验证 migration 0006 带来的新校验在生产上真生效 ---
# 0006 把唯一键从 (source_instance, source_db) 改到 name, 并给模型加了 clean()
# 这里真跑一遍新校验: full_clean() 必须通过; 换名重复建同一对源+目标必须被 clean() 拦
from django.core.exceptions import ValidationError
try:
    probe_pair.full_clean()
    fc_ok, fc_msg = True, ""
except Exception as exc:  # noqa: BLE001
    fc_ok, fc_msg = False, str(exc)[:200]
check("新库对 full_clean() 通过 (name 唯一约束生效且无冲突)", fc_ok, fc_msg)
# 注: 「同一对源+目标换个名字建库对 -> 被 clean() 拦下」这条必须等库对建出来之后
# 才测得出 (建之前根本不存在重复), 放在 P3 里验。

if FAILED:
    p()
    p("!! P1 未过, 终止, 未写任何数据: %s" % FAILED)
    sys.exit(2)

p("  P1 全部通过, 进入 P2 写入")

# ============================================================
# P2 写入
# ============================================================
p()
p("[P2] 写入 (单事务)")

with transaction.atomic():
    pair = DdlSyncPair.objects.create(
        name=PAIR_NAME,
        source_instance=src_inst,
        source_db=SRC_DB,
        target_instance=Instance.objects.get(pk=DORIS_INST_ID),
        target_db=DORIS_DB,
        target_group=group,
        target_group_name=group.group_name,
        sync_mode="blacklist",
        enabled=True,
        created_by=operator,
        target_table_prefix=PREFIX,
        target_table_suffixes=SUFFIXES,
    )
    p("  库对已建: id=%s name=%s" % (pair.id, pair.name))

    # 表级覆盖留空 —— 走 ods_<简称>_<表名>_<后缀> 规则 (命中率已验证 144/144)
    DdlSyncTable.objects.bulk_create([
        DdlSyncTable(pair=pair, table_name=t, sync_type="whitelist")
        for t in wl
    ])
    p("  白名单表清单已写入: %d 条" % DdlSyncTable.objects.filter(pair=pair).count())

    # 操作审计日志 (跟 views 的 _write_audit_log 同 shape)
    DdlSyncAuditLog.objects.create(
        pair=pair,
        action="create",
        operator=operator,
        operator_display=operator.username,
        detail_json=json.dumps(
            {"name": pair.name, "sync_mode": pair.sync_mode, "enabled": pair.enabled},
            ensure_ascii=False,
        ),
    )
    DdlSyncAuditLog.objects.create(
        pair=pair,
        action="bulk_import",
        operator=operator,
        operator_display=operator.username,
        detail_json=json.dumps(
            {"sync_type": "whitelist", "count": len(wl), "tables": wl},
            ensure_ascii=False,
        ),
    )
    p("  操作审计日志已写: 2 条 (create + bulk_import)")

p()
p("[P3] 落库后只读复核")

# --- 19 个现有库对逐字段比对 ---
after_pairs = dump_pairs()
old_ids = set(baseline_pairs)
new_ids = set(after_pairs) - old_ids
changed = []
for pid, snap in baseline_pairs.items():
    now = after_pairs.get(pid)
    if now is None:
        changed.append((pid, "库对消失!"))
        continue
    for k, v in snap.items():
        if now.get(k) != v:
            changed.append((pid, "%s: %r -> %r" % (k, v, now.get(k))))
check("现有 19 个库对逐字段全部未变", not changed,
      ("变更 %d 处: %s" % (len(changed), changed[:3])) if changed else "")
check("只新增了 1 个库对", len(new_ids) == 1, "新增 %d 个" % len(new_ids))
check("新增库对就是试点库对",
      len(new_ids) == 1 and
      after_pairs[list(new_ids)[0]]["name"] == PAIR_NAME)

# --- 新库对字段复核 ---
new_pair = DdlSyncPair.objects.get(name=PAIR_NAME)
p("  新库对: id=%s name=%r src=%s/%s -> tgt=%s/%s grp=%s(%s) mode=%s enabled=%s prefix=%r suffixes=%r created_by=%s" % (
    new_pair.id, new_pair.name,
    new_pair.source_instance_id, new_pair.source_db,
    new_pair.target_instance_id, new_pair.target_db,
    new_pair.target_group_id, new_pair.target_group_name,
    new_pair.sync_mode, new_pair.enabled,
    new_pair.target_table_prefix, new_pair.target_table_suffixes,
    new_pair.created_by.username))
check("库对名正确", new_pair.name == PAIR_NAME)
check("源 = 实例5 / hly_accesscard",
      new_pair.source_instance_id == SRC_INST_ID and new_pair.source_db == SRC_DB)
check("目标 = 实例39 / ods",
      new_pair.target_instance_id == DORIS_INST_ID and new_pair.target_db == DORIS_DB)
check("目标实例 db_type = doris", new_pair.target_instance.db_type == "doris")
check("审批组 = 22 「prod core for 历史库」",
      new_pair.target_group_id == GROUP_ID and new_pair.target_group.group_name == "prod core for 历史库")
check("Doris 库简称 = accard", new_pair.target_table_prefix == PREFIX)
check("Doris 后缀 = df,di", new_pair.target_table_suffixes == SUFFIXES)
check("已启用 (enabled=True)", new_pair.enabled is True)
check("白名单 144 条且全为 whitelist",
      new_pair.tables.filter(sync_type="whitelist").count() == 144,
      "实际 %d" % new_pair.tables.filter(sync_type="whitelist").count())
check("黑名单 0 条", new_pair.tables.filter(sync_type="blacklist").count() == 0)
check("表清单无重复", new_pair.tables.values("table_name").distinct().count() == 144)
check("表清单与白名单文件完全一致",
      sorted(new_pair.tables.values_list("table_name", flat=True)) == sorted(wl))
check("新库对 history 数为 0 (还没跑过)",
      new_pair.history.count() == 0)
check("全局表清单 = 1416 + 144 = 1560",
      DdlSyncTable.objects.count() == baseline_tables + 144,
      "实际 %d" % DdlSyncTable.objects.count())
check("全局 history 数未变 (49)",
      DdlSyncHistory.objects.count() == baseline_history,
      "实际 %d" % DdlSyncHistory.objects.count())
check("审计日志 2 条",
      DdlSyncAuditLog.objects.filter(pair=new_pair).count() == 2)

# --- migration 0006 的 clean() 重复拦截: 现在库对已存在, 才测得出来 ---
dup_probe = DdlSyncPair(
    name=PAIR_NAME + "_dup_probe",   # 名字不同 -> 唯一键 name 拦不住
    source_instance=src_inst, source_db=SRC_DB,
    target_instance=Instance.objects.get(pk=DORIS_INST_ID), target_db=DORIS_DB,
    target_group=group, target_group_name=group.group_name,
    sync_mode="blacklist", enabled=True, created_by=operator,
    target_table_prefix=PREFIX, target_table_suffixes=SUFFIXES,
)
dup_blocked = False
dup_msg = ""
try:
    dup_probe.full_clean()
except ValidationError as exc:
    dup_blocked = True
    dup_msg = " / ".join(str(e) for e in exc.messages)[:250]
except Exception as exc:  # noqa: BLE001
    dup_msg = "非 ValidationError: %s" % str(exc)[:250]
check("同一对源+目标换个名字建库对 -> 被 clean() 拦下", dup_blocked, dup_msg)
check("拦下时的提示里带已有配对名",
      dup_blocked and PAIR_NAME in dup_msg, dup_msg)
check("clean() 拦截后库里没有多出库对",
      DdlSyncPair.objects.filter(name=PAIR_NAME + "_dup_probe").count() == 0)

# --- 走一遍真实判定逻辑: _should_sync ---
should = [t for t in wl if ST._should_sync(new_pair, t)]
should_not = [t for t in wl if not ST._should_sync(new_pair, t)]
check("_should_sync 对 144 张白名单全部放行",
      len(should) == 144 and not should_not,
      "放行 %d / 不放行 %d" % (len(should), len(should_not)))
# 清单外的表必须不放行
check("清单外的表不放行 (黑名单优先/白名单为准)",
      not ST._should_sync(new_pair, "accesscard_not_in_whitelist_xyz"))

# --- 没有生成任何工单 ---
from sql.models import SqlWorkflow
check("没有新增镜像工单",
      SqlWorkflow.objects.filter(workflow_name__contains=PAIR_NAME).count() == 0)

p()
p("=" * 78)
if FAILED:
    p("E3_CREATE_FAILED: %s" % FAILED)
    sys.exit(2)
p("E3_CREATE_OK —— 库对 id=%s 已建, 白名单 144 条, enabled=True" % new_pair.id)
