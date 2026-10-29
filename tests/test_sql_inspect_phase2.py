"""RaccoonX 巡检 Phase 2 —— 指标采集 / 趋势分析 / 基线配置 / 巡检项配置 单测。

## CUSTOM-MODIFIED: RaccoonX 接入 Archery Phase 2 @ 2026-10-29 @ mavis
## 关联 changelog: docs/changelogs/2026-10-29_sql-inspect-phase2-metric-trend-baseline.md

覆盖:
1.  指标采集器 —— 逐项降级 / 单项失败不阻断 / 全空不落库
2.  趋势聚合 —— 分数趋势(来自 InspectTask) + 指标趋势(来自 InspectMetric)
3.  图表构建 —— pyecharts 出图 / 无数据不出图
4.  基线代理 —— 白名单字段 / 客户端过滤 db_type
5.  巡检项代理 —— 模板树 / 写操作需要管理员会话
6.  rx_admin —— 凭据来源优先级 / 未配凭据降级只读
7.  视图权限 —— 趋势/基线/巡检项页面的可见性与写操作守卫
8.  定时指标采集 —— 范围限定在"已纳入巡检管理的实例"
"""

import json
from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied
from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone

from sql.extensions.sql_inspect import views as si_views
from sql.extensions.sql_inspect.models import InspectMetric, InspectTask
from sql.extensions.sql_inspect.services import (
    baseline_client,
    metrics_collector,
    query_config_client,
    rx_admin,
    trend as si_trend,
)
from sql.extensions.sql_inspect.services import charts as si_charts
from sql.models import Instance, Users

pytestmark = pytest.mark.django_db


# ===========================================================================
# fixtures / helpers
# ===========================================================================

def _mk_instance(name="inst1"):
    return Instance.objects.create(
        instance_name=name, type="master", db_type="mysql",
        host="127.0.0.1", port=3306, user="u", password="p",
    )


def _mk_user(username="u1", superuser=False):
    if superuser:
        return Users.objects.create_superuser(
            username=username, password="pwd", email="%s@test.local" % username,
        )
    return Users.objects.create_user(
        username=username, password="pwd", email="%s@test.local" % username,
    )


def _mk_task(instance, user, score=80, status="success"):
    now = timezone.now()
    return InspectTask.objects.create(
        instance=instance,
        created_by=user,
        status=status,
        health_score=score,
        risk_high=1, risk_medium=2, risk_low=3, risk_info=4,
        created_at=now,
    )


class _FakeCursor:
    """模拟 pymysql cursor。rows_by_sql 决定每条 SQL 返回什么。

    ⚠️ fetchall 必须返回**最近一次 execute** 的结果 ——
    真实 cursor 就是这个语义。之前写成"遍历 dict 找第一个已执行的 sql",
    导致执行完 SHOW GLOBAL VARIABLES 后仍返回 STATUS 的行 (假件坑)。
    """

    def __init__(self, rows_by_sql, fail_on=()):
        self.rows_by_sql = rows_by_sql
        self.fail_on = fail_on
        self.executed = []
        self._last_rows = []

    def execute(self, sql, args=None):
        self.executed.append(sql)
        for key in self.fail_on:
            if key in sql:
                raise RuntimeError("模拟失败: %s" % key)
        rows = self.rows_by_sql.get(sql)
        if rows is None:
            for key, value in self.rows_by_sql.items():
                if key in sql:
                    rows = value
                    break
        self._last_rows = rows or []

    def fetchall(self):
        return list(self._last_rows)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _FakeConn:
    def __init__(self, cursor):
        self._cursor = cursor
        self.closed = False

    def cursor(self):
        return self._cursor

    def close(self):
        self.closed = True


# ===========================================================================
# 1. 指标采集器
# ===========================================================================

