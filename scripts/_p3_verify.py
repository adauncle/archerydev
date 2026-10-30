"""Phase 3 真跑验证 —— 看 1 分钟一档的采样是否真的落库, 增量算法能否出数。

跑法 (134 dev):
    cd /opt/archery/prod && PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell < /tmp/p3_verify.py
"""
from datetime import timedelta

from django.utils import timezone

from sql.extensions.sql_inspect.models import InspectMetric
from sql.extensions.sql_inspect.services.trend import (
    auto_bucket_minutes,
    get_delta_trend,
)

now = timezone.now()
print("now =", now)
print("=" * 70)

for inst_id in (1, 2):
    qs = InspectMetric.objects.filter(instance_id=inst_id).order_by("-collected_at")
    total = qs.count()
    recent = list(qs[:12])
    print("### instance %s  总行数=%s" % (inst_id, total))
    prev = None
    for m in recent:
        gap = "-" if prev is None else "%.1fs" % (m.collected_at - prev).total_seconds()
        print(
            "  collected_at=%s gap=%-8s queries=%-12s questions=%-12s "
            "slow=%-6s threads=%-5s conn_pct=%-6s buf_pct=%-6s db_mb=%s"
            % (
                m.collected_at.strftime("%H:%M:%S"), gap,
                m.queries, m.questions, m.slow_queries, m.threads_connected,
                m.connection_usage_pct, m.buffer_pool_used_pct, m.db_size_mb,
            )
        )
        prev = m.collected_at
    print("-" * 70)

# ---- 增量算法实跑 ----
from sql.models import Instance

inst = Instance.objects.filter(pk=1).first()
for days in (1, 7, 30):
    d = get_delta_trend(inst, days=days)
    print(
        "get_delta_trend(days=%s) → bucket=%s 分钟  桶数=%s  采样点=%s"
        % (days, d["bucket_minutes"], d["count"], d["samples"])
    )
    s = d["summary"]
    if s:
        print("   summary: d_queries=%s  r_queries=%.4f/s  x_threads_connected=%s  g_db_size_mb=%s"
              % (s.get("d_queries"), s.get("r_queries", 0),
                 s.get("x_threads_connected"), s.get("g_db_size_mb")))
    for p in d["points"][-3:]:
        print(
            "   point t=%s span=%-6s d_queries=%-10s r_queries=%-10s x_threads=%-5s"
            % (p["t"], p.get("span"), p.get("d_queries"),
               ("%.4f" % p["r_queries"]) if p.get("r_queries") is not None else None,
               p.get("x_threads_connected"))
        )
    print("-" * 70)

print("auto_bucket_minutes: 1→%s 7→%s 30→%s 90→%s 180→%s 365→%s"
      % tuple(auto_bucket_minutes(d) for d in (1, 7, 30, 90, 180, 365)))

# ---- 保留期清理是否接上了 ----
print("=" * 70)
print("最近 5 分钟新增行数 =", InspectMetric.objects.filter(
    collected_at__gte=now - timedelta(minutes=5)).count())
print("30 天前的行数 =", InspectMetric.objects.filter(
    collected_at__lt=now - timedelta(days=30)).count())
