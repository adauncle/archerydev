"""巡检趋势聚合。

## CUSTOM-MODIFIED: RaccoonX 接入 Archery Phase 2 @ 2026-10-29 @ mavis
## 关联 changelog: docs/changelogs/2026-10-29_sql-inspect-phase2-metric-trend-baseline.md
##
## 两条趋势线, 数据来源完全不同 (别混):
##   1. 分数趋势 (健康分 / 各级风险数) —— 来自 `ext_inspect_task`
##      → **零新增数据通道**, 巡检落库时就已经有了。
##   2. 指标趋势 (资源水位) —— 来自 `ext_inspect_metric`
##      → Phase 2 新采 (services/metrics_collector.py)
##
## 为什么不去读 RaccoonX 的 `/api/trend`:
##   实测那条通道恒空 (snapshots 0 行), 原因见 models.py::InspectMetric 的注释。
"""

import logging
from datetime import timedelta

from django.utils import timezone

logger = logging.getLogger("default")

# ===== 指标字典 (UI 的图例 / 提示都从这里取, 别在模板里硬写) =====
# group 用于页面上分组展示; unit 用于拼轴标签。
METRIC_FIELDS = (
    {"key": "threads_connected", "label": "当前连接数", "unit": "", "group": "连接"},
    {"key": "threads_running", "label": "运行中连接", "unit": "", "group": "连接"},
    {"key": "max_used_connections", "label": "连接峰值", "unit": "", "group": "连接"},
    {"key": "max_connections", "label": "连接上限", "unit": "", "group": "连接"},
    {"key": "connection_usage_pct", "label": "连接使用率", "unit": "%", "group": "连接"},
    {"key": "statement_avg_latency", "label": "语句平均延迟", "unit": "s", "group": "性能"},
    {"key": "statements", "label": "语句执行数", "unit": "", "group": "性能"},
    {"key": "questions", "label": "客户端提问数", "unit": "", "group": "性能"},
    {"key": "queries", "label": "执行语句数", "unit": "", "group": "性能"},
    {"key": "uptime_seconds", "label": "实例运行时长", "unit": "s", "group": "性能"},
    {"key": "table_scans", "label": "表扫描次数", "unit": "", "group": "性能"},
    {"key": "file_ios", "label": "文件IO次数", "unit": "", "group": "性能"},
    {"key": "file_io_latency", "label": "文件IO延迟", "unit": "s", "group": "性能"},
    {"key": "slow_queries", "label": "慢查询数", "unit": "", "group": "性能"},
    {"key": "table_locks_waited", "label": "表锁等待次数", "unit": "", "group": "性能"},
    {"key": "memory_current_bytes", "label": "MySQL内存占用", "unit": "B", "group": "内存"},
    {"key": "memory_total_allocated", "label": "已分配内存", "unit": "B", "group": "内存"},
    {"key": "buffer_pool_size", "label": "缓冲池大小", "unit": "B", "group": "内存"},
    {"key": "buffer_pool_used_pct", "label": "缓冲池占用率", "unit": "%", "group": "内存"},
    {"key": "db_size_mb", "label": "库大小", "unit": "MB", "group": "空间"},
    {"key": "table_count", "label": "表数量", "unit": "", "group": "空间"},
    {"key": "lock_waits", "label": "锁等待数", "unit": "", "group": "锁"},
    {"key": "innodb_lock_waits", "label": "InnoDB锁等待", "unit": "", "group": "锁"},
)

METRIC_KEYS = tuple(m["key"] for m in METRIC_FIELDS)
METRIC_LABEL = {m["key"]: m["label"] for m in METRIC_FIELDS}