def test_collect_metrics_reads_status_and_variables(monkeypatch):
    """正常路径: SHOW GLOBAL STATUS / VARIABLES 的值要正确落到字段上。"""
    inst = _mk_instance()
    cur = _FakeCursor({
        "SHOW GLOBAL STATUS": [
            {"Variable_name": "THREADS_CONNECTED", "Value": "7"},
            {"Variable_name": "THREADS_RUNNING", "Value": "2"},
            {"Variable_name": "MAX_USED_CONNECTIONS", "Value": "30"},
            {"Variable_name": "UPTIME", "Value": "3600"},
            {"Variable_name": "QUESTIONS", "Value": "1000"},
            {"Variable_name": "QUERIES", "Value": "2000"},
            {"Variable_name": "SLOW_QUERIES", "Value": "5"},
            {"Variable_name": "TABLE_LOCKS_WAITED", "Value": "3"},
        ],
        "SHOW GLOBAL VARIABLES": [
            {"Variable_name": "max_connections", "Value": "100"},
            {"Variable_name": "innodb_buffer_pool_size", "Value": "134217728"},
        ],
    })
    conn = _FakeConn(cur)
    monkeypatch.setattr(
        "sql.extensions.sql_inspect.services.credentials.connect_instance",
        lambda instance, database=None: conn,
    )

    data = metrics_collector.collect_metrics(inst)

    assert data["threads_connected"] == 7
    assert data["threads_running"] == 2
    assert data["max_used_connections"] == 30
    assert data["max_connections"] == 100
    assert data["connection_usage_pct"] == 30.0
    assert data["uptime_seconds"] == 3600
    assert data["slow_queries"] == 5
    assert data["buffer_pool_size"] == 134217728
    assert conn.closed is True


def test_collect_metrics_degrades_one_item_without_blocking(monkeypatch):
    """核心纪律: 单个数据源失败只记 errors, 其他项照常采到。"""
    inst = _mk_instance()
    cur = _FakeCursor(
        rows_by_sql={
            "SHOW GLOBAL STATUS": [
                {"Variable_name": "THREADS_CONNECTED", "Value": "5"},
            ],
            "SHOW GLOBAL VARIABLES": [
                {"Variable_name": "max_connections", "Value": "50"},
            ],
        },
        fail_on=("sys.host_summary", "sys.schema_table_lock_waits"),
    )
    monkeypatch.setattr(
        "sql.extensions.sql_inspect.services.credentials.connect_instance",
        lambda instance, database=None: _FakeConn(cur),
    )

    data = metrics_collector.collect_metrics(inst)

    # 没被影响的项照常拿到
    assert data["threads_connected"] == 5
    assert data["max_connections"] == 50
    # 失败的项是 None (降级)
    assert data["statements"] is None
    assert data["lock_waits"] is None
    # 且留了痕
    assert data["errors"], "失败的项必须记进 errors"
    assert any("sys.host_summary" in e["source"] for e in data["errors"])


def test_collect_metrics_connection_failure_returns_errors(monkeypatch):
    """连不上时返回 errors, **不抛异常**。"""
    inst = _mk_instance()

    def _boom(instance, database=None):
        raise RuntimeError("连不上")

    monkeypatch.setattr(
        "sql.extensions.sql_inspect.services.credentials.connect_instance", _boom,
    )
    data = metrics_collector.collect_metrics(inst)
    assert data["errors"]
    assert data["threads_connected"] is None


def test_save_metrics_skips_when_all_none(monkeypatch):
    """全空不落库 (避免污染趋势)。"""
    inst = _mk_instance()
    user = _mk_user()
    monkeypatch.setattr(
        "sql.extensions.sql_inspect.services.metrics_collector.collect_metrics",
        lambda instance: {
            "threads_connected": None, "threads_running": None,
            "max_used_connections": None, "max_connections": None,
            "connection_usage_pct": None, "uptime_seconds": None,
            "questions": None, "queries": None, "slow_queries": None,
            "table_locks_waited": None, "statements": None,
            "statement_avg_latency": None, "table_scans": None,
            "file_ios": None, "file_io_latency": None,
            "memory_current_bytes": None, "memory_total_allocated": None,
            "buffer_pool_size": None, "buffer_pool_used_pct": None,
            "db_size_mb": None, "table_count": None,
            "lock_waits": None, "innodb_lock_waits": None,
            "errors": [{"source": "x", "error": "y"}], "extra": {},
        },
    )
    assert metrics_collector.save_metrics(inst) is None
    assert InspectMetric.objects.count() == 0


