# -*- coding: utf-8 -*-
"""110 prod: 幂等处理发布前的只读干跑 (零写库)。

用**生产原语句** + **真实 Doris 目标表结构**过 110 prod 上的翻译层:
1. 目标表已有那三列 -> 幂等跳过, 不生成任何 Doris 变更 (重新触发同步的空跑)
2. 目标表没有的列   -> 照旧 ADD
全程只做 SELECT + 纯函数翻译, 不写任何库。
"""
from sql.extensions.ddl_sync.models import DdlSyncPair
from sql.extensions.ddl_sync.services.sync_trigger import (
    _convert_doris_add_column,
    _extract_doris_statements,
    _make_doris_column_meta_fetcher,
)

pair = DdlSyncPair.objects.get(id=22)
meta_fetcher = _make_doris_column_meta_fetcher(pair)
TARGET = "ods_accard_enterprise_price_discount_item_df"

PROD_STMT1 = (
    "ALTER TABLE `pricing_price_discount_item` "
    "ADD COLUMN `service_strategy_id` BIGINT DEFAULT NULL "
    "COMMENT '关联服务费策略ID：折扣按策略挂载' AFTER `pay_mode`, "
    "ADD COLUMN `equity_servicefee_id` BIGINT DEFAULT NULL "
    "COMMENT '关联权益服务费配置信息ID' AFTER `service_strategy_id`, "
    "ADD COLUMN `service_fee_discount` VARCHAR(512) DEFAULT NULL "
    "COMMENT '服务费折扣JSON' AFTER `equity_servicefee_id`, "
    "ADD KEY `idx_service_strategy_id` (`service_strategy_id`), "
    "ADD KEY `idx_equity_servicefee_id` (`equity_servicefee_id`)"
)
PROD_STMT2 = (
    "ALTER TABLE `enterprise_price_discount_item` "
    "modify COLUMN `service_strategy_id` BIGINT DEFAULT NULL "
    "COMMENT '关联服务费策略ID：折扣按策略挂载' AFTER `pay_mode`, "
    "ADD COLUMN `equity_servicefee_id` BIGINT DEFAULT NULL "
    "COMMENT '关联权益服务费配置信息ID' AFTER `service_strategy_id`, "
    "modify COLUMN `service_fee_discount` VARCHAR(512) DEFAULT NULL "
    "COMMENT '服务费折扣JSON' AFTER `equity_servicefee_id`, "
    "ADD KEY `idx_service_strategy_id` (`service_strategy_id`), "
    "ADD KEY `idx_equity_servicefee_id` (`equity_servicefee_id`)"
)
NEW_COL = "ALTER TABLE `t1` ADD COLUMN `zzz_not_exists_col` BIGINT DEFAULT NULL"


def show(tag, stmt, target, with_meta=True):
    items = _extract_doris_statements(stmt)
    kw = {"meta_fetcher": meta_fetcher} if with_meta else {}
    res = _convert_doris_add_column(items[0]["coldef"], target, **kw)
    print("=========== %s ===========" % tag)
    print("### sql  = %s" % (res["sql"] or "(不生成语句 -> 幂等空跑)"))
    print("### note = %s" % (res.get("note") or "(空)"))
    print("### already_existing = %s" % (res.get("already_existing"),))
    print("### added_columns = %s" % (res.get("added_columns"),))
    print("### after_fixed = %s" % (res.get("after_fixed"),))
    return res


print("### 目标表 = %s (pair 22, Doris 实例 %s)" % (TARGET, pair.target_instance_id))
r1 = show("生产语句 1 (纯 ADD COLUMN 三列) + 真实目标表结构",
          PROD_STMT1, "ods_accard_pricing_price_discount_item_df")
r2 = show("生产语句 2 (MODIFY+ADD COLUMN 混合) + 真实目标表结构", PROD_STMT2, TARGET)
r3 = show("目标表**没有**的新列 -> 照旧 ADD", NEW_COL, TARGET)

print("=========== 结论 ===========")
print("### 语句1 生成语句 = %s" % (r1["sql"] or "(无)"))
print("### 语句2 生成语句 = %s" % (r2["sql"] or "(无)"))
print("### 新列 生成语句 = %s" % (r3["sql"] or "(无)"))
print("### 干跑结束: 全程 SELECT + 纯函数翻译, 零写库")
