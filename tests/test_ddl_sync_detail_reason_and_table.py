"""源工单详情页跨库同步块 —— 跳过原因 / wf#None / 文案 / 表名 4 处展示缺陷的回归测试

## 关联: docs/changelogs/2026-11-23_ddl-sync-detail-reason-and-table.md

核心覆盖:
1. ★ D1 跳过原因必须渲染 (error_message 不再被吞)
2. ★ D2 target_workflow 为 None 时不能渲染成 "wf#None () -> /"
3. ★ D3 文案要区分「同步判定条数」与「真的生成了几个镜像工单」
4. ★ D4 表名要能解析出来 (UPDATE / DROP / INSERT / CREATE), 含历史脏数据兜底
5. ★ **同步判定零变化** —— 补表名不许影响白/黑名单判定
6. MySQL 路线 / Doris 路线既有识别行为不变
"""
import io
import os

import pytest

from sql.extensions.ddl_sync.services import sync_trigger as ST

pytestmark = pytest.mark.django_db

TEMPLATE_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "sql", "templates", "detail.html",
)

# 生产 wf#5113 的原始 SQL (2026-11-23 从 110 prod 只读导出)
WF5113 = (
    "-- 审批编号：202611201826000392487,程阳提交的数据调用、优化;领导好！客服部同事支撑售后卡签更换的时候，"
    "将两个浙江卡车牌鲁Q100NT黄，苏DFM810黄牌的卡签信息回填我司系统时，填写反了，辛苦研发同事修改成正确的，"
    "鲁Q100NT， 黄牌，最新卡签号： 2505230361008699，3301082504900658苏DFM810 ， 黄牌，最新卡签号： 2510230261029098，"
    "3301012609900206 已告知其后面回填信息时仔细检查，避免此类错误，望领导审批为感！\n"
    "update\n"
    "  accesscard_cardaccount\n"
    "set\n"
    "  vehicle_id = 561629019049623555\n"
    "where\n"
    "  id = 1867106456340332559;\n"
    "update\n"
    "  accesscard_obuinfo\n"
    "set\n"
    "  vehicle_id = 561629019049623555\n"
    "where\n"
    "  id = 1867106456340398095;\n"
    "update\n"
    "  accesscard_cardaccount\n"
    "set\n"
    "  vehicle_id = 1417944875378737160\n"
    "where\n"
    "  id = 1867065181704683535;\n"
    "update\n"
    "  accesscard_obuinfo\n"
    "set\n"
    "  vehicle_id = 1417944875378737160\n"
    "where\n"
    "  id = 1867065181704749071;"
)


# ===== D4: 表名解析 =====

def test_extract_table_from_update():
    assert ST._extract_statement_table(
        "update accesscard_cardaccount set vehicle_id = 1 where id = 2"
    ) == "accesscard_cardaccount"


def test_extract_table_from_update_with_schema():
    assert ST._extract_statement_table(
        "UPDATE `hly_accesscard`.`accesscard_obuinfo` SET vehicle_id = 1 WHERE id = 2"
    ) == "accesscard_obuinfo"


def test_extract_table_from_drop():
    assert ST._extract_statement_table("drop table if exists t_demo") == "t_demo"


def test_extract_table_from_insert():
    assert ST._extract_statement_table("insert into t_demo (a) values (1)") == "t_demo"
    assert ST._extract_statement_table("replace into t_demo (a) values (1)") == "t_demo"


def test_extract_table_from_create():
    assert ST._extract_statement_table("create table t_demo (a int)") == "t_demo"


def test_extract_table_returns_empty_for_unknown():
    assert ST._extract_statement_table("select * from t_demo") == ""
    assert ST._extract_statement_table("") == ""
    assert ST._extract_statement_table(None) == ""


def test_loose_mode_recovers_table_from_dirty_history():
    """★ 历史脏数据: 老代码把注释劈坏后, 中文说明粘在语句前面, 锚定匹配不上。"""
    dirty = (
        "已咨询研发，无法处理，只能走数据优化审批请领导批准，谢谢\n"
        "update\n  accesscard_cardaccount\nset\n  vehicle_id = 1\nwhere\n  id = 2"
    )
    assert ST._extract_statement_table(dirty) == ""          # 写时路径: 锚定, 认不出
    assert ST._extract_statement_table(dirty, loose=True) == "accesscard_cardaccount"


# ===== D4 写时补表名: Doris 分支 =====

def test_doris_branch_now_fills_table_for_update():
    """★ UPDATE 语句的表名要被解析出来 (不再是 '(未识别)')。"""
    stmts = ST._extract_doris_statements(WF5113)
    assert len(stmts) == 4, "应产出 4 条语句, 实际 %d" % len(stmts)
    tables = [s["table"] for s in stmts]
    assert tables == [
        "accesscard_cardaccount",
        "accesscard_obuinfo",
        "accesscard_cardaccount",
        "accesscard_obuinfo",
    ], "表名应解析出来, 实际 %r" % tables