def test_collect_metrics_handles_camel_case_status_names(monkeypatch):
    """⚠️ 回归: `SHOW GLOBAL STATUS` 的变量名是**驼峰**, 不是全大写。

    真跑踩到的坑 (MySQL 8.0.22 实测):
        Threads_connected / Max_used_connections / Uptime
    按全大写查 → 一条都取不到 → 表现为"连接数恒为空, 使用率算不出来"。
    (全大写的是 performance_schema.global_status 的列名, 不是 SHOW 的输出)
    """
    inst = _mk_instance()
    cur = _FakeCursor({
        "SHOW GLOBAL STATUS": [
            {"Variable_name": "Threads_connected", "Value": "7"},
            {"Variable_name": "Threads_running", "Value": "2"},
            {"Variable_name": "Max_used_connections", "Value": "30"},
            {"Variable_name": "Uptime", "Value": "3600"},
            {"Variable_name": "Innodb_buffer_pool_bytes_data", "Value": "67108864"},
        ],
        "SHOW GLOBAL VARIABLES": [
            {"Variable_name": "max_connections", "Value": "100"},
            {"Variable_name": "innodb_buffer_pool_size", "Value": "134217728"},
        ],
    })
    monkeypatch.setattr(
        "sql.extensions.sql_inspect.services.credentials.connect_instance",
        lambda instance, database=None: _FakeConn(cur),
    )

    data = metrics_collector.collect_metrics(inst)
    assert data["threads_connected"] == 7
    assert data["threads_running"] == 2
    assert data["max_used_connections"] == 30
    assert data["uptime_seconds"] == 3600
    assert data["connection_usage_pct"] == 30.0
    # 缓冲池占用率 = 64MB / 128MB = 50%
    assert data["buffer_pool_used_pct"] == 50.0


def test_collect_metrics_parses_units_in_host_summary(monkeypatch):
    """⚠️ 回归: sys.host_summary 的延迟/内存列是**带单位的字符串**。

    真跑实测 (MySQL 8.0.22):
        statement_avg_latency = '439.87 us'   ← 不是数字!
        file_io_latency      = '56.77 s'
        current_memory       = '2.38 GiB'
        statements           = Decimal('755008')  ← 这个才是 Decimal
    直接 float() 会 ValueError → 指标恒为空。
    """
    inst = _mk_instance()
    cur = _FakeCursor({
        "SHOW GLOBAL STATUS": [
            {"Variable_name": "Threads_connected", "Value": "5"},
        ],
        "SHOW GLOBAL VARIABLES": [
            {"Variable_name": "max_connections", "Value": "50"},
        ],
        "SELECT * FROM sys.host_summary LIMIT 1": [
            {
                "host": "127.0.0.1",
                "statements": "755008",
                "statement_avg_latency": "439.87 us",
                "table_scans": "99000",
                "file_ios": "133583",
                "file_io_latency": "56.77 s",
                "current_memory": "2.38 GiB",
                "total_memory_allocated": "116.21 GiB",
            },
        ],
    })
    monkeypatch.setattr(
        "sql.extensions.sql_inspect.services.credentials.connect_instance",
        lambda instance, database=None: _FakeConn(cur),
    )

    data = metrics_collector.collect_metrics(inst)
    assert data["statement_avg_latency"] == pytest.approx(439.87e-6)
    assert data["file_io_latency"] == pytest.approx(56.77)
    assert data["memory_current_bytes"] == pytest.approx(2.38 * 1024 ** 3)
    assert data["memory_total_allocated"] == pytest.approx(116.21 * 1024 ** 3)
    assert data["statements"] == 755008
    assert data["file_ios"] == 133583


def test_collect_metrics_handles_decimal_values(monkeypatch):
    """⚠️ 回归: DECIMAL 列返回 Decimal 对象, 不能直接进 JSONField。

    真跑踩到的坑: `sys.host_summary.statement_avg_latency` 是 DECIMAL,
    pymysql 返回 Decimal → 落库炸 (Object of type Decimal is not JSON serializable)
    → 被上层 try 吞掉 → 表面现象是"巡检成功但一条指标都没落"。
    """
    import decimal

    inst = _mk_instance()
    cur = _FakeCursor({
        "SHOW GLOBAL STATUS": [
            {"Variable_name": "THREADS_CONNECTED", "Value": "5"},
        ],
        "SHOW GLOBAL VARIABLES": [
            {"Variable_name": "max_connections", "Value": "50"},
        ],
        "SELECT * FROM sys.host_summary LIMIT 1": [
            {
                "host": "127.0.0.1",
                "statements": 100,
                # ← 真跑就是这个类型: Decimal, 不是 float
                "statement_avg_latency": decimal.Decimal("0.0123456789"),
                "table_scans": 3,
                "file_ios": 9,
                "file_io_latency": decimal.Decimal("1.5"),
                "current_memory": 1024,
                "total_memory_allocated": 2048,
            },
        ],
    })
    monkeypatch.setattr(
        "sql.extensions.sql_inspect.services.credentials.connect_instance",
        lambda instance, database=None: _FakeConn(cur),
    )

    data = metrics_collector.collect_metrics(inst)

    # 值本身被正确转成 float
    assert data["statement_avg_latency"] == pytest.approx(0.0123456789)
    assert isinstance(data["file_io_latency"], float)

    # extra 必须能 JSON 序列化 (Decimal 已转成 float)
    import json as _json
    encoded = _json.dumps(data["extra"], ensure_ascii=False)
    assert "statement_avg_latency" in encoded
    assert "Decimal" not in encoded


