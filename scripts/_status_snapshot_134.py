"""134 dev: 巡检任务 + 建议的实时快照（给产品负责人验收用，只读）。"""
from sql.extensions.sql_inspect.models import (
    InspectFinding,
    InspectIndexAdvice,
    InspectTask,
)

print("=" * 78)
print("巡检任务总览")
print("=" * 78)
print("%-6s %-10s %-24s %-18s %-8s %-7s %s" % (
    "ID", "状态", "实例", "创建人", "健康分", "建议数", "完成时间"))
print("-" * 78)
for t in InspectTask.objects.order_by("-id")[:12]:
    adv = InspectIndexAdvice.objects.filter(task=t).count()
    print("%-6s %-10s %-24s %-18s %-8s %-7s %s" % (
        t.id,
        t.status,
        str(t.instance.instance_name)[:24] if t.instance_id else "-",
        str(t.created_by.username)[:18] if t.created_by_id else "-",
        t.health_score if t.health_score is not None else "-",
        adv,
        str(t.finished_at)[:19] if t.finished_at else "-",
    ))

print()
print("=" * 78)
print("最近一条成功任务的建议明细")
print("=" * 78)
last = InspectTask.objects.filter(status="success").order_by("-id").first()
if not last:
    print("(没有成功任务)")
else:
    print("task #%s  实例=%s  健康分=%s  耗时=%ss" % (
        last.id,
        last.instance.instance_name if last.instance_id else "-",
        last.health_score,
        last.duration_seconds))
    print("风险分布 高=%s 中=%s 低=%s 提示=%s" % (
        last.risk_high, last.risk_medium, last.risk_low, last.risk_info))
    skips = t_skips = last.index_skips or []
    print("排除原因条数 = %s" % len(skips))
    for s in skips[:3]:
        print("   · %s" % str(s)[:150])
    print("-" * 70)
    for a in InspectIndexAdvice.objects.filter(task=last).order_by("-id")[:5]:
        print("  等级=%s  表=%s  列=%s" % (a.level, a.affected_table, a.affected_column))
        print("  DDL = %s" % a.suggested_sql)
        print("  证据 = %s" % (a.evidence_sql or "")[:150])
        print("  扫描=%s 返回=%s 过滤率=%s 执行次数=%s" % (
            a.rows_examined, a.rows_sent, a.filter_ratio, a.exec_count))
        print("-" * 70)

print()
print("=" * 78)
print("累计")
print("=" * 78)
print("  InspectFinding     = %s" % InspectFinding.objects.count())
print("  InspectIndexAdvice = %s" % InspectIndexAdvice.objects.count())
print("  巡检任务          = %s" % InspectTask.objects.count())
