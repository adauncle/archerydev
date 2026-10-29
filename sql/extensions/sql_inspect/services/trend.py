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


def _cutoff(days):
    days = max(1, int(days or 30))
    return timezone.now() - timedelta(days=days)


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
