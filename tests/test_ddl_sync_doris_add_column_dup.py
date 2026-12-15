# -*- coding: utf-8 -*-
"""Doris 镜像工单：ADD COLUMN 被拼两遍 (生产 #5275) 回归测试

关联: docs/changelogs/2026-12-15_ddl-sync-doris-add-column-duplicated.md

背景:
    生产 Doris 跨库同步镜像工单 #5275 (源 wf#5218) 执行失败:
        (1105, "errCode = 2, detailMessage = no viable alternative at
         input 'ADD COLUMN ADD'(line 1, pos 70)")
    生成的语句是 "ALTER TABLE t ADD COLUMN ADD COLUMN `c` ..."。

根因 (三个症状同一个根因):
    kept 片段里「有没有 ADD COLUMN 前缀」取决于**入口 + 位置**:
      - 分支 1 (纯 ADD COLUMN): 正则只剥掉**第一个** ADD COLUMN, 第 2、3 个子句自带前缀
      - 分支 1b (MODIFY + ADD COLUMN 混合): 片段原样自带前缀
      - 裸 coldef 风格 (单测直接传 coldef): 片段都不带前缀
    拼装处无条件再加一次前缀 -> 有的入口就拼成两遍。

本文件覆盖:
    A. 生产原语句 (MODIFY + ADD COLUMN + ADD KEY 混合) -> 只出现一次 ADD COLUMN
    B. 纯 ADD COLUMN 多列 -> 输出逐字节不变 (零回归)
    C. 裸 coldef 多列 -> 每列都带 ADD COLUMN (原先只有第一列带)
    D. 第 2、3 个 varchar 列也能放大到 65533 (原先带前缀匹配不上放大正则)
    E. 列名以 add 开头不被误剥
"""
import re

import pytest

from sql.extensions.ddl_sync.services.sync_trigger import (
    _DORIS_VARCHAR_MAX_LEN,
    _extract_doris_statements,
    _to_doris_add_column,
)

pytestmark = pytest.mark.django_db


