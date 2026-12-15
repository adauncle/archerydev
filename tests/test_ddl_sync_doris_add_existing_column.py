# -*- coding: utf-8 -*-
"""Doris 镜像工单：新增一个目标表**已有**的列（幂等处理）

关联: docs/changelogs/2026-12-15_ddl-sync-doris-add-existing-column.md

背景:
    翻译层无条件把源工单的 ADD COLUMN 发给 Doris, 不检查目标表是不是已经有这一列。
    134 dev 真 Doris 4.0.8 实测:
        ALTER TABLE `t` ADD COLUMN `pay_mode` INT NULL;
        => "Can not add column which already exists in base table: pay_mode"
    而 Doris 的 ALTER 是**原子**的 -> 同一条 ALTER 里的其它列也一起加不上。

    生产上就是这么撞上的: 110 prod 只读核对发现
    `ods_accard_enterprise_price_discount_item_df` 的 23 列与源表**完全一致**,
    `equity_servicefee_id` 早就在目标表里了 —— 重新触发 wf#5218 的同步必然失败。

动作 (翻译层):
    目标表已有该列 + 结构一致      -> 跳过该列 (幂等)
    目标表已有该列 + 注释不一致    -> 只同步注释 (Doris 支持只改 comment)
    目标表已有该列 + 类型不一致    -> 跳过 + 留痕 (类型变更受限, 不自动改)
    Doris 查不动目标表结构          -> 正常 ADD (不做无法证实的改动)
    本工单前面语句 / 本语句前面子句已 ADD 同一列 -> 跳过 (重复 ADD 必被 Doris 拒)

本文件覆盖:
    A. 零回归: 目标表没有该列 -> 正常 ADD
    B. 幂等: 已有该列 -> 跳过 / 只同步注释 / 类型不同跳过
    C. 重复: 同语句内 / 跨语句 / 跨工单
    D. 混合: 一条语句里「已存在 + 新增」
    E. 生产原语句: 重新触发不再生成重复 ADD
"""
import pytest

from sql.extensions.ddl_sync.services.sync_trigger import (
    _convert_doris_add_column,
    _doris_type_equal,
    _extract_doris_statements,
)

pytestmark = pytest.mark.django_db


TARGET = "ods_accard_enterprise_price_discount_item_df"

# 生产 wf#5218 第 1 条语句 (纯 ADD COLUMN 多列)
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

# 生产 wf#5218 第 2 条语句 (MODIFY + ADD COLUMN + ADD KEY 混合)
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


def _coldef(stmt):
    items = _extract_doris_statements(stmt)
    assert len(items) == 1
    item = items[0]
    assert item["kind"] == "add_column", item
    assert item["supported"] is True, item
    return item["coldef"]


def _translate(stmt, target=TARGET, **kw):
    return _convert_doris_add_column(_coldef(stmt), target, **kw)


def _fetcher(cols):
    """假 meta_fetcher: cols = {列名: {type, comment}}。

    目标表里有的列 -> 返回列定义 dict; 没有的列 -> 返回 False (表在但无该列)。
    """

    def fetch(target_table, column):
        if column in cols:
            c = cols[column]
            return {"type": c.get("type", ""), "has_default": False,
                    "default": None, "comment": c.get("comment")}
        return False

    return fetch


def _null_fetcher(target_table, column):
    """查不动目标表结构。"""
    return None


ADD_ONE = "ALTER TABLE `t1` ADD COLUMN `c1` BIGINT DEFAULT NULL COMMENT '新注释'"


# ===========================================================================
# A. 零回归: 目标表没有该列 -> 正常 ADD
# ===========================================================================
def test_not_existing_column_added_normally():
    """★ 目标表**没有**该列 -> 正常 ADD, 输出与既有行为一致。"""
    res = _translate(ADD_ONE, "ods_x_df", meta_fetcher=_fetcher({"other": {"type": "int"}}))
    assert res["sql"] == (
        "ALTER TABLE `ods_x_df` ADD COLUMN `c1` BIGINT DEFAULT NULL COMMENT '新注释';"
    )
    assert res["already_existing"] == []
    assert res["added_columns"] == ["c1"]


