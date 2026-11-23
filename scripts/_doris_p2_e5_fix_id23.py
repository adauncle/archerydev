"""110 prod —— 修 doris_ods_hly_billing (id=23) 的简称与同步清单。

背景:
- 库对 id=23 的 target_table_prefix 配成了 'ods', 应该是 'bill'
  (生产 ods 库实测: ods_bill_* 29 张 <-> hly_billing 29 张源表, 严格 1:1)
- 简称错 -> 候选表名变成 ods_ods_<表名>_df -> 命中 0/106 -> 该库对一条都同步不了
- 清单也是被 compute_diff (不认 Doris 映射) 算坏的: 白名单 0 / 黑名单 106

动作 (产品负责人 2026-11-20 当轮批准):
- target_table_prefix: 'ods' -> 'bill'
- 重建清单: 有 Doris 对应表的 29 张 -> 白名单; 其余 77 张 -> 黑名单

只用生产代码自己的映射函数算, 不另写推导。
全程不删任何库/表, 只改库对配置 + 清单 + 审计日志。
"""
import json

from django.db import transaction

from sql.models import SqlWorkflow
from sql.extensions.ddl_sync.models import (
    DdlSyncPair, DdlSyncTable, DdlSyncHistory, DdlSyncAuditLog,
)
from sql.extensions.ddl_sync.services import sync_trigger as ST

PAIR_NAME = "doris_ods_hly_billing"
OLD_PREFIX = "ods"
NEW_PREFIX = "bill"

p = print
FAILED = []


def check(label, ok, extra=""):
    p("  %s  %s%s" % ("PASS" if ok else "FAIL", label, (" — " + extra) if extra else ""))
    if not ok:
        FAILED.append(label)
    return ok


p("=" * 78)
p("修 id=23 (doris_ods_hly_billing) 的简称与清单 —— 110 prod")
p("=" * 78)

pair = DdlSyncPair.objects.get(name=PAIR_NAME)
p()
p("[P1] 改前现状")
p("  id=%s src=%s/%s -> tgt=%s/%s  简称=%r 后缀=%r enabled=%s" % (
    pair.id, pair.source_instance_id, pair.source_db,
    pair.target_instance_id, pair.target_db,
    pair.target_table_prefix, pair.target_table_suffixes, pair.enabled))
old_white = list(pair.tables.filter(sync_type="whitelist").values_list("table_name", flat=True))
old_black = list(pair.tables.filter(sync_type="blacklist").values_list("table_name", flat=True))
p("  白名单 %d 张 / 黑名单 %d 张 / history %d 条" % (
    len(old_white), len(old_black), pair.history.count()))
check("当前简称是 %r (待修)" % OLD_PREFIX, pair.target_table_prefix == OLD_PREFIX)
check("当前白名单为 0", not old_white, "实际 %d" % len(old_white))
check("当前黑名单 106", len(old_black) == 106, "实际 %d" % len(old_black))

# --- 按正确简称算映射 (用生产代码) ---
pair.target_table_prefix = NEW_PREFIX
src_tables = ST._doris_target_candidates  # 仅确认函数在
from sql.extensions.ddl_sync.services import compute_diff as CD
all_src = CD._fetch_tables(pair.source_instance, pair.source_db)

hit_map = {}
for t in all_src:
    cands, reason = ST._doris_target_candidates(pair, t)
    if not cands:
        continue
    existing, reason = ST._doris_existing_tables(pair, cands)
    if existing:
        hit_map[t] = existing

p()
p("[P2] 按正确简称 %r 实算" % NEW_PREFIX)
p("  源库 %s 表数 = %d" % (pair.source_db, len(all_src)))
p("  命中 Doris 的源表 = %d, 未命中 = %d" % (len(hit_map), len(all_src) - len(hit_map)))

# 1:1 校验
multi = {t: f for t, f in hit_map.items() if len(f) > 1}
claimed = {}
for t, f in hit_map.items():
    for x in f:
        claimed.setdefault(x, []).append(t)
shared = {k: v for k, v in claimed.items() if len(v) > 1}
check("每张源表只对应 1 张 Doris 表 (无一对多)", not multi, "多命中 %d 条" % len(multi))
check("每张 Doris 表只被 1 张源表占用 (无多对一)", not shared, "被多张源表占用 %d 条" % len(shared))
check("命中数 = 29", len(hit_map) == 29, "实际 %d" % len(hit_map))
check("源表总数 = 106", len(all_src) == 106, "实际 %d" % len(all_src))

# 目标库 ods 里 ods_bill_* 的总数, 跟命中数对上 (说明没有漏)
all_tgt = set(CD._fetch_tables(pair.target_instance, pair.target_db))
bill_tgt = {t for t in all_tgt if t.startswith("ods_%s_" % NEW_PREFIX)}
check("ods 库里 ods_%s_* 共 29 张, 跟命中数一致" % NEW_PREFIX,
      len(bill_tgt) == len(hit_map),
      "ods_%s_*=%d, 命中=%d" % (NEW_PREFIX, len(bill_tgt), len(hit_map)))

