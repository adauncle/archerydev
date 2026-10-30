"""RaccoonX 巡检 Phase 3 —— 高频采样 + 增量视图 单测。

## CUSTOM-MODIFIED: RaccoonX 接入 Archery Phase 3 @ 2026-10-30 @ mavis
## 关联 changelog: docs/changelogs/2026-10-30_sql-inspect-highfreq-delta-view.md

覆盖:
1.  增量算法 —— 相邻点做差 / 速率用实际跨度 / 采样不均匀 / 计数器归零
2.  三类指标 —— 累计做差 / 瞬时取峰值 / 规模取首尾差
3.  桶大小映射 —— 按回看天数自适应
4.  保留期清理 —— 只删过期数据
5.  并发锁 —— 上一轮没跑完就跳过本轮
6.  视图 —— mode=delta 渲染 / 非法 mode 回退
"""

from datetime import timedelta

import pytest
from django.utils import timezone

from sql.extensions.sql_inspect.models import InspectMetric
from sql.extensions.sql_inspect.services import trend as si_trend
from sql.models import Instance, Users

pytestmark = pytest.mark.django_db


# ===========================================================================
# helpers
# ===========================================================================

def _mk_instance(name="p3_inst"):
    return Instance.objects.create(
        instance_name=name, type="master", db_type="mysql",
        host="127.0.0.1", port=3306, user="u", password="p",
    )


def _mk_user(username="p3_admin", superuser=True):
    if superuser:
        return Users.objects.create_superuser(
            username=username, password="pwd", email="%s@test.local" % username,
        )
    return Users.objects.create_user(
        username=username, password="pwd", email="%s@test.local" % username,
    )


def _base_time():
    """取一个**对齐到整点**的基准时间。

    为什么要对齐: 增量按时间桶聚合, 基准不对齐的话, 同一批测试点可能
    落到两个桶里, 断言就会飘。
    """
    now = timezone.now()
    return now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=2)


def _mk_metric(instance, at, **kwargs):
    """造一条水位快照。

    ⚠️ `collected_at` 是 `auto_now_add=True` —— create() 时传什么都会被覆盖,
       必须 create 之后再用 queryset.update() 改时间, 否则写不出时间序列。
    """
    m = InspectMetric.objects.create(instance=instance, **kwargs)
    InspectMetric.objects.filter(pk=m.pk).update(collected_at=at)
    return m


# ===========================================================================
# 1. 增量算法
# ===========================================================================

def test_delta_trend_no_data():
    inst = _mk_instance()
    delta = si_trend.get_delta_trend(inst, days=30)
    assert delta["count"] == 0
    assert delta["points"] == []
    assert delta["samples"] == 0


def test_delta_trend_single_point_has_no_delta():
    """只有一个采样点 → 算不出增量 (但极值/增长还是有的)。"""
    inst = _mk_instance()
    _mk_metric(inst, _base_time(), queries=1000, threads_connected=7)
    delta = si_trend.get_delta_trend(inst, days=30)
    assert delta["samples"] == 1
    point = delta["points"][0]
    assert "d_queries" not in point, "单点不该有增量"
    assert point["x_threads_connected"] == 7, "单点也该有峰值"


def test_delta_trend_computes_delta_and_rate():
    """3 个点, 每个隔 60 秒, queries 每次 +60 → 增量 120, 速率 1.0/秒。"""
    inst = _mk_instance()
    base = _base_time()
    _mk_metric(inst, base, queries=1000, questions=1000)
    _mk_metric(inst, base + timedelta(seconds=60), queries=1060, questions=1060)
    _mk_metric(inst, base + timedelta(seconds=120), queries=1120, questions=1120)

    delta = si_trend.get_delta_trend(inst, days=30, bucket_minutes=60)
    assert delta["count"] == 1, "3 个点在同一个 1 小时桶里"
    point = delta["points"][0]
    assert point["d_queries"] == 120, "增量 = 1120 - 1000"
    assert point["span"] == 120
    assert abs(point["r_queries"] - 1.0) < 1e-9, "速率 = 120 / 120 秒"
    assert delta["summary"]["d_queries"] == 120