# ===========================================================================
# Phase 3: 增量视图
#
# ## CUSTOM-MODIFIED: RaccoonX 接入 Archery Phase 3 @ 2026-10-30 @ mavis
# ## 关联 changelog: docs/changelogs/2026-10-30_sql-inspect-highfreq-delta-view.md
#
# ## 为什么要有增量视图 (产品负责人的原始诉求)
#   "某个时间段出现负载, 而定时巡检又错过了这个负载时间区间, 那岂不是巡检没什么作用。"
#
#   → RaccoonX 那 69 项巡检**改不动**(SQL 是状态快照, 没有参数化机制, 详见 changelog §1.1),
#     所以在 Archery 侧把"负载类"这一维补齐:
#     累计计数器**相邻采样点做差** = 这段时间真实新增了多少。
#
# ## 三类指标, 各用各的算法 (不能一锅烩)
#   1. 累计计数器 → 做差 (queries/questions/slow_queries/...)
#   2. 瞬时量   → 区间极值 (连接数/使用率/延迟/缓冲池占用率) —— 问的是"有没有打满"
#   3. 规模量   → 首尾差 (库大小/表数量) —— 问的是"长了多少"
#
# ## 采样间隔不保证均匀
#   切换 cron 前后不同、任务可能漏跑 → **不能假设每点间隔固定**。
#   速率一律用"实际时间跨度"做分母 (见 get_delta_trend)。
# ===========================================================================

# 累计计数器 —— 做差 = 期间新增
DELTA_COUNTER_FIELDS = (
    {"key": "queries", "label": "执行语句数", "unit": "", "group": "吞吐"},
    {"key": "questions", "label": "客户端提问数", "unit": "", "group": "吞吐"},
    {"key": "statements", "label": "语句执行数", "unit": "", "group": "吞吐"},
    {"key": "slow_queries", "label": "慢查询数", "unit": "", "group": "新增异常"},
    {"key": "table_scans", "label": "表扫描次数", "unit": "", "group": "新增异常"},
    {"key": "file_ios", "label": "文件IO次数", "unit": "", "group": "新增异常"},
    {"key": "table_locks_waited", "label": "表锁等待次数", "unit": "", "group": "新增异常"},
    {"key": "lock_waits", "label": "锁等待数", "unit": "", "group": "新增异常"},
    {"key": "innodb_lock_waits", "label": "InnoDB锁等待", "unit": "", "group": "新增异常"},
)

# 瞬时量 —— 区间极值
#
# ⚠️ 这里**故意不含 max_used_connections**:
#    Max_used_connections 是 MySQL **自启动以来的历史最大值**, 不是区间峰值。
#    生产库上它可能是几百, 而区间峰值只有几十 —— 画在同一根轴上,
#    真正想看的"这段时间有没有打满"会被压成贴底的一条直线 (134 dev 上看不出来,
#    生产上才暴露)。所以它单独走 DELTA_LIFETIME_FIELDS, 只作 KPI 参考值。
DELTA_EXTREME_FIELDS = (
    {"key": "threads_connected", "label": "连接数峰值", "unit": "", "group": "连接峰值"},
    {"key": "threads_running", "label": "运行中连接峰值", "unit": "", "group": "连接峰值"},
    {"key": "connection_usage_pct", "label": "连接使用率峰值", "unit": "%", "group": "占用率峰值"},
    {"key": "buffer_pool_used_pct", "label": "缓冲池占用率峰值", "unit": "%", "group": "占用率峰值"},
)

# 生命周期量 —— 自 MySQL 启动以来的历史值, **不是区间增量/峰值**
# 用途: 给区间峰值一个参照 ("历史上最多同时连过 N 个" → 现在这个数算不算高)
DELTA_LIFETIME_FIELDS = (
    {"key": "max_used_connections", "label": "历史最大连接数(自启动)", "unit": "", "group": "连接峰值"},
)

# 规模量 —— 首尾差
DELTA_GROWTH_FIELDS = (
    {"key": "db_size_mb", "label": "库大小增长", "unit": "MB", "group": "库增长"},
    {"key": "table_count", "label": "表数量增长", "unit": "", "group": "库增长"},
)

DELTA_COUNTER_KEYS = tuple(m["key"] for m in DELTA_COUNTER_FIELDS)
DELTA_EXTREME_KEYS = tuple(m["key"] for m in DELTA_EXTREME_FIELDS)
DELTA_GROWTH_KEYS = tuple(m["key"] for m in DELTA_GROWTH_FIELDS)
DELTA_LIFETIME_KEYS = tuple(m["key"] for m in DELTA_LIFETIME_FIELDS)

# 回看天数 → 桶大小(分钟)。任何档位都落在几百个点。
BUCKET_MINUTES_BY_DAYS = {1: 5, 7: 15, 30: 60, 90: 180, 180: 360, 365: 1440}

## 没指定天数时的默认值
DEFAULT_DAYS = 30


