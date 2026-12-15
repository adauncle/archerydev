# -*- coding: utf-8 -*-
"""110 prod: 发布前的只读干跑 (零写库)。

用生产原语句过 110 prod 上的翻译层, 确认新版本翻译层行为正确。
**全程只做纯函数翻译 + SELECT, 不写任何库。**
"""
from sql.extensions.ddl_sync.services.sync_trigger import (
    _convert_doris_add_column,
    _extract_doris_statements,
)

# 生产 wf#5218 第 1 条语句 (纯 ADD COLUMN 多列) —— 原样
STMT1 = (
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

# 生产 wf#5218 第 2 条语句 (MODIFY + ADD COLUMN + ADD KEY 混合) —— 原样
STMT2 = (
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

# 顺序违规形态 (AFTER 引用后面才 ADD 的列)
STMT3 = (
    "ALTER TABLE `enterprise_price_discount_item` "
    "ADD COLUMN `service_fee_discount` VARCHAR(512) DEFAULT NULL "
    "COMMENT '服务费折扣JSON' AFTER `equity_servicefee_id`, "
    "ADD COLUMN `equity_servicefee_id` BIGINT DEFAULT NULL "
    "COMMENT '关联权益服务费配置信息ID' AFTER `service_strategy_id`"
)

for tag, stmt, target in (
    ("语句1 纯 ADD COLUMN 多列", STMT1, "ods_accard_pricing_price_discount_item_df"),
    ("语句2 MODIFY+ADD COLUMN 混合", STMT2, "ods_accard_enterprise_price_discount_item_df"),
    ("顺序违规形态 (AFTER 引用后面才 ADD 的列)", STMT3, "ods_accard_enterprise_price_discount_item_df"),
):
    items = _extract_doris_statements(stmt)
    assert len(items) == 1 and items[0]["kind"] == "add_column", items
    res = _convert_doris_add_column(items[0]["coldef"], target)
    print("=========== %s ===========" % tag)
    print("### sql  = %s" % res["sql"])
    print("### note = %s" % (res.get("note") or "(空)"))
    print("### after_fixed = %s" % (res.get("after_fixed"),))
    print("### added_columns = %s" % (res.get("added_columns"),))
    print("### ADD COLUMN 出现次数 = %d" % res["sql"].upper().count("ADD COLUMN"))

print("=== 干跑结束: 全程纯函数翻译, 零写库 ===")