def test_save_metrics_creates_row(monkeypatch):
    inst = _mk_instance()
    user = _mk_user()
    task = _mk_task(inst, user)
    payload = {
        "threads_connected": 3, "threads_running": 1,
        "max_used_connections": 9, "max_connections": 100,
        "connection_usage_pct": 9.0, "uptime_seconds": 60,
        "questions": 1, "queries": 2, "slow_queries": 0,
        "table_locks_waited": 0, "statements": 2,
        "statement_avg_latency": 0.1, "table_scans": 1,
        "file_ios": 3, "file_io_latency": 0.2,
        "memory_current_bytes": 100, "memory_total_allocated": 200,
        "buffer_pool_size": 1000, "buffer_pool_used_pct": 20.0,
        "db_size_mb": 5.0, "table_count": 2,
        "lock_waits": 0, "innodb_lock_waits": 0,
        "errors": [{"source": "sys.host_summary", "error": "不存在"}],
        "extra": {},
    }
    monkeypatch.setattr(
        "sql.extensions.sql_inspect.services.metrics_collector.collect_metrics",
        lambda instance: dict(payload),
    )
    metric = metrics_collector.save_metrics(inst, task=task)
    assert metric is not None
    assert metric.task_id == task.id
    assert metric.threads_connected == 3
    assert metric.errors, "降级留痕要落库"


# ===========================================================================
# 2. 趋势聚合
# ===========================================================================

def test_score_trend_from_tasks():
    """分数趋势走 InspectTask (零新增数据通道)。"""
    inst = _mk_instance()
    user = _mk_user()
    _mk_task(inst, user, score=90)
    _mk_task(inst, user, score=70)

    result = si_trend.get_score_trend(inst, days=30)
    assert result["count"] == 2
    assert [p["score"] for p in result["points"]] == [90, 70]
    assert result["points"][0]["high"] == 1


def test_score_trend_excludes_failed_tasks():
    """失败的巡检不该进分数曲线。"""
    inst = _mk_instance()
    user = _mk_user()
    _mk_task(inst, user, score=90, status="failed")
    result = si_trend.get_score_trend(inst, days=30)
    assert result["count"] == 0


def test_score_trend_respects_days_window():
    inst = _mk_instance()
    user = _mk_user()
    old = _mk_task(inst, user)
    InspectTask.objects.filter(pk=old.pk).update(
        created_at=timezone.now() - timedelta(days=60),
    )
    result = si_trend.get_score_trend(inst, days=30)
    assert result["count"] == 0


def test_metric_trend_from_metrics():
    inst = _mk_instance()
    InspectMetric.objects.create(
        instance=inst, threads_connected=10, connection_usage_pct=5.0,
    )
    InspectMetric.objects.create(
        instance=inst, threads_connected=20, connection_usage_pct=9.0,
    )
    result = si_trend.get_metric_trend(inst, days=30)
    assert result["count"] == 2
    assert [p["threads_connected"] for p in result["points"]] == [10, 20]


def test_overview_coverage_counts_non_null():
    """coverage 用来决定图例里哪些线有数据。"""
    inst = _mk_instance()
    InspectMetric.objects.create(instance=inst, threads_connected=10)
    overview = si_trend.get_instance_overview(inst, days=30)
    assert overview["coverage"]["threads_connected"] == 1
    assert overview["coverage"]["db_size_mb"] == 0