def test_delta_trend_uneven_interval_rate_is_correct():
    """采样间隔不均匀时, 速率仍要用**实际时间跨度**做分母。

    点: t0 / t0+60 / t0+600, queries 0 / 60 / 660
      pair1: dt=60,  d=60
      pair2: dt=540, d=600
    合计: d=660, span=600 → rate = 1.1
    """
    inst = _mk_instance()
    base = _base_time()
    _mk_metric(inst, base, queries=0)
    _mk_metric(inst, base + timedelta(seconds=60), queries=60)
    _mk_metric(inst, base + timedelta(seconds=600), queries=660)

    delta = si_trend.get_delta_trend(inst, days=30, bucket_minutes=60)
    point = delta["points"][0]
    assert point["d_queries"] == 660
    assert point["span"] == 600, "跨度要用实际时间, 不能当成固定 60 秒"
    assert abs(point["r_queries"] - 1.1) < 1e-9


def test_delta_trend_skips_negative_delta():
    """计数器归零 (MySQL 重启) → 差值为负, 必须跳过, 不能污染增量。"""
    inst = _mk_instance()
    base = _base_time()
    _mk_metric(inst, base, queries=1000)
    _mk_metric(inst, base + timedelta(seconds=60), queries=1100)
    _mk_metric(inst, base + timedelta(seconds=120), queries=50)  # 重启归零

    delta = si_trend.get_delta_trend(inst, days=30, bucket_minutes=60)
    point = delta["points"][0]
    assert point["d_queries"] == 100, "归零那一对要跳过, 只剩 100"
    assert point["span"] == 60, "跳过的 pair 不参与跨度计算"


def test_delta_trend_skips_none_values():
    """任一端为 None (该次采集降级丢了这个指标) → 跳过这一对。"""
    inst = _mk_instance()
    base = _base_time()
    _mk_metric(inst, base, queries=1000, slow_queries=None)
    _mk_metric(inst, base + timedelta(seconds=60), queries=1060, slow_queries=3)
    _mk_metric(inst, base + timedelta(seconds=120), queries=1120, slow_queries=None)

    delta = si_trend.get_delta_trend(inst, days=30, bucket_minutes=60)
    point = delta["points"][0]
    assert point["d_queries"] == 120
    assert "d_slow_queries" not in point, "有一端是 None 就不该有慢查询增量"


def test_delta_trend_same_timestamp_skipped():
    """同一时刻重复采样 (dt=0) → 跳过, 不能除零。"""
    inst = _mk_instance()
    base = _base_time()
    _mk_metric(inst, base, queries=1000)
    _mk_metric(inst, base, queries=1100)  # 时间完全一样

    delta = si_trend.get_delta_trend(inst, days=30, bucket_minutes=60)
    point = delta["points"][0]
    assert "d_queries" not in point
    assert "r_queries" not in point


# ===========================================================================
# 2. 三类指标
# ===========================================================================

def test_delta_trend_extremes_take_bucket_max():
    """瞬时量 → 区间峰值 (不是差值)。"""
    inst = _mk_instance()
    base = _base_time()
    _mk_metric(inst, base, threads_connected=10, connection_usage_pct=1.0)
    _mk_metric(inst, base + timedelta(seconds=60), threads_connected=50,
               connection_usage_pct=3.0)
    _mk_metric(inst, base + timedelta(seconds=120), threads_connected=30,
               connection_usage_pct=2.0)

    delta = si_trend.get_delta_trend(inst, days=30, bucket_minutes=60)
    point = delta["points"][0]
    assert point["x_threads_connected"] == 50, "峰值取 max"
    assert point["xn_threads_connected"] == 10, "同时保留 min"
    assert point["x_connection_usage_pct"] == 3.0


def test_delta_trend_growth_takes_first_last_diff():
    """规模量 → 桶内首尾差。"""
    inst = _mk_instance()
    base = _base_time()
    _mk_metric(inst, base, db_size_mb=100.0, table_count=10)
    _mk_metric(inst, base + timedelta(seconds=60), db_size_mb=115.0, table_count=10)
    _mk_metric(inst, base + timedelta(seconds=120), db_size_mb=130.0, table_count=12)

    delta = si_trend.get_delta_trend(inst, days=30, bucket_minutes=60)
    point = delta["points"][0]
    assert point["g_db_size_mb"] == 30.0
    assert point["g_table_count"] == 2


def test_delta_trend_buckets_split_by_bucket_size():
    """不同桶大小 → 不同数量的桶。"""
    inst = _mk_instance()
    base = _base_time()
    for i in range(0, 180, 30):
        _mk_metric(inst, base + timedelta(minutes=i), queries=i * 10)

    small = si_trend.get_delta_trend(inst, days=30, bucket_minutes=60)
    big = si_trend.get_delta_trend(inst, days=30, bucket_minutes=1440)
    assert small["count"] >= big["count"]
    assert small["bucket_minutes"] == 60
    assert big["bucket_minutes"] == 1440


