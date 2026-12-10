# -*- coding: utf-8 -*-
"""大表告警显示的阈值必须与实际判定口径一致 (2026-12-10)

## 关联: docs/changelogs/2026-12-10_big-table-alert-threshold-display-mismatch.md

## 症状
生产 wf#5226 详情页: 「行数 85674 / 数据大小 34.6 MB（阈值: 100000 行 或 100 MB）」
—— 两个阈值都没到, 页面却说"是大表 DDL", 用户完全看不懂。

## 根因
`build_big_table_alert` 回给页面的 `row_threshold` / `size_threshold_mb` 取的是
**DBA-bug-48 之前的旧全局阈值** (10万行 / 100MB), 而实际判定用的是
**风险分档阈值** (COPY 30MB / INPLACE 50MB / INSTANT 无视大小)。
⇒ 显示的那两个数**根本没参与判定**。

## 核心覆盖
1. build_big_table_alert: COPY 类 -> size_threshold_mb = 30 (不是 100), row_threshold = 0
2. build_big_table_alert: INPLACE 类 -> 50; legacy 口径 -> 100000 行 / 100 MB
3. build_big_table_alert: threshold_desc 必须含**实际生效**的阈值数字
4. ★ 回归护栏: alert 里显示的阈值 == evaluate_ddl_risk 实际用的阈值 (逐口径比对)
5. detail.html: 告警块显示「判定依据: ...」, 不再出现「阈值: 100000 行 或 100 MB」
6. detail.html: 多表告警块显示真实 ALTER 条数 (不再永远「共 多条 ALTER」)
"""
import pytest

from sql.extensions.ddl_gh_ost.services import table_risk
from sql.extensions.ddl_gh_ost.services.table_risk import (
    build_big_table_alert,
    evaluate_ddl_risk,
)

MYSQL_8022 = (8, 0, 22)

# 生产 wf#5226 的真实语句 (含 MODIFY COLUMN -> COPY 类)
WF5226_COMMISSION = (
    "ALTER TABLE `hly_etc_agency`.`agency_commission_detail_new`\n"
    "  ADD COLUMN `withdrawable_amount` DECIMAL(16,2) NOT NULL DEFAULT 0.00 COMMENT '可提现金额',\n"
    "  MODIFY COLUMN `settle_status` tinyint NOT NULL DEFAULT 0 COMMENT '结算状态',\n"
    "  ADD COLUMN `settle_rule` tinyint NULL DEFAULT 0 COMMENT '结算规则',\n"
    "  ADD COLUMN `tier_rule_id` BIGINT NULL DEFAULT NULL COMMENT '结算规则表ID'"
)

# 生产实测值: agency_commission_detail_new = 85674 行 / 34.6 MB
COPY_TABLE = {"rows": 85674, "size_bytes": int(34.6 * 1024 * 1024),
              "size_mb": 34.6, "table_name": "t_copy"}
INPLACE_TABLE = {"rows": 60000, "size_bytes": int(60 * 1024 * 1024),
                 "size_mb": 60.0, "table_name": "t_inplace"}


class _FakeInstance:
    id = 999
    instance_name = "fake"


@pytest.fixture
def mocked(monkeypatch):
    """mock 版本 / 表大小, 不碰真库。表大小按表名切换。"""
    monkeypatch.setattr(table_risk, "fetch_mysql_version", lambda instance: MYSQL_8022)

    def _size(instance, db_name, table_name):
        info = dict(COPY_TABLE if "copy" in table_name else INPLACE_TABLE)
        info["table_name"] = table_name
        return info

    monkeypatch.setattr(table_risk, "fetch_table_size", _size)
    return _size


# ===========================================================================
# A. 告警字典的阈值字段 = 实际生效口径
# ===========================================================================
def test_copy_alert_uses_copy_threshold_not_legacy(mocked):
    """★ COPY 类: size_threshold_mb 必须是 30 (COPY 阈值), 不能是 100 (旧全局阈值)。"""
    alert = build_big_table_alert(
        _FakeInstance(), "hly_etc_agency", "t_copy", WF5226_COMMISSION)

    assert alert is not None, "34.6MB 的 COPY 类操作必须产 alert"
    assert alert["threshold_source"] == "copy", alert
    assert alert["size_threshold_mb"] == 30, \
        "显示的字节阈值必须是实际生效的 COPY 阈值 30MB, 实际 %s" % alert["size_threshold_mb"]
    assert alert["row_threshold"] == 0, \
        "非 legacy 口径不按行数判, 行数阈值应为 0, 实际 %s" % alert["row_threshold"]


