# -*- coding: utf-8 -*-
"""Doris 镜像工单：ADD COLUMN 的 AFTER 引用检测

关联: docs/changelogs/2026-12-15_ddl-sync-doris-after-ref-check.md

背景:
    产品负责人指出源工单 wf#5218 里一条 ALTER 存在「子句间的列引用」:
        ADD COLUMN `equity_servicefee_id` ... AFTER `service_strategy_id`,
        modify COLUMN `service_fee_discount` ... AFTER `equity_servicefee_id`
    被引用的列在**该子句执行时**可能还不存在。

    134 dev 真 Doris 4.0.8 实测:
        AFTER 指向后面子句才 ADD 的列 -> 拒 "Column[c2] does not found"
        AFTER 指向目标表没有的列     -> 拒 "Column[no_such_col] does not found"
        AFTER 指向前面子句才 ADD 的列 -> 接受 (Doris 按顺序应用子句)
        不带 AFTER                   -> 接受 (列追加到末尾)
    而 Doris 的 ALTER 是**原子**的 -> 被拒时整条回滚, 一个列都加不上。

判据:
    AFTER 引用的列必须在「该子句执行时」已存在
    = 目标表已有 ∪ 本语句前面子句已 ADD ∪ 本镜像工单前面语句已 ADD。

违规时的动作:
    剥掉 AFTER (列照加, 追加到末尾), 原因写进 note + after_fixed (供 DBA 追溯)。

本文件覆盖:
    A. 零回归: 生产 wf#5218 两条原语句的翻译输出逐字节不变
    B. 检测生效: 后面才 ADD / 目标表没有 -> 剥 AFTER; 已存在 / 前面才 ADD -> 保留
    C. 降级路径: Doris 查不动目标表结构 -> 不做无法证实的改动
    D. 跨语句引用: known_columns (本工单前面语句已 ADD 的列)
    E. 解析边界: COMMENT/DEFAULT 里的 "AFTER" 字样不是列位置引用
"""
import pytest

from sql.extensions.ddl_sync.services.sync_trigger import (
    _convert_doris_add_column,
    _doris_after_clause,
    _doris_clause_column,
    _extract_doris_statements,
    _strip_doris_after,
)

pytestmark = pytest.mark.django_db


TARGET = "ods_accard_enterprise_price_discount_item_df"

# 生产 wf#5218 第 1 条语句 (纯 ADD COLUMN 多列) —— 翻译成功过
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

# 生产 wf#5218 第 2 条语句 (MODIFY + ADD COLUMN + ADD KEY 混合) —— 镜像工单 #5275 失败的那条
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
    """走真实入口: 语句识别 -> 列定义部分。"""
    items = _extract_doris_statements(stmt)
    assert len(items) == 1
    item = items[0]
    assert item["kind"] == "add_column", item
    assert item["supported"] is True, item
    return item["coldef"]


def _translate(stmt, target=TARGET, **kw):
    """翻译一条语句 -> 结构化结果。"""
    return _convert_doris_add_column(_coldef(stmt), target, **kw)


def _fetcher(columns):
    """假 meta_fetcher: columns 里的列存在 (返回 dict), 其余返回 False (表在但无该列)。"""

    def fetch(target_table, column):
        if column in columns:
            return {"type": "bigint", "has_default": False,
                    "default": None, "comment": ""}
        return False

    return fetch


def _null_fetcher(target_table, column):
    """查不动目标表结构 (连不上 / 表不存在)。"""
    return None


# ===========================================================================
# A. 零回归: 生产两条原语句的输出逐字节不变
# ===========================================================================
def test_prod_stmt1_output_unchanged():
    """★ 生产 wf#5218 第 1 条语句 (纯 ADD COLUMN) -> 输出逐字节不变。

    这条语句里 `AFTER equity_servicefee_id` 引用的是**前面**子句才 ADD 的列,
    Doris 按顺序应用子句 -> 合法 -> AFTER 必须保留。
    """
    res = _translate(PROD_STMT1, "ods_accard_pricing_price_discount_item_df")
    assert res["sql"] == (
        "ALTER TABLE `ods_accard_pricing_price_discount_item_df` "
        "ADD COLUMN `service_strategy_id` BIGINT DEFAULT NULL "
        "COMMENT '关联服务费策略ID：折扣按策略挂载' AFTER `pay_mode`, "
        "ADD COLUMN `equity_servicefee_id` BIGINT DEFAULT NULL "
        "COMMENT '关联权益服务费配置信息ID' AFTER `service_strategy_id`, "
        "ADD COLUMN `service_fee_discount` VARCHAR(65533) DEFAULT NULL "
        "COMMENT '服务费折扣JSON' AFTER `equity_servicefee_id`;"
    )
    assert res["after_fixed"] == []