if FAILED:
    p()
    p("!! P1/P2 未过, 终止, 未写任何数据: %s" % FAILED)
    import sys
    sys.exit(2)

# --- 写 ---
p()
p("[P3] 写入 (单事务)")
new_white = sorted(hit_map.keys())
new_black = sorted(set(all_src) - set(hit_map))

with transaction.atomic():
    pair.target_table_prefix = NEW_PREFIX
    pair.save(update_fields=["target_table_prefix", "updated_at"])

    deleted, _ = DdlSyncTable.objects.filter(pair=pair).delete()
    p("  已删除旧清单 %d 条 (覆盖模式, 与一键配一致)" % deleted)

    DdlSyncTable.objects.bulk_create(
        [DdlSyncTable(pair=pair, table_name=t, sync_type="whitelist")
         for t in new_white], batch_size=500)
    p("  白名单写入 %d 条" % len(new_white))
    DdlSyncTable.objects.bulk_create(
        [DdlSyncTable(pair=pair, table_name=t, sync_type="blacklist")
         for t in new_black], batch_size=500)
    p("  黑名单写入 %d 条" % len(new_black))

    operator = pair.created_by
    DdlSyncAuditLog.objects.create(
        pair=pair, action="edit", operator=operator,
        operator_display=operator.username,
        detail_json=json.dumps({
            "changed_fields": ["target_table_prefix", "tables"],
            "changes": {
                "target_table_prefix": {
                    "old": OLD_PREFIX, "new": NEW_PREFIX,
                },
                "tables": {
                    "old": "白名单 0 张 / 黑名单 106 张",
                    "new": "白名单 %d 张 / 黑名单 %d 张" % (
                        len(new_white), len(new_black)),
                },
            },
            "enabled": {"from": pair.enabled, "to": pair.enabled},
        }, ensure_ascii=False),
    )
    DdlSyncAuditLog.objects.create(
        pair=pair, action="bulk_import", operator=operator,
        operator_display=operator.username,
        detail_json=json.dumps({
            "sync_type": "whitelist",
            "imported_count": len(new_white),
            "skipped_count": 0,
            "duration_ms": 0,
            "tables": new_white,
            "table_names": new_white,
        }, ensure_ascii=False),
    )
    p("  审计日志已写 2 条 (edit + bulk_import)")

# --- 复核 ---
p()
p("[P4] 落库后复核")
pair.refresh_from_db()
w = list(pair.tables.filter(sync_type="whitelist").values_list("table_name", flat=True))
b = list(pair.tables.filter(sync_type="blacklist").values_list("table_name", flat=True))
p("  简称=%r  白=%d 黑=%d" % (pair.target_table_prefix, len(w), len(b)))
check("简称已改成 %r" % NEW_PREFIX, pair.target_table_prefix == NEW_PREFIX)
check("白名单 29 张", len(w) == 29, "实际 %d" % len(w))
check("黑名单 77 张", len(b) == 77, "实际 %d" % len(b))
check("白黑无重叠", not (set(w) & set(b)))
check("白+黑 = 106 (覆盖全部源表)", len(w) + len(b) == 106)
check("白名单全部在旧黑名单里 (说明是从 106 里拆出来的)", set(w) <= set(old_black))

# _should_sync 实判
sample = new_white[:5]
ok_all = all(ST._should_sync(pair, t) for t in new_white)
no_all = not any(ST._should_sync(pair, t) for t in new_black)
check("_should_sync: 29 张白名单全部放行", ok_all)
check("_should_sync: 77 张黑名单全部不放行", no_all)
for t in sample:
    p("      %-30s _should_sync=%s -> %s" % (
        t, ST._should_sync(pair, t), hit_map[t][0]))

# invoice_account 专项
check("invoice_account 在白名单里", "invoice_account" in w)
check("invoice_account 的 Doris 表 = ods_bill_invoice_account_df",
      hit_map.get("invoice_account") == ["ods_bill_invoice_account_df"],
      str(hit_map.get("invoice_account")))

# 旁路无影响
check("id=22 库对未受影响",
      DdlSyncPair.objects.get(name="doris_ods_hly_accesscard")
      .tables.filter(sync_type="whitelist").count() == 144)
check("没有生成任何镜像工单",
      SqlWorkflow.objects.filter(workflow_name__contains="[镜像]").count() == 34)
check("history 总数未变 (49)", DdlSyncHistory.objects.count() == 49,
      "实际 %d" % DdlSyncHistory.objects.count())
check("该库对 history 仍为 0", pair.history.count() == 0)

p()
p("=" * 78)
if FAILED:
    p("FIX_FAILED: %s" % FAILED)
    import sys
    sys.exit(2)
p("FIX_OK —— id=23 简称=bill, 白名单 29 / 黑名单 77")
