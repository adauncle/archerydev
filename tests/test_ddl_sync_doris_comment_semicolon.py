"""Doris 路线漏识别 DELETE —— 注释里的分号把语句劈坏 (回归测试)

## 关联: docs/changelogs/2026-11-23_ddl-sync-doris-comment-semicolon.md

核心覆盖:
1. ★ Doris 分支能识别出被注释分号劈坏的 DELETE / ADD COLUMN (生产 wf#5111 / #5040 / #4608 的脱敏版)
2. ★ MySQL 路线**逐字节不变** —— 默认拆法与旧算法逐条相等 (不变量测试)
3. 常规形态 (无注释 / 语句中间有注释 / use 前缀) 两种拆法结果一致
4. 已知边界: 字符串字面量里的分号 —— 两种拆法行为一致 (不掩盖, 也不假装修了)
"""
import re

import pytest

from sql.extensions.ddl_sync.services import sync_trigger as st

pytestmark = pytest.mark.django_db


# ===== 生产原文的脱敏版 (2026-11-20 从 110 prod sql_workflow_content 只读导出; 结构逐条保留, 个人信息已替换为构造值) =====

# wf#5111 —— 本次 bug 的触发工单。注释里有中文分号「优化;已咨询研发」,
# 把 delete from pay_pass_set 劈坏 -> 表名记成「(未识别)」
WF5111 = (
    "-- 审批编号：202601010000000000001,预存交易密码重置，运营系统工号138****0001测试员测试员提交的数据调用、优化;"
    "已咨询研发，无法处理，只能走数据优化审批请审批人批准，谢谢\r\n"
    "delete from\r\n"
    "  pay_pass_set\r\n"
    "where\r\n"
    "  id = 9000000000000000301\r\n"
    "  AND user_id = 757;"
)

# wf#5040 —— 两条 delete, 第一条被劈坏 (只丢掉了后半截, 识别成「不支持」)
WF5040 = (
    "-- 审批编号：202601010000000000002,测试员甲提交的数据调用、优化;"
    "测试员乙 138****0002 无法签署担保协议，担保协议没有签署，要求提交数据优化工单，删掉一个，麻烦处理\r\n"
    "delete from\r\n"
    "  usercenter_protocol_guarantor\r\n"
    "where\r\n"
    "  id = 2303\r\n"
    "  and telphone = '138****0002';\r\n"
    "delete from\r\n"
    "  usercenter_protocol_order\r\n"
    "where\r\n"
    "  id = 9000000000000000302;"
)

# wf#4608 —— ALTER 被劈坏: 注释里的「进站收费站;通行金额;通行流水号 ；」
WF4608 = (
    "-- #23126月展期2.0产品需求，上线\r\n"
    "-- 备注1、修改类型：需求上线；\r\n"
    "-- 备注2、为什么要修改：浙通卡异常通行申诉表 ， 新增3个字段 ， 对应保存浙江接口新增的3个字段数据 。"
    "新增的3个字段为：进站收费站;通行金额;通行流水号 ；\r\n"
    "-- 备注3、表和字段的中文名： 表名【浙通卡异常通行申诉表】，字段名【trans_id 通行流水号】、"
    "【enter_position 进站收费站】、【fee 通行金额】\r\n"
    "ALTER TABLE hly_accesscard.accesscard_ztk_abnormal_appeal \r\n"
    "\tADD COLUMN  trans_id varchar(64) default NULL COMMENT '通行流水号（包内id）',\r\n"
    "\tADD COLUMN  enter_position varchar(128) default NULL COMMENT '进站收费站(入口信息)',\r\n"
    "\tADD COLUMN  fee decimal(16,4) default NULL COMMENT '通行金额';"
)


def _legacy_split(sql_content):
    """修复前的旧实现 (先按 ';' 拆, 后逐行丢注释) —— 用来做「MySQL 路线没变」的不变量断言。"""
    if not sql_content:
        return []
    result = []
    for raw_stmt in sql_content.split(";"):
        cleaned_lines = []
        for line in raw_stmt.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("--") or stripped.startswith("##"):
                continue
            if re.match(r"^\s*use\s+", stripped, re.IGNORECASE):
                continue
            cleaned_lines.append(stripped)
        cleaned = "\n".join(cleaned_lines).strip()
        if not cleaned:
            continue
        result.append(cleaned)
    return result


# ===== 1. Doris 分支: 能识别出被劈坏的语句 =====

def test_doris_detects_delete_in_wf5111():
    """★ wf#5111: Doris 分支必须认出这是 DELETE pay_pass_set。"""
    stmts = st._extract_doris_statements(WF5111)
    assert len(stmts) == 1, "应只产出 1 条语句, 实际 %d 条: %r" % (len(stmts), stmts)
    s = stmts[0]
    assert s["kind"] == "delete", "kind 应为 delete, 实际 %r" % s["kind"]
    assert s["table"] == "pay_pass_set", "表名应解析出, 实际 %r" % s["table"]
    assert s["supported"] is True, "应放行, 实际 %r" % s["supported"]
    assert "id = 9000000000000000301" in s["rest"]


def test_doris_detects_both_deletes_in_wf5040():
    """★ wf#5040: 两条 delete 都要认出来 (修复前第一条被当成不认识的东西)。"""
    stmts = st._extract_doris_statements(WF5040)
    assert len(stmts) == 2, "应产出 2 条语句, 实际 %d 条: %r" % (len(stmts), stmts)
    tables = [s["table"] for s in stmts]
    assert tables == ["usercenter_protocol_guarantor", "usercenter_protocol_order"]
    assert all(s["kind"] == "delete" and s["supported"] for s in stmts)