def test_inplace_alert_uses_inplace_threshold(mocked):
    """★ INPLACE 类: 阈值 50MB。"""
    sql = "ALTER TABLE t_inplace ADD INDEX idx_x (col_x)"
    alert = build_big_table_alert(_FakeInstance(), "db1", "t_inplace", sql)

    assert alert is not None
    assert alert["threshold_source"] == "inplace", alert
    assert alert["size_threshold_mb"] == 50, alert


def test_legacy_mode_alert_keeps_legacy_thresholds(mocked, monkeypatch):
    """legacy 口径 (byte_based_enabled=False) 才用行数+字节双阈值。

    注意 legacy 阈值更高 (10万行 / 100MB), 所以必须造一张**超过** legacy 阈值的表,
    否则根本不会产 alert (判定逻辑本身没问题)。
    """
    monkeypatch.setattr(table_risk, "byte_based_enabled", lambda: False)
    monkeypatch.setattr(
        table_risk, "fetch_table_size",
        lambda instance, db, table: {
            "rows": 150000, "size_bytes": 150 * 1024 * 1024,
            "size_mb": 150.0, "table_name": table,
        },
    )

    sql = "ALTER TABLE t_copy MODIFY COLUMN c int NOT NULL"
    alert = build_big_table_alert(_FakeInstance(), "db1", "t_copy", sql)

    assert alert is not None
    assert alert["threshold_source"] == "legacy", alert
    assert alert["row_threshold"] == 100000, alert
    assert alert["size_threshold_mb"] == 100, alert
    assert "旧阈值口径" in alert["threshold_desc"], alert["threshold_desc"]


def test_legacy_mode_small_table_produces_no_alert(mocked, monkeypatch):
    """legacy 口径下没到 10万行/100MB 的表本来就不告警 (判定口径自洽, 不是 bug)。"""
    monkeypatch.setattr(table_risk, "byte_based_enabled", lambda: False)

    sql = "ALTER TABLE t_copy MODIFY COLUMN c int NOT NULL"
    alert = build_big_table_alert(_FakeInstance(), "db1", "t_copy", sql)

    assert alert is None, "85674 行 / 34.6MB 在 legacy 口径 (10万行/100MB) 下不该告警"


def test_alert_desc_contains_effective_threshold(mocked):
    """★ threshold_desc 必须含实际生效的阈值数字 + 本表实测值。"""
    alert = build_big_table_alert(
        _FakeInstance(), "hly_etc_agency", "t_copy", WF5226_COMMISSION)

    desc = alert["threshold_desc"]
    assert "COPY 类操作" in desc, desc
    assert "30 MB" in desc, "口径描述必须写清实际阈值 30MB, 实际: %s" % desc
    assert "34.6 MB" in desc, "口径描述要带本表实测大小, 实际: %s" % desc
    assert "100 MB" not in desc, "口径描述里不能出现不参与判定的旧阈值, 实际: %s" % desc


def test_alert_desc_for_degraded_case(mocked, monkeypatch):
    """查不到表信息 -> 保守走 gh-ost, 口径描述要说清"无法预判"。"""
    monkeypatch.setattr(table_risk, "fetch_table_size", lambda *a, **k: None)

    alert = build_big_table_alert(
        _FakeInstance(), "hly_etc_agency", "t_copy", WF5226_COMMISSION)

    assert alert is not None
    assert "无法预判" in alert["threshold_desc"], alert["threshold_desc"]