def test_prod_stmt2_output_unchanged():
    """★ 生产 wf#5218 第 2 条语句 (混合 ALTER) -> 输出逐字节不变。

    被 ADD 的那一列引用的 `service_strategy_id` 在目标表里存在 -> AFTER 保留。
    """
    res = _translate(PROD_STMT2)
    assert res["sql"] == (
        "ALTER TABLE `%s` ADD COLUMN `equity_servicefee_id` BIGINT DEFAULT NULL "
        "COMMENT '关联权益服务费配置信息ID' AFTER `service_strategy_id`;" % TARGET
    )
    assert res["after_fixed"] == []


def test_prod_stmt1_with_meta_fetcher_output_unchanged():
    """★ 生产第 1 条语句 + 能查到目标表结构 -> 输出仍然逐字节不变。

    查得到表结构时判据更严 (引用列必须在目标表里), 但这条语句的引用列都在,
    所以不能有任何变化。

    注: 这里假目标表**只**有 `pay_mode` (被引用的已有列) —— 那三列是要 ADD 的,
    目标表还没有它们 -> 正常 ADD, 输出不变。
    「目标表已经有了」的情形由 tests/test_ddl_sync_doris_add_existing_column.py 覆盖。
    """
    res = _translate(
        PROD_STMT1, "ods_accard_pricing_price_discount_item_df",
        meta_fetcher=_fetcher(["pay_mode"]),
    )
    assert "AFTER `pay_mode`" in res["sql"]
    assert "AFTER `service_strategy_id`" in res["sql"]
    assert "AFTER `equity_servicefee_id`" in res["sql"]
    assert res["after_fixed"] == []
    assert res["added_columns"] == [
        "service_strategy_id", "equity_servicefee_id", "service_fee_discount"]


# ===========================================================================
# B. 检测生效
# ===========================================================================
def test_after_ref_to_later_added_column_stripped():
    """★ T1 形态: AFTER 指向**后面**子句才 ADD 的列 -> 剥掉 AFTER, 列照加。

    Doris 原文: "Column[c2] does not found" (整条 ALTER 回滚, 一个列都加不上)。
    """
    stmt = (
        "ALTER TABLE `t1` "
        "ADD COLUMN `c1` BIGINT DEFAULT NULL AFTER `c2`, "
        "ADD COLUMN `c2` BIGINT DEFAULT NULL"
    )
    res = _translate(stmt, "ods_x_df")
    assert "AFTER" not in res["sql"], res["sql"]
    # 列照加 (只是位置退到末尾)
    assert res["sql"] == (
        "ALTER TABLE `ods_x_df` ADD COLUMN `c1` BIGINT DEFAULT NULL, "
        "ADD COLUMN `c2` BIGINT DEFAULT NULL;"
    )
    # 处置原因要写进说明, 供 DBA 追溯
    assert "AFTER" in res["note"]
    assert "c2" in res["note"]
    assert "后面" in res["note"]


def test_after_ref_to_later_added_column_reported():
    """剥掉的 AFTER 要进 after_fixed (列名 + 引用列 + 原因)。"""
    stmt = (
        "ALTER TABLE `t1` "
        "ADD COLUMN `c1` BIGINT DEFAULT NULL AFTER `c2`, "
        "ADD COLUMN `c2` BIGINT DEFAULT NULL"
    )
    res = _translate(stmt, "ods_x_df")
    assert len(res["after_fixed"]) == 1
    col, ref, why = res["after_fixed"][0]
    assert col == "c1"
    assert ref == "c2"
    assert "后面" in why


