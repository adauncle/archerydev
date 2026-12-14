# -*- coding: utf-8 -*-
"""110 prod 只读探查: Doris 路线的库对配置 + 目标表映射 + 两侧列定义 (不写任何东西)。

用法: python scripts/_probe_run.py 110 scripts/_probe_prod_doris_pairs_110.py 400
"""
from sql.models import Instance
from sql.extensions.ddl_sync.models import DdlSyncPair, DdlSyncTable
from sql.extensions.ddl_sync.services import sync_trigger as st

print("### ==== Doris 路线库对 ====")
pairs = list(DdlSyncPair.objects.filter(enabled=True).select_related(
    "source_instance", "target_instance"))
doris_pairs = []
for p in pairs:
    is_doris = st._is_doris_pair(p)
    print("### pair id=%s name=%r src=%s@%s db=%s -> tgt=%s@%s db=%s prefix=%r sfx=%r group=%s%s" % (
        p.id, p.name,
        p.source_instance.instance_name, p.source_instance.host, p.source_db,
        p.target_instance.instance_name, p.target_instance.host, p.target_db,
        p.target_table_prefix, p.target_table_suffixes,
        p.target_group_id,
        "  [DORIS]" if is_doris else "",
    ))
    if is_doris:
        doris_pairs.append(p)

print("### ==== Doris 库对的白名单表 (前 20) ====")
for p in doris_pairs:
    tbs = list(DdlSyncTable.objects.filter(pair=p).values_list(
        "table_name", "sync_type", "target_table_name")[:20])
    print("### pair %s (%s) 白名单 %d 条:" % (p.id, p.name, len(tbs)))
    for t in tbs:
        print("###    %s" % (t,))

print("### ==== 目标表候选是否真实存在 (只读) ====")
for p in doris_pairs:
    cands, reason = st._doris_target_candidates(p, "agency_commission_detail_new")
    print("### pair %s 候选: %s (%s)" % (p.id, cands, reason))
    if cands:
        existing, reason2 = st._doris_existing_tables(p, cands)
        print("###   真实存在: %s (%s)" % (existing, reason2))
        for t in existing:
            meta = st._doris_table_columns(p, t)
            if meta and "settle_status" in meta:
                print("###   Doris %s.settle_status = %s" % (t, meta["settle_status"]))

print("### ==== 源库当前列定义 (只读, 判定基准) ====")
for p in doris_pairs:
    cols = st._source_table_columns(p, "agency_commission_detail_new")
    if cols is None:
        print("### pair %s 源库查不动" % p.id)
    elif not cols:
        print("### pair %s 源表 %s 查不到" % (p.id, p.source_db))
    else:
        print("### pair %s 源表 %s 列数=%d settle_status=%s" % (
            p.id, p.source_db, len(cols), cols.get("settle_status")))
