# -*- coding: utf-8 -*-
"""110 prod: 逐列比对源表 vs Doris 目标表 (只读, 零写库)。"""
from sql.extensions.ddl_sync.models import DdlSyncPair
from sql.extensions.ddl_sync.services.sync_trigger import (
    _doris_table_columns,
    _source_table_columns,
)

PAIRS = [
    ("enterprise_price_discount_item", "ods_accard_enterprise_price_discount_item_df"),
    ("pricing_price_discount_item", "ods_accard_pricing_price_discount_item_df"),
]

pair = DdlSyncPair.objects.get(id=22)
for src_table, target in PAIRS:
    print("=========== %s -> %s ===========" % (src_table, target))
    scols = _source_table_columns(pair, src_table) or {}
    tcols = _doris_table_columns(pair, target) or {}
    snames = list(scols.keys())
    tnames = list(tcols.keys())
    print("### 列顺序一致: %s" % (snames == tnames))
    if snames != tnames:
        print("###   源: %s" % ", ".join(snames))
        print("###   目标: %s" % ", ".join(tnames))
    for name in snames:
        s = scols[name]
        t = tcols.get(name)
        stype = (s.get("type") or "").lower()
        ttype = (t or {}).get("type", "").lower() if t else "**缺列**"
        scom = s.get("comment") or ""
        tcom = (t or {}).get("comment") if t else None
        flag = "" if (stype == ttype and scom == (tcom or "")) else "  <<< 不一致"
        if flag:
            print("### %-30s 源[%s] %r" % (name, stype, scom))
            print("### %-30s 目标[%s] %r%s" % ("", ttype, tcom, flag))
    print("### 不一致的列数: %d" % sum(
        1 for name in snames
        if name not in tcols
        or (scols[name].get("type") or "").lower() != (tcols[name].get("type") or "").lower()
        or (scols[name].get("comment") or "") != (tcols[name].get("comment") or "")
    ))