def test_no_meta_fetcher_adds_normally():
    """★ 不传 meta_fetcher (纯函数模式) -> 不做幂等判定, 正常 ADD。"""
    res = _translate(ADD_ONE, "ods_x_df")
    assert "ADD COLUMN `c1`" in res["sql"]
    assert res["already_existing"] == []


def test_meta_unavailable_adds_normally():
    """★ 查不动目标表结构 -> 正常 ADD (不做无法证实的改动)。"""
    res = _translate(ADD_ONE, "ods_x_df", meta_fetcher=_null_fetcher)
    assert "ADD COLUMN `c1`" in res["sql"]
    assert res["already_existing"] == []


# ===========================================================================
# B. 幂等: 目标表已有该列
# ===========================================================================
def test_existing_column_skipped():
    """★ 目标表已有该列且结构一致 -> 跳过该列, 不生成任何 Doris 变更。"""
    res = _translate(
        ADD_ONE, "ods_x_df",
        meta_fetcher=_fetcher({"c1": {"type": "bigint", "comment": "新注释"}}),
    )
    assert res["sql"] == "", res["sql"]
    assert len(res["already_existing"]) == 1
    col, why = res["already_existing"][0]
    assert col == "c1"
    assert "结构一致" in why
    assert "无需变更" in res["note"]


def test_existing_column_comment_differs_syncs_comment_only():
    """★ 目标表已有该列但注释不同 -> 只同步注释, **不带** ADD。

    Doris 支持只改 comment (2026-12-14 已验证); 类型照抄 Doris 侧现值, 不触发类型变更。
    """
    res = _translate(
        ADD_ONE, "ods_x_df",
        meta_fetcher=_fetcher({"c1": {"type": "bigint", "comment": "旧注释"}}),
    )
    assert "ADD COLUMN" not in res["sql"], res["sql"]
    assert "MODIFY COLUMN `c1`" in res["sql"], res["sql"]
    assert "COMMENT '新注释'" in res["sql"], res["sql"]
    # 类型取 Doris 侧现值, 绝不带 NOT NULL (Doris 的 value column 不支持)
    assert "bigint" in res["sql"]
    assert "NOT NULL" not in res["sql"].upper()
    assert "仅同步 COMMENT" in res["note"]


def test_existing_column_type_differs_skipped_with_trace():
    """★ 目标表已有该列但**类型不一致** -> 跳过 + 留痕 (不自动改类型)。"""
    res = _translate(
        ADD_ONE, "ods_x_df",
        meta_fetcher=_fetcher({"c1": {"type": "varchar(65533)", "comment": "新注释"}}),
    )
    assert res["sql"] == "", res["sql"]
    assert len(res["already_existing"]) == 1
    col, why = res["already_existing"][0]
    assert col == "c1"
    assert "类型不一致" in why


def test_existing_column_without_declared_comment_not_erased():
    """★ 源工单没声明注释 -> 不去动目标表已有的注释 (不声明 != 声明空)。"""
    stmt = "ALTER TABLE `t1` ADD COLUMN `c1` BIGINT DEFAULT NULL"
    res = _translate(
        stmt, "ods_x_df",
        meta_fetcher=_fetcher({"c1": {"type": "bigint", "comment": "目标表已有注释"}}),
    )
    assert res["sql"] == "", res["sql"]
    assert "结构一致" in res["already_existing"][0][1]


def test_type_equal_keeps_precision():
    """★ 类型比较**保留**长度/精度 —— varchar(20) 与 varchar(65533) 不算一样。"""
    assert _doris_type_equal("varchar(65533)", "VARCHAR(65533)") is True
    assert _doris_type_equal("decimal(16,2)", "decimal(16, 2)") is True
    assert _doris_type_equal("varchar(20)", "varchar(65533)") is False
    assert _doris_type_equal("bigint", "int") is False


# ===========================================================================
# C. 重复: 同语句内 / 跨语句 / 跨工单
# ===========================================================================
def test_duplicate_in_same_statement_skipped():
    """★ 同一条 ALTER 里重复 ADD 同一列 -> 第二处跳过。"""
    stmt = (
        "ALTER TABLE `t1` "
        "ADD COLUMN `c1` BIGINT DEFAULT NULL, "
        "ADD COLUMN `c1` BIGINT DEFAULT NULL"
    )
    res = _translate(stmt, "ods_x_df")
    assert res["sql"] == "ALTER TABLE `ods_x_df` ADD COLUMN `c1` BIGINT DEFAULT NULL;"
    assert len(res["already_existing"]) == 1
    assert "本语句前面的子句已新增该列" in res["already_existing"][0][1]