def test_doris_branch_update_still_not_supported():
    """★ 同步判定零变化: UPDATE 仍然 unsupported (放行矩阵不动)。"""
    stmts = ST._extract_doris_statements(WF5113)
    assert all(s["supported"] is False for s in stmts)
    assert all(s["kind"] == "other" for s in stmts)
    assert all(s["reason"] for s in stmts), "跳过原因必须写清楚"


def test_doris_branch_delete_and_add_column_unchanged():
    """既有识别行为不变 (DELETE / ADD COLUMN)。"""
    stmts = ST._extract_doris_statements("delete from t1 where id = 1;")
    assert len(stmts) == 1
    assert stmts[0]["kind"] == "delete" and stmts[0]["table"] == "t1"
    assert stmts[0]["supported"] is True

    stmts = ST._extract_doris_statements(
        "ALTER TABLE db1.t1 ADD COLUMN c1 int DEFAULT NULL COMMENT 'x';")
    assert len(stmts) == 1
    assert stmts[0]["kind"] == "add_column" and stmts[0]["table"] == "t1"
    assert stmts[0]["supported"] is True


def test_doris_branch_alter_still_fills_table():
    """ALTER 的表名提取逻辑没被改坏。"""
    stmts = ST._extract_doris_statements("ALTER TABLE t1 DROP COLUMN c1;")
    assert len(stmts) == 1
    assert stmts[0]["table"] == "t1"


def test_mysql_route_alter_extraction_unchanged():
    """MySQL 路线一行未动。"""
    alters = ST._extract_all_alters("ALTER TABLE db1.t1 ADD COLUMN c1 int;")
    assert len(alters) == 1
    assert alters[0]["table"] == "t1" and alters[0]["db"] == "db1"


# ===== D1 / D2 / D3: 模板源码级断言 (防回归) =====

def _template_text():
    with io.open(TEMPLATE_PATH, encoding="utf-8") as f:
        return f.read()


def test_template_renders_real_reason():
    """★ D1: 必须渲染 error_message (真实跳过原因)。"""
    t = _template_text()
    assert "h.error_message" in t, "模板没渲染 error_message -> 真实跳过原因被吞"
    assert "· 原因" in t


def test_template_no_longer_branches_on_target_workflow():
    """★ D2 演进 (E9): view 已过滤掉没生成镜像工单的记录, 模板不再需要分支。

    (2026-11-23 E9: 跨库同步块只展示真的生成了镜像工单的条目 ——
     过滤在 view 层做, 模板里每行必有镜像工单, 分支反而成了噪音来源。)
    """
    t = _template_text()
    assert "{% if h.target_workflow_id %}" not in t, "模板还在按 target_workflow 有无分支"
    assert "未生成镜像工单" not in t
    assert "wf#{{ h.target_workflow_id }}" in t, "必须无条件渲染 wf# 链接"
    assert "wf#None" not in t


def test_template_counts_mirror_workflows_only():
    """★ D3 演进 (E9): view 只传镜像工单, 「共触发 N 个镜像工单」重新变成准确文案。

    (2026-11-23 E9: 过滤掉没生成镜像工单的记录后, N 就是镜像工单数,
     不必再区分「同步判定条数」, 原措辞恢复且准确。)
    """
    t = _template_text()
    assert "共触发 <strong>{{ ddl_sync_as_source|length }}</strong> 个镜像工单" in t, \
        "文案必须是「共触发 N 个镜像工单」"
    assert "条同步判定" not in t, "旧的「条同步判定」文案还在"
    assert "条已生成镜像工单" not in t
    assert "ddl_sync_mirror_count" not in t, "已废弃的 ddl_sync_mirror_count 还在"


def test_template_has_no_assertion_literal():
    """★ HTML 注释会原样输出到页面 —— 注释里写断言要查的字符串会污染整页断言。

    (2026-11-23 同一个坑踩了两次: 修 D2 时注释里写了 'wf#None',
     修 D4 时又写了 '(未识别)' —— 两次都让「整页不再出现 X」的断言反被
     自己的注释绊住, 134 dev 演练和 110 prod 复验各报一次假阴性。)
    """
    t = _template_text()
    for lit in ("wf#None", "(未识别)"):
        assert lit not in t, "模板里有 %r 字面量 (HTML 注释会原样输出到页面)" % lit


def test_view_filters_mirror_workflows_and_falls_back_table_name():
    """view 要过滤掉没生成镜像工单的记录, 并在渲染前兜底补表名。

    (2026-11-23 E9: ddl_sync_mirror_count 被 ddl_sync_block_state 取代)
    """
    vpath = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "sql", "views.py",
    )
    with io.open(vpath, encoding="utf-8") as f:
        v = f.read()
    assert ".exclude(target_workflow_id=None)" in v, "view 没过滤掉没生成镜像工单的"
    assert '"ddl_sync_block_state": ddl_sync_block_state' in v
    assert "ddl_sync_mirror_count" not in v, "已废弃的 ddl_sync_mirror_count 还在"
    assert "_extract_statement_table" in v, "view 没做渲染前表名兜底"
    assert "loose=True" in v