def test_metric_fields_cover_model_fields():
    """指标字典要覆盖 InspectMetric 上的实际指标字段 (防漏)。"""
    model_fields = {
        f.name for f in InspectMetric._meta.get_fields()
        if hasattr(f, "attname") and f.name not in ("id", "instance", "task", "collected_at")
    }
    declared = set(si_trend.METRIC_KEYS)
    # 模型上多出来的只能是 errors/extra 这类非指标字段
    extra = model_fields - declared
    assert extra <= {"errors", "extra"}, "指标字典漏了: %s" % (extra - {"errors", "extra"})


# ===========================================================================
# 3. 图表
# ===========================================================================

def test_build_charts_with_data():
    inst = _mk_instance()
    user = _mk_user()
    _mk_task(inst, user, score=88)
    InspectMetric.objects.create(instance=inst, threads_connected=11)

    overview = si_trend.get_instance_overview(inst, days=30)
    charts = si_charts.build_overview_charts(overview)
    assert charts["score"], "有分数就该出图"
    assert charts["risk"], "有风险数就该出图"
    assert charts["groups"], "有指标就该出图"
    assert "连接" in charts["groups"]


def test_build_charts_without_data_returns_empty():
    """没数据不出图 (页面显示空状态, 不出空白框)。"""
    inst = _mk_instance()
    overview = si_trend.get_instance_overview(inst, days=30)
    charts = si_charts.build_overview_charts(overview)
    assert charts["score"] == ""
    assert charts["risk"] == ""
    assert charts["groups"] == {}


def test_charts_use_local_static_host():
    """离线可用: 必须指向本地 static, 不能是公网 CDN。"""
    assert si_charts.CurrentConfig.ONLINE_HOST == "/static/echarts/"


# ===========================================================================
# 4. 基线代理
# ===========================================================================

class _FakeClient:
    def __init__(self, payload=None):
        self.payload = payload if payload is not None else {"data": []}
        self.calls = []

    def _request(self, method, path, json_body=None, retries=2):
        self.calls.append((method, path, json_body))
        return self.payload


def test_baseline_list_filters_by_db_type():
    """基线清单按 db_type 过滤 (客户端过滤, 上游端点不支持)。"""
    payload = {"data": [
        {"id": 1, "db_type": "mysql", "param_name": "A", "risk_level": "HIGH"},
        {"id": 2, "db_type": "oracle", "param_name": "B", "risk_level": "LOW"},
    ]}
    client = _FakeClient(payload)
    items = baseline_client.list_baselines("mysql", client=client)
    assert len(items) == 1
    assert items[0]["param_name"] == "A"


def test_baseline_update_only_sends_whitelisted_fields():
    """白名单外的字段 (如 query_sql) 不能被透传。"""
    client = _FakeClient({"success": True})
    baseline_client.update_baseline(
        7, {"expected_value": "10", "query_sql": "DROP TABLE x"}, client=client,
    )
    method, path, body = client.calls[0]
    assert method == "PUT"
    assert path == "/api/inspection/baselines/7"
    assert body == {"expected_value": "10"}


def test_baseline_update_rejects_empty_payload():
    client = _FakeClient({"success": True})
    result = baseline_client.update_baseline(7, {}, client=client)
    assert result["success"] is False
    assert not client.calls, "没有可改字段时不该发请求"


def test_baseline_list_handles_bad_payload():
    client = _FakeClient({"unexpected": 1})
    assert baseline_client.list_baselines("mysql", client=client) == []


# ===========================================================================
# 5. 巡检项代理
# ===========================================================================

def test_query_tree_builds_nested_structure():
    client = _FakeClient({"data": []})

    def _request(method, path, json_body=None, retries=2):
        if path == "/api/inspection/templates":
            return {"data": [{"id": 1, "template_name": "MySQL", "db_type": "mysql"}]}
        if path.endswith("/chapters"):
            return {"data": [{"id": 2, "chapter_number": 1, "chapter_title_zh": "连接"}]}
        if path.endswith("/queries"):
            return {"data": [{"id": 3, "query_key": "k", "enabled": 1,
                              "query_description_zh": "说明"}]}
        return {"data": []}

    client._request = _request
    tree = query_config_client.build_query_tree("mysql", client=client)
    assert len(tree) == 1
    assert tree[0]["chapters"][0]["queries"][0]["key"] == "k"
    assert tree[0]["chapters"][0]["queries"][0]["enabled"] is True