def test_duplicate_across_statements_skipped():
    """★ 本镜像工单**前面语句**已 ADD 同一列 -> 跳过 (否则同工单内又撞「已存在」)。"""
    res = _translate(ADD_ONE, "ods_x_df", known_columns={"c1"})
    assert res["sql"] == "", res["sql"]
    assert len(res["already_existing"]) == 1
    assert "本镜像工单前面语句已新增该列" in res["already_existing"][0][1]


# ===========================================================================
# D. 混合: 一条语句里「已存在 + 新增」
# ===========================================================================
def test_mixed_existing_and_new_columns():
    """★ 一条语句里「已存在 + 新增」-> 只 ADD 新增的那一列。"""
    stmt = (
        "ALTER TABLE `t1` "
        "ADD COLUMN `c1` BIGINT DEFAULT NULL COMMENT 'x', "
        "ADD COLUMN `c2` BIGINT DEFAULT NULL"
    )
    res = _translate(
        stmt, "ods_x_df",
        meta_fetcher=_fetcher({"c1": {"type": "bigint", "comment": "x"}}),
    )
    assert res["sql"] == "ALTER TABLE `ods_x_df` ADD COLUMN `c2` BIGINT DEFAULT NULL;"
    assert res["added_columns"] == ["c2"]
    assert len(res["already_existing"]) == 1
    assert res["already_existing"][0][0] == "c1"


# ===========================================================================
# E. 生产原语句: 重新触发不再生成重复 ADD
# ===========================================================================
def test_prod_stmt2_existing_column_not_re_added():
    """★ 生产 wf#5218 第 2 条语句 + 目标表已有该列 -> 不再生成重复 ADD。

    这正是重新触发 wf#5218 同步时的真实场景:
    目标表 `ods_accard_enterprise_price_discount_item_df` 已有 equity_servicefee_id
    (110 prod 只读核对: 23 列与源表完全一致)。
    """
    res = _translate(
        PROD_STMT2,
        meta_fetcher=_fetcher({
            "service_strategy_id": {
                "type": "bigint", "comment": "关联服务费策略ID：折扣按策略挂载"},
            "equity_servicefee_id": {
                "type": "bigint", "comment": "关联权益服务费配置信息ID"},
        }),
    )
    assert "ADD COLUMN" not in res["sql"], res["sql"]
    assert res["sql"] == "", res["sql"]
    assert [c for c, _w in res["already_existing"]] == ["equity_servicefee_id"]
    assert "无需变更" in res["note"]


def test_prod_stmt1_existing_columns_not_re_added():
    """★ 生产 wf#5218 第 1 条语句 + 三列都已存在 -> 全部跳过, 不产生任何变更。"""
    res = _translate(
        PROD_STMT1, "ods_accard_pricing_price_discount_item_df",
        meta_fetcher=_fetcher({
            "pay_mode": {"type": "int", "comment": ""},
            "service_strategy_id": {
                "type": "bigint", "comment": "关联服务费策略ID：折扣按策略挂载"},
            "equity_servicefee_id": {
                "type": "bigint", "comment": "关联权益服务费配置信息ID"},
            "service_fee_discount": {"type": "varchar(65533)", "comment": "服务费折扣JSON"},
        }),
    )
    assert res["sql"] == "", res["sql"]
    assert [c for c, _w in res["already_existing"]] == [
        "service_strategy_id", "equity_servicefee_id", "service_fee_discount"]
    assert res["added_columns"] == []


def test_prod_stmt1_new_column_still_added():
    """★ 生产第 1 条语句 + 目标表**没有**这三列 -> 照旧 ADD (零回归)。"""
    res = _translate(
        PROD_STMT1, "ods_accard_pricing_price_discount_item_df",
        meta_fetcher=_fetcher({"pay_mode": {"type": "int", "comment": ""}}),
    )
    assert res["sql"].count("ADD COLUMN") == 3
    assert res["already_existing"] == []
    assert res["added_columns"] == [
        "service_strategy_id", "equity_servicefee_id", "service_fee_discount"]
