"""Phase 3 —— 把定时指标采集的 cron 同步成 */1 * * * * 并打印前后状态。

跑法 (134 dev):
    cd /opt/archery/prod && PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell < /tmp/p3_sync_schedule.py
"""
from django_q.models import Schedule

from sql.extensions.sql_inspect.services.scheduler import (
    METRICS_Q_NAME,
    describe_metrics_schedule,
    metrics_cron,
    sync_metrics_schedule,
)


def dump(tag):
    print("[%s] cron setting = %r" % (tag, metrics_cron()))
    print("[%s] describe = %s" % (tag, describe_metrics_schedule()))
    for obj in Schedule.objects.filter(name=METRICS_Q_NAME):
        print(
            "[%s] db row: name=%s cron=%s type=%s cluster=%s repeats=%s next_run=%s func=%s args=%s"
            % (tag, obj.name, obj.cron, obj.schedule_type, obj.cluster,
               obj.repeats, obj.next_run, obj.func, obj.args)
        )


dump("BEFORE")
ok = sync_metrics_schedule(enabled=True)
print("sync result =", ok)
dump("AFTER")
print("--- 所有 sql_inspect 相关的 django-q2 Schedule ---")
for obj in Schedule.objects.filter(name__startswith="sql_inspect"):
    print(
        "name=%s cron=%s type=%s cluster=%s repeats=%s next_run=%s func=%s args=%s"
        % (obj.name, obj.cron, obj.schedule_type, obj.cluster, obj.repeats,
           obj.next_run, obj.func, obj.args)
    )