def _normalize_days(days):
    """统一的天数归一化 —— **窗口和桶大小必须用同一个口径**。

    ## CUSTOM-MODIFIED: RaccoonX 接入 Archery Phase 3 @ 2026-10-30 @ mavis
    ## 关联 changelog: docs/changelogs/2026-10-30_sql-inspect-highfreq-delta-view.md §2
    ##
    ## 为什么要统一 (踩过的坑):
    ##   之前 `_cutoff` 用 `max(1, int(days or 30))` → days=0 落到 30 天窗口;
    ##   `auto_bucket_minutes` 也是同一套, 但两边只要有一边改了, 就会出现
    ##   "30 天窗口 + 5 分钟桶 = 8640 个点"的组合 —— 页面上直接卡死。
    ##
    ## 口径:
    ##   - 没给 (None / "") / 坏值 → 默认 30 天
    ##   - 给了数字 → 最小 1 天 (0 和负数都当 1 天)
    """
    if days is None or days == "":
        return DEFAULT_DAYS
    try:
        return max(1, int(days))
    except (TypeError, ValueError):
        return DEFAULT_DAYS


def auto_bucket_minutes(days):
    """按回看天数自动选桶大小(分钟)。"""
    days = _normalize_days(days)
    for d in sorted(BUCKET_MINUTES_BY_DAYS):
        if days <= d:
            return BUCKET_MINUTES_BY_DAYS[d]
    return BUCKET_MINUTES_BY_DAYS[365]


