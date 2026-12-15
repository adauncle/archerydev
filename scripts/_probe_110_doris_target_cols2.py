# -*- coding: utf-8 -*-
"""110 prod: 只读核对源表 / 目标表列, 以及相关同步历史 (零写库)。"""
from sql.extensions.ddl_sync.models import DdlSyncHistory, DdlSyncPair
from sql.extensions.ddl_sync.services.sync_trigger import (
    _doris_table_columns,
    _source_table_columns,
)

PAIRS = {
    22: ("ods_accard_enterprise_price_discount_item_df", "enterprise_price_discount_item"),
    22: ("ods_accard_pricing_price_discount_item_df", "pricing_price_discount_item"),
}
TARGETS = {
    "ods_accard_enterprise_price_discount_item_df": ("enterprise_price_discount_item",),
    "ods_accard_pricing_price_discount_item_df": ("pricing_price_discount_item",),
}

pair = DdlSyncPair.objects.get(id=22)
print("### pair 22: src_inst=%s src_db=%s tgt_inst=%s tgt_db=%s prefix=%s suffix=%s"
      % (pair.source_instance_id, pair.source_db, pair.target_instance_id,
         pair.target_db, pair.target_table_prefix, pair.target_table_suffixes))

for target, (src_table,) in TARGETS.items():
    print("=========== 目标表 %s (源表 %s) ===========" % (target, src_table))
    cols = _doris_table_columns(pair, target)
    if cols is None:
        print("### 查不到")
        continue
    print("### 列(%d): %s" % (len(cols), ", ".join(cols.keys())))
    for name in ("pay_mode", "service_strategy_id", "equity_servicefee_id",
                 "service_fee_discount"):
        print("###   %-24s -> %s" % (name, "存在" if name in cols else "**不存在**"))
    print("=========== 源表 %s ===========" % src_table)
    scols = _source_table_columns(pair, src_table)
    if scols is None:
        print("### 查不到")
        continue
    print("### 列(%d): %s" % (len(scols), ", ".join(scols.keys())))
    for name in ("pay_mode", "service_strategy_id", "equity_servicefee_id",
                 "service_fee_discount"):
        print("###   %-24s -> %s" % (name, "存在" if name in scols else "**不存在**"))

print("=========== DdlSyncHistory: 两张源表的全部记录 ===========")
for h in DdlSyncHistory.objects.filter(
        table_name__in=["enterprise_price_discount_item",
                        "pricing_price_discount_item"]).order_by("id"):
    print("--- id=%s src=%s tgt=%s table=%s status=%s created=%s"
          % (h.id, getattr(h, "source_workflow_id", "?"),
             getattr(h, "target_workflow_id", "?"), h.table_name,
             getattr(h, "sync_status", "?"), h.created_at))
    print("    ddl = %s" % str(h.ddl_text or "")[:200].replace("\n", " "))
    print("    xddl= %s" % str(getattr(h, "transformed_ddl_text", "") or "")[:200].replace("\n", " "))
    print("    msg = %s" % str(getattr(h, "error_message", "") or "")[:300].replace("\n", " "))
