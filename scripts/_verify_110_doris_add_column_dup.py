# -*- coding: utf-8 -*-
"""110 prod: Doris ADD COLUMN 拼两遍修复的发布后**只读**验证 (零写库)。

⚠ 生产只读: 只做翻译 (纯函数) + SELECT, 不触发任何工单 / 审计 / 业务表写入。

检查:
  1. 环境 (Django 版本 / USE_TZ)
  2. 用**生产原语句** (wf#5218 第 2 条) 过 110 prod 上的翻译层
     -> 必须只有一个 ADD COLUMN
  3. 同源工单第 1 条语句 (纯 ADD COLUMN 多列) -> 结构不变, 且第 3 个 varchar 放大
  4. 镜像工单 #5275 里已存的坏 SQL 仍在 (需 DBA 重新触发同步, 不在本脚本范围)
"""
import re

from sql.extensions.ddl_sync.services.sync_trigger import (
    _DORIS_VARCHAR_MAX_LEN,
    _extract_doris_statements,
    _to_doris_add_column,
)

print("=========== 1. 环境 ===========")
import django

print("### Django = %s" % django.get_version())

# 生产 wf#5218 的第 2 条语句 (镜像工单 #5275 失败的那条)
PROD_ALTER_2 = (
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
PROD_ALTER_1 = (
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
TARGET = "ods_accard_enterprise_price_discount_item_df"


def translate(stmt, target):
    items = _extract_doris_statements(stmt)
    assert len(items) == 1, items
    item = items[0]
    if not item.get("supported"):
        return None, item.get("reason") or ""
    sql, note = _to_doris_add_column(item["coldef"], target)
    return sql, note


print("=========== 2. 生产语句 2 (MODIFY 混合) ===========")
sql2, note2 = translate(PROD_ALTER_2, TARGET)
print("### 生成 SQL: %s" % sql2)
cnt2 = len(re.findall(r"ADD\s+COLUMN\b", sql2 or "", re.IGNORECASE))
print("### ADD COLUMN 出现次数 = %d (必须为 1)" % cnt2)
print("### 含 'ADD COLUMN ADD COLUMN': %s"
      % ("ADD COLUMN ADD COLUMN" in (sql2 or "").upper()))
ok2 = (cnt2 == 1
       and "ADD COLUMN ADD COLUMN" not in (sql2 or "").upper()
       and sql2 == (
           "ALTER TABLE `%s` ADD COLUMN `equity_servicefee_id` BIGINT DEFAULT NULL "
           "COMMENT '关联权益服务费配置信息ID' AFTER `service_strategy_id`;" % TARGET))
print("### => %s" % ("PASS" if ok2 else "FAIL"))
print("### 被跳过的子句 (写进转换说明): %s" % note2[:200])

print("=========== 3. 生产语句 1 (纯 ADD COLUMN 多列) ===========")
sql1, note1 = translate(PROD_ALTER_1, "ods_accard_pricing_price_discount_item_df")
print("### 生成 SQL: %s" % sql1)
cnt1 = len(re.findall(r"ADD\s+COLUMN\b", sql1 or "", re.IGNORECASE))
print("### ADD COLUMN 出现次数 = %d (必须为 3)" % cnt1)
widened = ("`service_fee_discount` VARCHAR(%d)" % _DORIS_VARCHAR_MAX_LEN) in (sql1 or "")
print("### 第 3 个 varchar 列已放大到 %d: %s" % (_DORIS_VARCHAR_MAX_LEN, widened))
ok1 = cnt1 == 3 and widened and "MODIFY" not in (sql1 or "").upper()
print("### => %s" % ("PASS" if ok1 else "FAIL"))

print("=========== 4. 镜像工单 #5275 里已存的坏 SQL (需 DBA 重新触发) ===========")
from sql.models import SqlWorkflowContent

try:
    content = SqlWorkflowContent.objects.get(workflow_id=5275)
    text = content.sql_content or ""
    bad = "ADD COLUMN ADD COLUMN" in text.upper()
    print("### 镜像工单里仍存着拼坏的语句: %s" % bad)
    print("###   (本脚本只读不改; 修复上线后需在平台上重新触发同步)")
except Exception as exc:  # noqa: BLE001
    print("### 取镜像工单 SQL 失败: %s" % exc)

print("=========== 5. 结论 ===========")
print("### 翻译层修复在 110 prod 上: %s" % ("PASS" if (ok1 and ok2) else "FAIL"))
print("### 本脚本全程未执行任何 INSERT/UPDATE/DELETE")