def test_set_query_enabled_uses_admin_session(monkeypatch):
    """写操作必须走管理员会话 (普通 API Key 不行, 实测 403)。"""
    seen = {}

    def _admin_request(method, path, json_body=None):
        seen["method"] = method
        seen["path"] = path
        seen["body"] = json_body
        return {"success": True, "message": "查询更新成功"}

    monkeypatch.setattr(
        "sql.extensions.sql_inspect.services.rx_admin.admin_request", _admin_request,
    )
    result = query_config_client.set_query_enabled(9, False)
    assert result["success"] is True
    assert seen["path"] == "/api/inspection/queries/9"
    assert seen["body"] == {"enabled": 0}


def test_set_query_enabled_propagates_admin_error(monkeypatch):
    def _boom(method, path, json_body=None):
        raise rx_admin.RaccoonXAdminError("未配置管理员凭据")

    monkeypatch.setattr(
        "sql.extensions.sql_inspect.services.rx_admin.admin_request", _boom,
    )
    with pytest.raises(rx_admin.RaccoonXAdminError):
        query_config_client.set_query_enabled(9, True)


# ===========================================================================
# 6. rx_admin 凭据来源
# ===========================================================================

def test_admin_creds_from_env(monkeypatch):
    monkeypatch.setattr(
        rx_admin, "_setting",
        lambda name, default="": {
            "CUSTOM_SQL_INSPECT_RX_ADMIN_USER": "admin",
            "CUSTOM_SQL_INSPECT_RX_ADMIN_PASSWORD": "secret",
            "CUSTOM_SQL_INSPECT_RX_ADMIN_PWD_FILE": "",
        }.get(name, default),
    )
    assert rx_admin.get_admin_creds() == ("admin", "secret")
    assert rx_admin.has_admin_creds() is True


def test_admin_creds_from_file(monkeypatch, tmp_path):
    pwd_file = tmp_path / "pwd.txt"
    pwd_file.write_text("fromfile\n", encoding="utf-8")
    monkeypatch.setattr(
        rx_admin, "_setting",
        lambda name, default="": {
            "CUSTOM_SQL_INSPECT_RX_ADMIN_USER": "",
            "CUSTOM_SQL_INSPECT_RX_ADMIN_PASSWORD": "",
            "CUSTOM_SQL_INSPECT_RX_ADMIN_PWD_FILE": str(pwd_file),
        }.get(name, default),
    )
    assert rx_admin.get_admin_creds() == ("admin", "fromfile")


def test_admin_creds_missing_returns_none(monkeypatch):
    monkeypatch.setattr(rx_admin, "_setting", lambda name, default="": default)
    assert rx_admin.get_admin_creds() is None
    assert rx_admin.has_admin_creds() is False


def test_login_admin_raises_when_no_creds(monkeypatch):
    monkeypatch.setattr(rx_admin, "get_admin_creds", lambda: None)
    with pytest.raises(rx_admin.RaccoonXAdminError):
        rx_admin.login_admin()


# ===========================================================================
# 7. 视图权限
# ===========================================================================

def test_trend_view_renders():
    """趋势页能渲染 (无实例时给空状态, 不 500)。"""
    user = _mk_user(superuser=True)
    rf = RequestFactory()
    request = rf.get("/sql/inspect/trend/")
    request.user = user
    resp = si_views.trend(request)
    assert resp.status_code == 200


def test_trend_view_with_instance_renders_charts():
    """有实例有数据时页面要带出图表 (回归: 曾经因为模板过滤器用错直接 500)。"""
    inst = _mk_instance()
    user = _mk_user(superuser=True)
    _mk_task(inst, user, score=88)
    InspectMetric.objects.create(instance=inst, threads_connected=11)

    rf = RequestFactory()
    request = rf.get("/sql/inspect/trend/", {"instance": str(inst.id)})
    request.user = user
    resp = si_views.trend(request)
    assert resp.status_code == 200
    body = resp.content.decode("utf-8")
    # pyecharts 的输出是 JSON, 中文会被转义成 \uXXXX —— 不能按中文字面量断言
    assert "chart-container" in body, "页面里没有图表容器"
    assert "echarts.init" in body, "页面里没有 echarts 初始化"
    assert r"\u5065\u5eb7\u5206" in body, "缺少健康分图表"   # 健康分
    assert r"\u8fde\u63a5" in body, "缺少连接指标图表"       # 连接