def test_delta_trend_summary_aggregates():
    """区间汇总 → KPI 卡用。"""
    inst = _mk_instance()
    base = _base_time()
    _mk_metric(inst, base, queries=0, slow_queries=0, threads_connected=10)
    _mk_metric(inst, base + timedelta(seconds=60), queries=60, slow_queries=2,
               threads_connected=40)

    delta = si_trend.get_delta_trend(inst, days=30, bucket_minutes=60)
    summary = delta["summary"]
    assert summary["d_queries"] == 60
    assert summary["d_slow_queries"] == 2
    assert summary["x_threads_connected"] == 40
    assert abs(summary["r_queries"] - 1.0) < 1e-9


def test_delta_trend_lifetime_max_is_not_an_interval_peak():
    """max_used_connections 是**自启动以来的历史最大值**, 不能当区间峰值画成曲线。

    画在一起的话, 生产库上历史值(几百)会把区间峰值(几十)压成贴底直线 ——
    真正想看的"这段时间有没有打满"就看不见了。
    """
    inst = _mk_instance()
    base = _base_time()
    _mk_metric(inst, base, threads_connected=5, max_used_connections=800)
    _mk_metric(inst, base + timedelta(seconds=60), threads_connected=20,
               max_used_connections=800)

    delta = si_trend.get_delta_trend(inst, days=30, bucket_minutes=60)
    point = delta["points"][0]
    assert "x_max_used_connections" not in point, "生命周期量不该进区间峰值"
    assert point["x_threads_connected"] == 20, "区间峰值只看这段区间"
    assert delta["summary"]["l_max_used_connections"] == 800, "历史值单独放 summary"


def test_delta_charts_do_not_plot_lifetime_series():
    """增量图里不得出现生命周期序列 (会被审计/验收卡住)。"""
    from sql.extensions.sql_inspect.services import charts as si_charts

    for spec in si_charts.DELTA_CHARTS:
        keys = [s.get("key") for s in spec.get("series") or []]
        assert "x_max_used_connections" not in keys, \
            "连接峰值图里不能画生命周期量: %s" % spec.get("key")


def test_delta_chart_overlapping_series_use_dashed():
    """折线图里数值几乎相同的两条序列必须用虚线区分, 否则后画的把先画的整条盖死。

    柱状图(堆叠)不会互相遮挡, 不受这条约束。
    """
    from sql.extensions.sql_inspect.services import charts as si_charts

    for spec in si_charts.DELTA_CHARTS:
        if spec.get("kind") != "line":
            continue
        series = list(spec.get("series") or [])
        if len(series) < 2:
            continue
        for s in series[1:]:
            assert s.get("style") == "dashed", \
                "%s 的第 2 条序列 %s 要用虚线区分" % (spec.get("key"), s.get("key"))


# ===========================================================================
# 3. 桶大小映射
# ===========================================================================

@pytest.mark.parametrize("days,expected", [
    (1, 5), (7, 15), (30, 60), (90, 180), (180, 360), (365, 1440),
])
def test_auto_bucket_minutes(days, expected):
    assert si_trend.auto_bucket_minutes(days) == expected


def test_auto_bucket_minutes_fallback():
    """超出档位 → 取最接近的 (365 天)。"""
    assert si_trend.auto_bucket_minutes(9999) == 1440
    assert si_trend.auto_bucket_minutes(0) == 5


# ===========================================================================
# 4. 保留期清理
# ===========================================================================

def test_purge_old_metrics_only_deletes_expired():
    from sql.extensions.sql_inspect import tasks as si_tasks

    inst = _mk_instance()
    base = _base_time()
    old = _mk_metric(inst, base - timedelta(days=40), queries=1)
    fresh = _mk_metric(inst, base, queries=2)

    deleted = si_tasks.purge_old_metrics(days=30)
    assert deleted == 1, "只该删过期那条"
    assert not InspectMetric.objects.filter(pk=old.pk).exists()
    assert InspectMetric.objects.filter(pk=fresh.pk).exists()


def test_purge_old_metrics_zero_when_nothing_expired():
    from sql.extensions.sql_inspect import tasks as si_tasks

    inst = _mk_instance()
    _mk_metric(inst, _base_time(), queries=1)
    assert si_tasks.purge_old_metrics(days=30) == 0


