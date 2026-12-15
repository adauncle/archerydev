# -*- coding: utf-8 -*-
"""110 prod: 只读查 Doris 目标表的列 (零写库, 纯 SHOW COLUMNS)。

用途: 评估「AFTER 引用的列在目标表不存在」这条检测在生产上的现实价值。
"""
from sql.extensions.ddl_sync.models import DdlSyncPair
from sql.extensions.ddl_sync.services.sync_trigger import _doris_table_columns

TARGET = "ods_accard_enterprise_price_discount_item_df"

for pair in DdlSyncPair.objects.filter(source_db__icontains="hly_accesscard"):
    print("=========== pair id=%s src_inst=%s src_db=%s tgt_inst=%s tgt_db=%s prefix=%s"
          % (pair.id, pair.source_instance_id, pair.source_db,
             pair.target_instance_id, pair.target_db,
             getattr(pair, "target_table_prefix", "")))
    cols = _doris_table_columns(pair, TARGET)
    if cols is None:
        print("### 查不到目标表列 (连不上/表不存在)")
        continue
    print("### 目标表列数 = %d" % len(cols))
    print("### 列顺序: %s" % ", ".join(cols.keys()))
    for name in ("pay_mode", "service_strategy_id", "equity_servicefee_id",
                 "service_fee_discount"):
        print("###   %-24s -> %s" % (name, "存在" if name in cols else "**不存在**"))
    for name in ("service_strategy_id", "equity_servicefee_id", "service_fee_discount"):
        if name in cols:
            print("###   %s 定义: %s" % (name, cols[name]))