def test_doris_detects_add_column_in_wf4608():
    """★ wf#4608: ALTER TABLE ... ADD COLUMN 也要认出来。"""
    stmts = st._extract_doris_statements(WF4608)
    assert len(stmts) == 1, "应只产出 1 条语句, 实际 %d 条: %r" % (len(stmts), stmts)
    s = stmts[0]
    assert s["kind"] == "add_column", "kind 应为 add_column, 实际 %r" % s["kind"]
    assert s["table"] == "accesscard_ztk_abnormal_appeal", "表名 %r" % s["table"]
    assert s["supported"] is True
    assert "trans_id" in s["coldef"] and "enter_position" in s["coldef"]


def test_doris_branch_does_not_emit_garbage_statement():
    """★ 注释后半截不能再变成「伪 SQL」被当成一条不认识的话。"""
    stmts = st._extract_doris_statements(WF5111)
    for s in stmts:
        assert s["kind"] != "other", "不该有 other 语句: %r" % s
        assert not s["table"].startswith("已咨询"), "表名不该是注释残骸: %r" % s["table"]


def test_doris_branch_keeps_plain_sql_working():
    """无注释的普通 SQL 行为不变。"""
    stmts = st._extract_doris_statements("delete from t1 where id = 1;")
    assert len(stmts) == 1
    assert stmts[0]["kind"] == "delete" and stmts[0]["table"] == "t1"
    assert stmts[0]["supported"] is True


def test_doris_branch_keeps_add_column_plain_working():
    stmts = st._extract_doris_statements(
        "ALTER TABLE db1.t1 ADD COLUMN c1 int DEFAULT NULL COMMENT 'x';"
    )
    assert len(stmts) == 1
    assert stmts[0]["kind"] == "add_column" and stmts[0]["table"] == "t1"
    assert stmts[0]["supported"] is True


# ===== 2. MySQL 路线: 逐字节不变 =====

def test_mysql_route_default_split_equals_legacy_algorithm():
    """★ 不变量: 默认参数 (MySQL 路线) 的拆法与旧算法逐条相等。"""
    samples = [
        WF5111, WF5040, WF4608,
        "ALTER TABLE t1 ADD COLUMN c1 int;",
        "use db1;\nALTER TABLE t1 ADD COLUMN c1 int;",
        "ALTER TABLE t1\n-- 中间注释\nADD COLUMN c1 int;",
        "delete from t1 where id = 1;",
        "",
        None,
        "## python 风格注释\nALTER TABLE t1 ADD COLUMN c1 int;",
    ]
    for i, s in enumerate(samples):
        assert st._split_statements(s) == _legacy_split(s), "样本 #%d 结果变了" % i


def test_mysql_route_still_misses_wf4608_alter():
    """★ 回归锚点: MySQL 路线当前识别不到 wf#4608 的 ALTER —— 本次**故意不改**这个行为。

    (选项② 才改; 实测该表在 MySQL 库对 id=1 的黑名单里, 改不改都不会同步)
    """
    assert st._extract_all_alters(WF4608) == []
    assert st._extract_all_alters(WF5111) == []
    assert st._extract_all_alters(WF5040) == []


def test_mysql_route_still_extracts_normal_alter():
    """MySQL 路线正常 ALTER 识别不受影响。"""
    alters = st._extract_all_alters("ALTER TABLE db1.t1 ADD COLUMN c1 int;")
    assert len(alters) == 1
    assert alters[0]["table"] == "t1" and alters[0]["db"] == "db1"


def test_mysql_route_call_site_uses_default():
    """★ MySQL 路线的调用点不能传 comment_first=True。"""
    import inspect
    src = inspect.getsource(st._extract_all_alters)
    assert "_split_statements(sql_content)" in src, "MySQL 路线调用点被改了"
    assert "comment_first" not in src


# ===== 3. 常规形态: 两种拆法一致 =====

def test_both_orders_agree_on_plain_sql():
    sql = "ALTER TABLE t1 ADD COLUMN c1 int;\nALTER TABLE t2 ADD COLUMN c2 int;"
    assert st._split_statements(sql) == st._split_statements(sql, comment_first=True)


def test_both_orders_agree_when_comment_inside_statement():
    sql = "ALTER TABLE t1\n-- 这行是注释\nADD COLUMN c1 int;"
    assert st._split_statements(sql) == st._split_statements(sql, comment_first=True)


def test_both_orders_agree_with_use_prefix():
    sql = "use db1;\nALTER TABLE t1 ADD COLUMN c1 int;"
    assert st._split_statements(sql) == st._split_statements(sql, comment_first=True)


def test_both_orders_agree_on_empty():
    for sql in ("", None):
        assert st._split_statements(sql) == []
        assert st._split_statements(sql, comment_first=True) == []


def test_comment_only_sql_yields_nothing():
    sql = "-- 只有注释; 里面有分号\n-- 还有一行\n"
    assert st._split_statements(sql, comment_first=True) == []


# ===== 4. 已知边界 (不掩盖) =====

def test_string_literal_semicolon_known_limit_is_identical_in_both_orders():
    """★ 已知边界: 字符串字面量里的分号, 两种拆法**都会**劈开 —— 行为一致, 本次没修。

    两种拆法一致 => 说明这次改动没有引入新的劈开行为, 也没有假装修好了它。
    """
    sql = "delete from t1 where note = 'a;b';"
    legacy = _legacy_split(sql)
    new = st._split_statements(sql, comment_first=True)
    assert legacy == new, "两种拆法应表现一致 (字面量分号不在本次修复范围)"
    assert len(new) == 2, "字面量里的分号仍会把语句切开 —— 已知边界, 记录在 changelog §4"