def test_metric_retention_days_setting(monkeypatch):
    from sql.extensions.sql_inspect import tasks as si_tasks

    monkeypatch.setattr(
        si_tasks.settings, "CUSTOM_SQL_INSPECT_METRIC_RETENTION_DAYS", 7, raising=False
    )
    assert si_tasks._metric_retention_days() == 7
    monkeypatch.setattr(
        si_tasks.settings, "CUSTOM_SQL_INSPECT_METRIC_RETENTION_DAYS", "坏值", raising=False
    )
    assert si_tasks._metric_retention_days() == 30, "配置坏了要退回默认值"


# ===========================================================================
# 5. 并发锁
# ===========================================================================

def test_collect_all_metrics_skips_when_locked(monkeypatch):
    """上一轮还在跑 → 本轮直接跳过, 不重复采样。"""
    from sql.extensions.sql_inspect import tasks as si_tasks

    calls = []

    def _boom(*a, **kw):
        calls.append(1)
        raise AssertionError("拿到锁时不该走到采集")

    monkeypatch.setattr(si_tasks, "_cache", lambda: _FakeCache(locked=True))
    monkeypatch.setattr(
        "sql.extensions.sql_inspect.services.metrics_collector.save_metrics", _boom
    )
    stat = si_tasks.collect_all_metrics()
    assert stat.get("skipped") is True
    assert not calls


def test_collect_all_metrics_releases_lock(monkeypatch):
    """正常路径下锁必须被释放 (否则第二轮永远跳过)。"""
    from sql.extensions.sql_inspect import tasks as si_tasks

    cache = _FakeCache(locked=False)
    monkeypatch.setattr(si_tasks, "_cache", lambda: cache)
    monkeypatch.setattr(
        "sql.extensions.sql_inspect.services.metrics_collector.save_metrics",
        lambda inst: None,
    )
    si_tasks.collect_all_metrics()
    assert cache.deleted, "锁没释放"


class _FakeCache:
    def __init__(self, locked=False):
        self.locked = locked
        self.deleted = False

    def add(self, key, value, timeout=None):
        if self.locked:
            return False
        self.locked = True
        return True

    def delete(self, key):
        self.deleted = True
        self.locked = False


# ===========================================================================
# 6. 视图
#
# ⚠️ 这里用 **django.test.Client** 而不是 RequestFactory:
#    1) 视图用 `render()` 返回 HttpResponse —— **没有 context_data 属性**
#       (那是 TemplateResponse 才有的), 想断言上下文必须走真实渲染;
#    2) Client 会把渲染上下文挂到 `response.context` 上, 还能顺带跑一遍
#       session / auth 中间件链 —— 比直接调函数更接近线上真实路径。
# ===========================================================================

TREND_URL = "/sql_inspect/trend/"


def test_trend_view_delta_mode_renders(client):
    """mode=delta → 出增量图 + 口径说明。"""
    inst = _mk_instance()
    user = _mk_user()
    base = _base_time()
    _mk_metric(inst, base, queries=1000, threads_connected=10)
    _mk_metric(inst, base + timedelta(seconds=60), queries=1060, threads_connected=30)

    client.force_login(user)
    resp = client.get(TREND_URL, {"instance": str(inst.id), "mode": "delta"})
    assert resp.status_code == 200
    body = resp.content.decode("utf-8")
    assert "chart-container" in body, "增量视图应该出图"
    assert "增量口径说明" in body, "增量视图要写清口径"
    ctx = resp.context
    assert ctx["mode"] == "delta"
    assert ctx["delta_samples"] == 2, "两个采样点都参与计算"
    assert ctx["delta_count"] == 1, "两个点落在同一个 1 小时桶里"
    assert ctx["delta_summary"]["d_queries"] == 60


def test_trend_view_illegal_mode_falls_back(client):
    """非法 mode → 回退到累计视图, 不 500。"""
    inst = _mk_instance()
    user = _mk_user()
    _mk_metric(inst, _base_time(), queries=1000)

    client.force_login(user)
    resp = client.get(TREND_URL, {"instance": str(inst.id), "mode": "乱写的"})
    assert resp.status_code == 200
    assert resp.context["mode"] == "cumulative"
    assert not resp.context["delta"], "回退到累计视图时不该带增量数据"


def test_trend_view_cumulative_mode_unchanged(client):
    """默认还是累计视图 (向后兼容)。"""
    inst = _mk_instance()
    user = _mk_user()
    _mk_metric(inst, _base_time(), queries=1000, threads_connected=5)

    client.force_login(user)
    resp = client.get(TREND_URL, {"instance": str(inst.id)})
    assert resp.status_code == 200
    assert resp.context["mode"] == "cumulative"
    assert resp.context["overview"], "累计视图要有 overview"
    assert resp.context["metric_count"] == 1