def test_after_ref_to_missing_column_stripped():
    """★ T2 形态: AFTER 指向目标表**没有**的列 -> 剥掉 AFTER。

    查得到目标表结构时才能判定这一类 (纯语句级判定看不出来)。
    """
    stmt = "ALTER TABLE `t1` ADD COLUMN `c1` BIGINT DEFAULT NULL AFTER `no_such_col`"
    res = _translate(stmt, "ods_x_df", meta_fetcher=_fetcher(["pay_mode"]))
    assert "AFTER" not in res["sql"], res["sql"]
    assert res["sql"] == "ALTER TABLE `ods_x_df` ADD COLUMN `c1` BIGINT DEFAULT NULL;"
    assert "不存在" in res["note"]


def test_after_ref_to_existing_column_kept():
    """★ T4 形态: AFTER 指向**已存在**的列 -> AFTER 保留。"""
    stmt = "ALTER TABLE `t1` ADD COLUMN `c1` BIGINT DEFAULT NULL AFTER `pay_mode`"
    res = _translate(stmt, "ods_x_df", meta_fetcher=_fetcher(["pay_mode"]))
    assert res["sql"] == (
        "ALTER TABLE `ods_x_df` ADD COLUMN `c1` BIGINT DEFAULT NULL AFTER `pay_mode`;"
    )
    assert res["after_fixed"] == []


def test_after_ref_to_earlier_added_column_kept():
    """★ T5 形态: AFTER 指向**前面**子句才 ADD 的列 -> AFTER 保留 (不得误伤)。

    Doris 按顺序应用子句, 这种写法是合法的。
    """
    stmt = (
        "ALTER TABLE `t1` "
        "ADD COLUMN `c2` BIGINT DEFAULT NULL AFTER `pay_mode`, "
        "ADD COLUMN `c1` BIGINT DEFAULT NULL AFTER `c2`"
    )
    res = _translate(stmt, "ods_x_df", meta_fetcher=_fetcher(["pay_mode"]))
    assert "AFTER `c2`" in res["sql"], res["sql"]
    assert res["after_fixed"] == []


# ===========================================================================
# C. 降级路径: Doris 查不动目标表结构
# ===========================================================================
def test_after_ref_kept_when_meta_unavailable():
    """★ 查不动目标表结构 -> 不做无法证实的改动, AFTER 保留。

    「查不动」证明不了引用非法 -> 宁可保留现状 (让 Doris 报错),
    也不凭空剥掉一个可能合法的 AFTER。
    """
    stmt = "ALTER TABLE `t1` ADD COLUMN `c1` BIGINT DEFAULT NULL AFTER `pay_mode`"
    res = _translate(stmt, "ods_x_df", meta_fetcher=_null_fetcher)
    assert "AFTER `pay_mode`" in res["sql"], res["sql"]
    assert res["after_fixed"] == []


def test_after_ref_kept_without_meta_fetcher():
    """★ 不传 meta_fetcher (纯函数模式) -> 只做语句级判定, 其余保留。"""
    stmt = "ALTER TABLE `t1` ADD COLUMN `c1` BIGINT DEFAULT NULL AFTER `pay_mode`"
    res = _translate(stmt, "ods_x_df")
    assert "AFTER `pay_mode`" in res["sql"], res["sql"]
    assert res["after_fixed"] == []


def test_order_violation_detected_without_meta_fetcher():
    """语句级顺序问题不需要查库就能判定。"""
    stmt = (
        "ALTER TABLE `t1` "
        "ADD COLUMN `c1` BIGINT DEFAULT NULL AFTER `c2`, "
        "ADD COLUMN `c2` BIGINT DEFAULT NULL"
    )
    res = _translate(stmt, "ods_x_df")
    assert res["after_fixed"], res
    assert "AFTER" not in res["sql"]


# ===========================================================================
# D. 跨语句引用 (同一镜像工单里的多条 ALTER)
# ===========================================================================
def test_known_columns_keeps_after_ref():
    """★ 本工单**前面语句**已 ADD 的列 -> 对后面的语句来说「已存在」-> AFTER 保留。

    Doris 目标表结构快照是转换时刻的, 查不到还没执行的语句刚加的列
    -> 由 known_columns 补上, 否则会误判成「目标表没有这一列」。
    """
    stmt = "ALTER TABLE `t1` ADD COLUMN `c1` BIGINT DEFAULT NULL AFTER `prev_added`"
    res = _translate(
        stmt, "ods_x_df",
        meta_fetcher=_fetcher(["pay_mode"]),
        known_columns={"prev_added"},
    )
    assert "AFTER `prev_added`" in res["sql"], res["sql"]
    assert res["after_fixed"] == []