def test_baseline_update_denies_non_admin():
    """非 DBA 不能改基线 → 403。"""
    user = _mk_user()
    rf = RequestFactory()
    request = rf.post("/sql/inspect/api/baseline_update/", {
        "baseline_id": "1", "expected_value": "10",
    })
    request.user = user
    with pytest.raises(PermissionDenied):
        si_views.api_baseline_update(request)


def test_query_toggle_denies_non_admin():
    user = _mk_user()
    rf = RequestFactory()
    request = rf.post("/sql/inspect/api/query_toggle/", {
        "query_id": "1", "enabled": "1",
    })
    request.user = user
    with pytest.raises(PermissionDenied):
        si_views.api_query_toggle(request)


def test_collect_metrics_rejects_invisible_instance(monkeypatch):
    """不存在的实例 → 返回错误而不是采。

    ⚠️ 普通用户没有 `sql_inspect.add_inspecttask` 权限, permission_required 会先抛
    PermissionDenied (这是**正确**的 403 行为), 所以这里用超管走"实例不存在"分支。
    """
    user = _mk_user(superuser=True)
    rf = RequestFactory()
    request = rf.post("/sql/inspect/api/collect_metrics/", {"instance_id": "999"})
    request.user = user
    resp = si_views.api_collect_metrics(request)
    assert resp.status_code == 200
    assert json.loads(resp.content)["status"] == 1


def test_collect_metrics_requires_permission():
    """普通用户没有 add 权限 → PermissionDenied (视图层 403)。"""
    user = _mk_user()
    rf = RequestFactory()
    request = rf.post("/sql/inspect/api/collect_metrics/", {"instance_id": "1"})
    request.user = user
    with pytest.raises(PermissionDenied):
        si_views.api_collect_metrics(request)


# ===========================================================================
# 8. 定时指标采集
# ===========================================================================

def test_collect_all_metrics_only_managed_instances(monkeypatch):
    """只采"已纳入巡检管理"的实例 —— 不碰用户没管的。"""
    managed = _mk_instance("managed")
    unmanaged = _mk_instance("unmanaged")
    user = _mk_user()
    _mk_task(managed, user)

    collected = []

    def _save(instance, task=None):
        collected.append(instance.id)
        return None

    monkeypatch.setattr(
        "sql.extensions.sql_inspect.services.metrics_collector.save_metrics", _save,
    )
    from sql.extensions.sql_inspect import tasks as si_tasks

    stat = si_tasks.collect_all_metrics()
    assert stat["total"] == 1
    assert collected == [managed.id]
    assert unmanaged.id not in collected


def test_collect_all_metrics_no_instances(monkeypatch):
    """没有任何巡检记录时不报错, 直接返回空。"""
    from sql.extensions.sql_inspect import tasks as si_tasks

    stat = si_tasks.collect_all_metrics()
    assert stat == {"total": 0, "ok": 0, "fail": 0}


def test_collect_all_metrics_counts_failures(monkeypatch):
    inst = _mk_instance()
    user = _mk_user()
    _mk_task(inst, user)

    def _boom(instance, task=None):
        raise RuntimeError("采集炸了")

    monkeypatch.setattr(
        "sql.extensions.sql_inspect.services.metrics_collector.save_metrics", _boom,
    )
    from sql.extensions.sql_inspect import tasks as si_tasks

    stat = si_tasks.collect_all_metrics()
    assert stat["fail"] == 1
    assert stat["ok"] == 0


# ===========================================================================
# 9. 路由
# ===========================================================================

def test_phase2_routes_registered():
    """Phase 2 的页面与 API 路由都要在 (少一个就是 NoReverseMatch 500)。"""
    names = [
        "sql_inspect:trend",
        "sql_inspect:baseline_list",
        "sql_inspect:query_config",
        "sql_inspect:api_collect_metrics",
        "sql_inspect:api_baseline_update",
        "sql_inspect:api_query_chapters",
        "sql_inspect:api_query_items",
        "sql_inspect:api_query_toggle",
    ]
    for name in names:
        assert reverse(name), "%s 没有注册" % name