def _bucket_start(dt, bucket_minutes):
    """把时间点对齐到桶边界 (以本地零点为锚点, 保证 1 天桶落在本地午夜)。"""
    midnight = dt.replace(hour=0, minute=0, second=0, microsecond=0)
    if bucket_minutes >= 1440:
        step = bucket_minutes // 1440
        day_idx = (dt - midnight).days
        return midnight + timedelta(days=(day_idx // step) * step)
    offset = (dt - midnight).total_seconds()
    size = bucket_minutes * 60
    return midnight + timedelta(seconds=offset - (offset % size))



def _cutoff(days):
    return timezone.now() - timedelta(days=_normalize_days(days))


def get_score_trend(instance, days=30):
    """健康分 / 风险数趋势 (来自巡检任务)。

    Returns:
        dict: {"points": [{"t": iso, "score": int|None, "high": int, "medium": int,
                          "low": int, "info": int, "task_id": int}], "count": int}
    """
    from ..models import InspectTask

    qs = (
        InspectTask.objects.filter(
            instance=instance,
            status="success",
            created_at__gte=_cutoff(days),
        )
        .order_by("created_at")
        .values("id", "created_at", "health_score", "risk_high",
                "risk_medium", "risk_low", "risk_info")
    )

    points = []
    for row in qs:
        points.append({
            "t": row["created_at"].strftime("%Y-%m-%d %H:%M:%S"),
            "score": row["health_score"],
            "high": row["risk_high"],
            "medium": row["risk_medium"],
            "low": row["risk_low"],
            "info": row["risk_info"],
            "task_id": row["id"],
        })
    return {"points": points, "count": len(points)}


def get_metric_trend(instance, days=30, keys=None):
    """资源水位趋势 (来自指标快照)。

    Args:
        instance: sql.models.Instance
        days: 回看天数
        keys: 要哪些指标, 默认全部

    Returns:
        dict: {"points": [{"t": iso, "<key>": value, ...}], "count": int}
    """
    from ..models import InspectMetric

    want = tuple(keys) if keys else METRIC_KEYS
    fields = ["collected_at"] + [k for k in want if k in METRIC_KEYS]
    qs = (
        InspectMetric.objects.filter(
            instance=instance,
            collected_at__gte=_cutoff(days),
        )
        .order_by("collected_at")
        .values(*fields)
    )

    points = []
    for row in qs:
        point = {"t": row["collected_at"].strftime("%Y-%m-%d %H:%M:%S")}
        for key in want:
            if key in row:
                point[key] = row[key]
        points.append(point)
    return {"points": points, "count": len(points)}


def get_delta_trend(instance, days=30, bucket_minutes=None):
    """增量趋势 (Phase 3) —— 把累计快照还原成"这段时间新增/峰值/增长"。

    ## CUSTOM-MODIFIED: RaccoonX 接入 Archery Phase 3 @ 2026-10-30 @ mavis
    ## 关联 changelog: docs/changelogs/2026-10-30_sql-inspect-highfreq-delta-view.md §2

    算法 (三步, 顺序不能换):
      1. **相邻采样点做差** → 累计计数器在"这段时间"新增了多少
      2. **按时间桶聚合** → 桶内所有差值求和
      3. **速率用实际时间跨度做分母** → 采样间隔不均匀也不会算错

    边界处理:
      - dt <= 0 (同一时刻重复采样) → 跳过
      - 差值为负 → 整对跳过 (MySQL 重启导致计数器归零, 差值不可信);
        **跨度也不计入** —— 分母不能比分子覆盖的时间长, 否则速率被系统性低估
      - 任一端为 None → 该指标这一对不参与 (该次采集降级丢了这个指标);
        别的指标不受影响

    Returns:
        dict: {
            "points": [{
                "t": "桶起始时间字符串",
                "span": 桶内覆盖秒数,
                "d_<key>": 增量,
                "r_<key>": 速率(每秒),
                "x_<key>": 区间峰值,
                "g_<key>": 增长量,
            }, ...],
            "count": 桶数,
            "bucket_minutes": 桶大小,
            "samples": 参与计算的采样点数,
            "summary": {...区间汇总..., "l_<key>": 生命周期历史值},
        }
    """
    from ..models import InspectMetric

    bucket = int(bucket_minutes or auto_bucket_minutes(days))
    all_keys = (
        list(DELTA_COUNTER_KEYS)
        + list(DELTA_EXTREME_KEYS)
        + list(DELTA_GROWTH_KEYS)
        + list(DELTA_LIFETIME_KEYS)
    )
    fields = ["collected_at"] + all_keys
    rows = list(
        InspectMetric.objects.filter(
            instance=instance,
            collected_at__gte=_cutoff(days),
        )
        .order_by("collected_at")
        .values(*fields)
    )

    if not rows:
        return {
            "points": [], "count": 0, "bucket_minutes": bucket,
            "samples": 0, "summary": {},
        }

    # ---- 1) 每个采样点归桶 (极值/增长要用) ----
    buckets = {}
    for row in rows:
        bs = _bucket_start(row["collected_at"], bucket)
        acc = buckets.setdefault(bs, {
            "start": None, "end": None,
            "deltas": {}, "pts": [],
        })
        acc["pts"].append(row)

    # ---- 2) 相邻对做差 → 归到 **后一个点** 所在桶 ----
    for i in range(1, len(rows)):
        a, b = rows[i - 1], rows[i]
        dt = (b["collected_at"] - a["collected_at"]).total_seconds()
        if dt <= 0:
            continue

        # 先算这一对的差值, 判断有没有计数器归零。
        # ⚠️ MySQL 重启会把所有累计计数器清零 → 这一对的增量不可信,
        #    **整对丢掉: 增量不算, 跨度也不算**。
        #    (跨度如果还留着, 分母就比分子覆盖的时间长 → 速率被系统性低估)
        pair_deltas = {}
        reset = False
        for key in DELTA_COUNTER_KEYS:
            av, bv = a.get(key), b.get(key)
            if av is None or bv is None:
                # 该次采集降级丢了指标 → 这一对在这个指标上不参与 (不污染别的指标)
                continue
            d = bv - av
            if d < 0:
                reset = True
                break
            pair_deltas[key] = d
        if reset:
            continue

        acc = buckets[_bucket_start(b["collected_at"], bucket)]
        # 桶内跨度 = 最早起点 → 最晚终点 (含采样空档, 因为空档期间计数器照样在涨)
        if acc["start"] is None or a["collected_at"] < acc["start"]:
            acc["start"] = a["collected_at"]
        if acc["end"] is None or b["collected_at"] > acc["end"]:
            acc["end"] = b["collected_at"]
        for key, d in pair_deltas.items():
            acc["deltas"][key] = acc["deltas"].get(key, 0) + d

    # ---- 3) 出桶 ----
    points = []
    for bs in sorted(buckets.keys()):
        acc = buckets[bs]
        pts = acc["pts"]
        span = 0.0
        if acc["start"] and acc["end"]:
            span = (acc["end"] - acc["start"]).total_seconds()

        point = {
            "t": bs.strftime("%Y-%m-%d %H:%M:%S"),
            "span": span,
        }
        # 增量 + 速率
        for key, value in acc["deltas"].items():
            point["d_" + key] = value
            if span > 0:
                point["r_" + key] = value / span
        # 极值
        for key in DELTA_EXTREME_KEYS:
            values = [p.get(key) for p in pts if p.get(key) is not None]
            if values:
                point["x_" + key] = max(values)
                point["xn_" + key] = min(values)
        # 增长 (首尾差)
        for key in DELTA_GROWTH_KEYS:
            values = [(p["collected_at"], p.get(key)) for p in pts if p.get(key) is not None]
            if len(values) >= 2:
                point["g_" + key] = values[-1][1] - values[0][1]
            elif len(values) == 1:
                point["g_" + key] = 0
        points.append(point)

    # ---- 4) 区间汇总 (给 KPI 卡用) ----
    summary = {}
    for key in DELTA_COUNTER_KEYS:
        total = sum(p.get("d_" + key, 0) for p in points)
        summary["d_" + key] = total
        covered = sum(p.get("span", 0) for p in points)
        if covered > 0:
            summary["r_" + key] = total / covered
    for key in DELTA_EXTREME_KEYS:
        values = [p["x_" + key] for p in points if "x_" + key in p]
        if values:
            summary["x_" + key] = max(values)
    for key in DELTA_GROWTH_KEYS:
        values = [p["g_" + key] for p in points if "g_" + key in p]
        if values:
            summary["g_" + key] = values[-1]
    # 生命周期量: 自 MySQL 启动以来的历史值 → 取整个区间的最大值
    # (它单调不减, 所以区间的 max 就等于"到现在为止的历史最高")
    for key in DELTA_LIFETIME_KEYS:
        values = [row.get(key) for row in rows if row.get(key) is not None]
        if values:
            summary["l_" + key] = max(values)

    return {
        "points": points,
        "count": len(points),
        "bucket_minutes": bucket,
        "samples": len(rows),
        "summary": summary,
    }


def get_instance_overview(instance, days=30):
    """一个实例的趋势总览 (分数 + 指标 + 计数)。

    Returns:
        dict: 见下方结构, 供 view 直接喂 pyecharts。
    """
    score = get_score_trend(instance, days)
    metric = get_metric_trend(instance, days)

    # 每个指标实际有多少个非空点 —— UI 用它决定图例里哪些线有数据
    coverage = {}
    for key in METRIC_KEYS:
        values = [p.get(key) for p in metric["points"] if p.get(key) is not None]
        coverage[key] = len(values)

    latest = metric["points"][-1] if metric["points"] else {}
    return {
        "instance_id": instance.id,
        "instance_name": instance.instance_name,
        "days": int(days or 30),
        "score_points": score["points"],
        "metric_points": metric["points"],
        "score_count": score["count"],
        "metric_count": metric["count"],
        "coverage": coverage,
        "latest": latest,
        "latest_score": score["points"][-1] if score["points"] else None,
    }


def list_trend_instances(user=None):
    """有权看的、且有巡检或指标数据的实例。

    复用上游 `sql.utils.resource_group.user_instances` 做可见性判定
    (与 Phase 1 的实例可见性口径一致)。
    """
    from ..models import InspectMetric, InspectTask
    from sql.models import Instance

    try:
        from sql.utils.resource_group import user_instances
        allowed = user_instances(user)
    except Exception as exc:  # noqa: BLE001
        logger.warning("实例可见性判定失败, 退回全量: %s", exc)
        allowed = None

    qs = Instance.objects.all()
    if allowed is not None:
        ids = set()
        for item in allowed:
            inst_id = item.get("instance_id") if isinstance(item, dict) else getattr(item, "id", None)
            if inst_id:
                ids.add(int(inst_id))
        qs = qs.filter(id__in=ids) if ids else qs.none()

    task_ids = set(
        InspectTask.objects.filter(status="success").values_list("instance_id", flat=True)
    )
    metric_ids = set(InspectMetric.objects.values_list("instance_id", flat=True))

    out = []
    for inst in qs:
        out.append({
            "id": inst.id,
            "name": inst.instance_name,
            "host": inst.host,
            "port": inst.port,
            "task_count": inst.id in task_ids,
            "metric_count": inst.id in metric_ids,
        })
    return out