def test_added_columns_reported():
    """★ 转换结果要回报本条语句新增了哪些列 (供跨语句累加)。"""
    stmt = (
        "ALTER TABLE `t1` "
        "ADD COLUMN `c1` BIGINT DEFAULT NULL, "
        "ADD COLUMN `c2` BIGINT DEFAULT NULL"
    )
    res = _translate(stmt, "ods_x_df")
    assert res["added_columns"] == ["c1", "c2"]


# ===========================================================================
# E. 解析边界
# ===========================================================================
def test_comment_containing_after_is_not_a_ref():
    """★ COMMENT 里的 "AFTER" 是字样, 不是列位置引用。"""
    stmt = (
        "ALTER TABLE `t1` ADD COLUMN `c1` BIGINT DEFAULT NULL "
        "COMMENT '取值 AFTER 某个上游字段'"
    )
    res = _translate(stmt, "ods_x_df")
    assert "AFTER" in res["sql"]
    assert res["after_fixed"] == []


def test_default_containing_after_is_not_a_ref():
    """DEFAULT 里的 "AFTER" 同样不算引用。"""
    stmt = (
        "ALTER TABLE `t1` ADD COLUMN `c1` VARCHAR(32) DEFAULT 'AFTER' "
        "COMMENT 'x'"
    )
    res = _translate(stmt, "ods_x_df")
    assert res["after_fixed"] == []


def test_after_not_at_end_is_not_treated():
    """AFTER 后面还有内容 -> 不是合法的列位置引用 (MySQL 语法里 AFTER 在末尾)。"""
    part = "`c1` BIGINT AFTER `c2` NOT NULL"
    assert _doris_after_clause(part) is None


def test_after_clause_helper():
    """解析函数: 取到引用列 + 位置; 剥掉后不留残渣。"""
    part = "`c1` BIGINT DEFAULT NULL COMMENT 'x' AFTER `c2`"
    info = _doris_after_clause(part)
    assert info is not None
    ref, pos = info
    assert ref == "c2"
    assert part[pos:].upper().startswith("AFTER")
    assert _strip_doris_after(part) == "`c1` BIGINT DEFAULT NULL COMMENT 'x'"


def test_after_clause_helper_without_after():
    """没有 AFTER -> None, 剥除函数原样返回。"""
    part = "`c1` BIGINT DEFAULT NULL"
    assert _doris_after_clause(part) is None
    assert _strip_doris_after(part) == part


def test_clause_column_helper():
    """取列名: 反引号 / 不带反引号都认; 认不出返回 None。"""
    assert _doris_clause_column("`c1` BIGINT") == "c1"
    assert _doris_clause_column("c1 BIGINT") == "c1"
    assert _doris_clause_column("") is None
    assert _doris_clause_column("`c1`") == "c1"


def test_modify_comment_sync_fragment_has_no_after():
    """★ 注释同步路径生成的片段**不带 AFTER**。

    134 dev 真 Doris 实测: MODIFY COLUMN ... AFTER <不存在的列> -> 拒
    "Column[no_such_col] does not exist" -> 注释同步这条路不能带 AFTER。
    """

    def meta_fetch(target_table, column):
        return {"type": "bigint", "has_default": False,
                "default": None, "comment": "旧注释"}

    def src_fetch(source_table, column):
        return "旧注释"

    stmt = (
        "ALTER TABLE `t1` modify COLUMN `c1` BIGINT DEFAULT NULL "
        "COMMENT '新注释' AFTER `no_such_col`"
    )
    res = _translate(
        stmt, "ods_x_df",
        meta_fetcher=meta_fetch,
        source_comment_fetcher=src_fetch,
        source_table="t1",
    )
    assert "MODIFY COLUMN" in res["sql"], res["sql"]
    assert "AFTER" not in res["sql"], res["sql"]