# 生产 wf#5218 的第 2 条语句 (镜像工单 #5275 失败的那条)
# 第一个子句是 modify -> 走分支 1b (_DORIS_MODIFY_COLUMN_STMT_RE)
PROD_MIXED_ALTER = (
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

TARGET = "ods_accard_enterprise_price_discount_item_df"


def _translate(stmt, target=TARGET):
    """走真实入口: 语句识别 -> 列定义转换。"""
    items = _extract_doris_statements(stmt)
    assert len(items) == 1
    item = items[0]
    assert item["kind"] == "add_column", item
    assert item["supported"] is True, item
    sql, note = _to_doris_add_column(item["coldef"], target)
    return sql, note


def _add_column_count(sql):
    """SQL 里 ADD COLUMN 关键字出现的次数 (大小写不敏感)。"""
    return len(re.findall(r"ADD\s+COLUMN\b", sql, re.IGNORECASE))


# ===========================================================================
# A. 生产原语句: 不许拼两遍
# ===========================================================================
def test_prod_mixed_alter_not_duplicated():
    """★ 生产 #5275 的原语句 -> 翻译结果里 ADD COLUMN 只出现一次。"""
    sql, _ = _translate(PROD_MIXED_ALTER)
    assert _add_column_count(sql) == 1, sql
    assert sql == (
        "ALTER TABLE `%s` ADD COLUMN `equity_servicefee_id` BIGINT DEFAULT NULL "
        "COMMENT '关联权益服务费配置信息ID' AFTER `service_strategy_id`;" % TARGET
    )


def test_prod_mixed_alter_drops_modify_and_index():
    """★ MODIFY 子句与 ADD KEY 子句照旧丢弃 (Doris 侧只同步 ADD COLUMN)。"""
    sql, note = _translate(PROD_MIXED_ALTER)
    assert "MODIFY" not in sql.upper()
    assert "idx_service_strategy_id" not in sql
    assert "idx_equity_servicefee_id" not in sql
    # 被丢掉的子句要写进说明里, 供 DBA 追溯 (说明里是**源文本**, 大小写随源语句)
    low = note.lower()
    assert "modify column" in low, note
    assert "add key" in low, note


def test_mixed_alter_with_bare_add_keyword():
    """混合 ALTER 里子句写成裸 ADD (不带 COLUMN 关键字) 也不能拼坏。"""
    stmt = (
        "ALTER TABLE `t1` "
        "modify COLUMN `c0` INT DEFAULT NULL COMMENT 'x', "
        "ADD `c1` INT DEFAULT NULL"
    )
    sql, _ = _translate(stmt, "ods_x_df")
    assert _add_column_count(sql) == 1, sql
    assert sql == "ALTER TABLE `ods_x_df` ADD COLUMN `c1` INT DEFAULT NULL;"


# ===========================================================================
# B. 纯 ADD COLUMN 多列: 输出逐字节不变 (零回归)
# ===========================================================================
def test_pure_add_column_multicolumn_structure_unchanged():
    """★ 纯 ADD COLUMN 多列 -> 结构逐字节不变 (零回归)。

    修复前第 2、3 列的前缀是「片段自带」的, 修复后是「拼装时补」的,
    位置相同 -> SQL 完全一样。唯一的差别是第 3 个 varchar 列**补上了放大**
    (见 test_second_varchar_column_widened)。
    """
    stmt = (
        "ALTER TABLE `t1` "
        "ADD COLUMN `service_strategy_id` BIGINT DEFAULT NULL "
        "COMMENT '关联服务费策略ID：折扣按策略挂载' AFTER `pay_mode`, "
        "ADD COLUMN `equity_servicefee_id` BIGINT DEFAULT NULL "
        "COMMENT '关联权益服务费配置信息ID' AFTER `service_strategy_id`, "
        "ADD COLUMN `service_fee_discount` VARCHAR(512) DEFAULT NULL "
        "COMMENT '服务费折扣JSON' AFTER `equity_servicefee_id`"
    )
    sql, _ = _translate(stmt, "ods_accard_pricing_price_discount_item_df")
    assert sql == (
        "ALTER TABLE `ods_accard_pricing_price_discount_item_df` "
        "ADD COLUMN `service_strategy_id` BIGINT DEFAULT NULL "
        "COMMENT '关联服务费策略ID：折扣按策略挂载' AFTER `pay_mode`, "
        "ADD COLUMN `equity_servicefee_id` BIGINT DEFAULT NULL "
        "COMMENT '关联权益服务费配置信息ID' AFTER `service_strategy_id`, "
        "ADD COLUMN `service_fee_discount` VARCHAR(%d) DEFAULT NULL "
        "COMMENT '服务费折扣JSON' AFTER `equity_servicefee_id`;" % _DORIS_VARCHAR_MAX_LEN
    )
    assert _add_column_count(sql) == 3, sql
    # 非 varchar 的两列逐字节不变
    assert ("ADD COLUMN `service_strategy_id` BIGINT DEFAULT NULL "
            "COMMENT '关联服务费策略ID：折扣按策略挂载' AFTER `pay_mode`") in sql
    assert ("ADD COLUMN `equity_servicefee_id` BIGINT DEFAULT NULL "
            "COMMENT '关联权益服务费配置信息ID' AFTER `service_strategy_id`") in sql


def test_pure_add_column_single_unchanged():
    """单列 ADD COLUMN: 输出不变。"""
    sql, note = _to_doris_add_column("`c1` INT NULL", "ods_x_df")
    assert sql == "ALTER TABLE `ods_x_df` ADD COLUMN `c1` INT NULL;"
    assert note == ""


# ===========================================================================
# C. 裸 coldef 多列: 每列都要带 ADD COLUMN
# ===========================================================================
def test_bare_coldef_multicolumn_each_gets_add_column():
    """★ 裸 coldef 风格的多列 -> 每列都带 ADD COLUMN。

    修复前是 "ADD COLUMN `a` INT, `b` VARCHAR(...)" —— 第二列漏了关键字,
    Doris 直接语法错。
    """
    sql, _ = _to_doris_add_column("`a` INT NOT NULL, `b` VARCHAR(64) NULL", "ods_x_df")
    assert sql == (
        "ALTER TABLE `ods_x_df` ADD COLUMN `a` INT NOT NULL, "
        "ADD COLUMN `b` VARCHAR(%d) NULL;" % _DORIS_VARCHAR_MAX_LEN
    )
    assert _add_column_count(sql) == 2, sql


# ===========================================================================
# D. 第 2、3 个 varchar 列也要放大
# ===========================================================================
def test_second_varchar_column_widened():
    """★ 带 ADD COLUMN 前缀的第 2 个 varchar 列也要放大到 65533。

    修复前片段以 "ADD COLUMN" 开头 -> _DORIS_WIDEN_VARCHAR_RE 匹配不上
    -> varchar(64) 原样发给 Doris; 而 Doris 的 VARCHAR 长度是**字节数**,
    MySQL 是字符数 -> 不放大有截断风险。
    """
    stmt = "ALTER TABLE `t1` ADD COLUMN `a` INT, ADD COLUMN `b` VARCHAR(64) NULL"
    sql, note = _translate(stmt, "ods_x_df")
    assert "`b` VARCHAR(%d) NULL" % _DORIS_VARCHAR_MAX_LEN in sql
    assert "VARCHAR(64)" not in sql
    assert "65533" in note


def test_mixed_alter_varchar_column_widened():
    """混合 ALTER 里的 varchar 列同样要放大。"""
    stmt = (
        "ALTER TABLE `t1` "
        "modify COLUMN `c0` INT DEFAULT NULL COMMENT 'x', "
        "ADD COLUMN `b` VARCHAR(64) NULL"
    )
    sql, _ = _translate(stmt, "ods_x_df")
    assert "`b` VARCHAR(%d) NULL" % _DORIS_VARCHAR_MAX_LEN in sql
    assert "VARCHAR(64)" not in sql


# ===========================================================================
# E. 列名以 add 开头不被误剥
# ===========================================================================
def test_column_name_starting_with_add_not_stripped():
    """列名叫 address / added_at 时, 不能把列名当 ADD 关键字剥掉。"""
    sql, _ = _to_doris_add_column("`address` VARCHAR(64)", "ods_x_df")
    assert sql == (
        "ALTER TABLE `ods_x_df` ADD COLUMN `address` VARCHAR(%d);"
        % _DORIS_VARCHAR_MAX_LEN
    )
    assert "`address`" in sql

    sql2, _ = _to_doris_add_column("`added_at` DATETIME", "ods_x_df")
    assert sql2 == "ALTER TABLE `ods_x_df` ADD COLUMN `added_at` DATETIME;"


def test_mixed_alter_column_name_starting_with_add():
    """混合 ALTER 里列名以 add 开头同样不能被误剥。"""
    stmt = (
        "ALTER TABLE `t1` "
        "modify COLUMN `c0` INT DEFAULT NULL COMMENT 'x', "
        "ADD COLUMN `address` VARCHAR(64)"
    )
    sql, _ = _translate(stmt, "ods_x_df")
    assert "`address` VARCHAR(%d)" % _DORIS_VARCHAR_MAX_LEN in sql
    assert _add_column_count(sql) == 1, sql