# ===========================================================================
# B. ★ 回归护栏: 显示的阈值 == 实际判定用的阈值
# ===========================================================================
@pytest.mark.parametrize("sql,table,expect_source", [
    (WF5226_COMMISSION, "t_copy", "copy"),
    ("ALTER TABLE t_inplace ADD INDEX idx_x (col_x)", "t_inplace", "inplace"),
    ("ALTER TABLE t_copy MODIFY COLUMN c int NOT NULL", "t_copy", "copy"),
])
def test_displayed_threshold_equals_decision_threshold(mocked, sql, table, expect_source):
    """★ 告警里显示的阈值, 必须**逐字等于** evaluate_ddl_risk 实际用的那个。"""
    decision = evaluate_ddl_risk(_FakeInstance(), "db1", table, sql)
    alert = build_big_table_alert(_FakeInstance(), "db1", table, sql)

    assert decision["use_ghost"] is True
    assert alert is not None
    assert decision["threshold_source"] == expect_source, decision
    assert alert["threshold_source"] == decision["threshold_source"], \
        "告警的 threshold_source 必须与判定一致"
    assert alert["size_threshold_mb"] == decision["threshold_mb"], \
        "显示的字节阈值 %s != 判定用的 %s" % (
            alert["size_threshold_mb"], decision["threshold_mb"])
    assert str(decision["threshold_mb"]) in alert["threshold_desc"], \
        "口径描述里必须出现判定用的阈值数字: %s" % alert["threshold_desc"]


def test_alert_threshold_is_not_the_old_global_default(mocked):
    """★ 护栏: 告警的字节阈值不能再是旧的全局默认值 100MB (除非 legacy 口径)。"""
    alert = build_big_table_alert(
        _FakeInstance(), "hly_etc_agency", "t_copy", WF5226_COMMISSION)

    assert alert["size_threshold_mb"] != table_risk.DEFAULT_SIZE_THRESHOLD_MB, \
        "非 legacy 口径不能显示旧的全局默认阈值 100MB"


# ===========================================================================
# C. 页面渲染
# ===========================================================================
@pytest.fixture
def page_scene(db, settings, monkeypatch):
    """造一个会触发大表告警的工单 (2 条 ALTER -> 多表告警块)。"""
    from sql.models import Instance, ResourceGroup, SqlWorkflow, SqlWorkflowContent, Users
    from sql.extensions.ddl_gh_ost import views as ghost_views

    settings.CUSTOM_GH_OST_ENABLED = True

    # lazy auto-enable 会真连库 -> 隔离
    monkeypatch.setattr(
        ghost_views, "_enable_ghost_for_workflow",
        lambda workflow, created_by: {"ok": True, "passed": True, "tasks": [],
                                      "summary": "unit-test"},
    )

    inst, _ = Instance.objects.get_or_create(
        instance_name="bigtable threshold instance",
        defaults=dict(type="master", db_type="mysql", host="127.0.0.1",
                      port=1, user="root", password=""),
    )
    grp, _ = ResourceGroup.objects.get_or_create(
        group_name="bigtable threshold group", defaults=dict(group_parent_id=0),
    )
    su = Users.objects.create_superuser(
        username="bigtable_threshold_admin", password="bt_threshold_pwd",
        email="bt@test.local",
    )
    wf = SqlWorkflow.objects.create(
        workflow_name="bigtable threshold wf", group_id=grp.group_id,
        group_name=grp.group_name, instance=inst, db_name="hly_etc_agency",
        syntax_type=1, engineer=su.username, engineer_display=su.username,
        audit_auth_groups="1", status="workflow_manreviewing",
        is_backup=True, enable_gh_ost=True, gh_ost_mode="smart",
    )
    SqlWorkflowContent.objects.create(
        workflow=wf,
        sql_content=(
            "ALTER TABLE `hly_etc_agency`.`agency_commission_detail_new`\n"
            "  MODIFY COLUMN `settle_status` tinyint NOT NULL DEFAULT 0;\n"
            "ALTER TABLE `hly_etc_agency`.`agency_reward_detail_new`\n"
            "  MODIFY COLUMN `settle_status` tinyint NOT NULL DEFAULT 0"
        ),
        review_content="[]", execute_result="",
    )
    return {"su": su, "wf": wf}


def test_detail_page_shows_effective_criterion_not_old_threshold(page_scene, monkeypatch):
    """★ 详情页: 显示「判定依据: ...实际阈值」, 不再显示旧阈值数字。"""
    from django.test import Client
    from sql.extensions.ddl_gh_ost.services import table_risk as tr

    fake_alert = {
        "table_name": "agency_commission_detail_new",
        "rows": 85674, "size_mb": 34.6,
        "row_threshold": 0, "size_threshold_mb": 30,
        "threshold_desc": "COPY 类操作（MODIFY/CHANGE 会重建整表并锁写阻塞业务），阈值 30 MB；本表 34.6 MB >= 30 MB",
        "risk_level": "copy", "threshold_mb": 30, "threshold_source": "copy",
        "reason": "COPY 类操作，34.6MB ≥ 30MB → 走 gh-ost",
        "degraded": False, "version": "8.0.22",
    }
    monkeypatch.setattr(tr, "build_big_table_alert", lambda **kw: dict(fake_alert))

    client = Client()
    client.force_login(page_scene["su"])
    resp = client.get("/detail/%s/" % page_scene["wf"].id)
    assert resp.status_code == 200, resp.status_code
    html = resp.content.decode("utf-8", "replace")

    assert "判定依据:" in html, "详情页必须显示「判定依据」"
    assert "阈值 30 MB" in html, "详情页必须显示实际生效的 30MB 阈值"
    assert "阈值: 100000 行 或 100 MB" not in html, \
        "详情页不能再显示不参与判定的旧阈值"
    assert "34.6 MB" in html, "详情页要显示本表实测大小"


def test_detail_page_shows_real_alter_count(page_scene, monkeypatch):
    """★ 多表告警块显示真实 ALTER 条数 (不再永远「共 多条 ALTER」)。"""
    from django.test import Client
    from sql.extensions.ddl_gh_ost.services import table_risk as tr

    fake_alert = {
        "table_name": "t", "rows": 1, "size_mb": 1.0,
        "row_threshold": 0, "size_threshold_mb": 30,
        "threshold_desc": "COPY 类操作，阈值 30 MB；本表 34.6 MB >= 30 MB",
        "risk_level": "copy", "threshold_mb": 30, "threshold_source": "copy",
        "reason": "x", "degraded": False, "version": "8.0.22",
    }
    monkeypatch.setattr(tr, "build_big_table_alert", lambda **kw: dict(fake_alert))

    client = Client()
    client.force_login(page_scene["su"])
    resp = client.get("/detail/%s/" % page_scene["wf"].id)
    html = resp.content.decode("utf-8", "replace")

    assert resp.context["alter_count"] == 2, \
        "alter_count 必须是真的 ALTER 条数, 实际 %s" % resp.context.get("alter_count")
    assert "共 2 条 ALTER" in html, "多表告警块要显示真实条数"
    assert "共 多条 ALTER" not in html, "不能再显示「共 多条 ALTER」"


def test_detail_page_multi_table_rows_carry_criterion(page_scene, monkeypatch):
    """★ 多表告警块每一行都带自己的判定依据。"""
    from django.test import Client
    from sql.extensions.ddl_gh_ost.services import table_risk as tr

    fake_alert = {
        "table_name": "t", "rows": 1, "size_mb": 1.0,
        "row_threshold": 0, "size_threshold_mb": 30,
        "threshold_desc": "COPY 类操作，阈值 30 MB；本表 34.6 MB >= 30 MB",
        "risk_level": "copy", "threshold_mb": 30, "threshold_source": "copy",
        "reason": "x", "degraded": False, "version": "8.0.22",
    }
    monkeypatch.setattr(tr, "build_big_table_alert", lambda **kw: dict(fake_alert))

    client = Client()
    client.force_login(page_scene["su"])
    resp = client.get("/detail/%s/" % page_scene["wf"].id)
    html = resp.content.decode("utf-8", "replace")

    assert len(resp.context["big_tables"]) == 2, resp.context["big_tables"]
    # 3 处 = 单表告警块 1 条 + 多表告警块每行 1 条 (2 张表)
    assert html.count("判定依据: COPY 类操作") == 3, \
        "单表块 1 条 + 多表块 2 行, 各带一条判定依据"
