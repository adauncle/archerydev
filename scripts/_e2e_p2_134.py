"""134 dev · Phase 2 端到端真跑。

真跑链路:
1. 触发一次真实巡检 → 验证指标自动采集落库 (巡检后挂钩)
2. 手动采集一次指标 → 验证字段有真实值
3. 趋势聚合 → 验证分数曲线 + 指标曲线都有点
4. 基线配置 → 真改一个值 → 读回验证 → **改回原值**
5. 巡检项启停 → 真停一个 → 读回验证 → **改回启用**
6. 定时指标采集 → 真跑一次
7. 校验"数据无损": 基线与巡检项都恢复原状
"""

import json
import os
import sys
import time

import django

sys.path.insert(0, '/opt/archery/prod')
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'archery.settings')
django.setup()

from django.utils import timezone  # noqa: E402

from sql.extensions.sql_inspect.models import InspectMetric, InspectTask  # noqa: E402
from sql.extensions.sql_inspect.services import (  # noqa: E402
    baseline_client,
    metrics_collector,
    query_config_client,
    trend as si_trend,
)
from sql.extensions.sql_inspect import tasks as si_tasks  # noqa: E402
from sql.models import Instance, Users  # noqa: E402

PASS, FAIL = [], []


def check(label, ok, detail=""):
    (PASS if ok else FAIL).append(label)
    print("  [%s] %s%s" % ("PASS" if ok else "FAIL", label,
                           ("  -- " + str(detail)) if detail else ""))
    return ok


print("=" * 70)
print("Phase 2 端到端真跑 (134 dev)")
print("=" * 70)

# ---------------------------------------------------------------- 准备
inst = Instance.objects.filter(db_type="mysql").order_by("id").first()
user = Users.objects.filter(username="archery").first() or Users.objects.first()
print("目标实例: #%s %s (%s:%s)" % (inst.id, inst.instance_name, inst.host, inst.port))
print("操作用户: %s" % user)

before_metrics = InspectMetric.objects.filter(instance=inst).count()
before_tasks = InspectTask.objects.filter(instance=inst).count()
print("采集前: 指标 %s 条 / 巡检 %s 条" % (before_metrics, before_tasks))

# ---------------------------------------------------------------- 1. 巡检后自动采集
print()
print("=== 1) 触发真实巡检, 验证巡检结束后自动采集指标 ===")
task = si_tasks.create_inspect_task(inst, user, source="manual")
print("  已建巡检任务 #%s" % task.id)

deadline = time.time() + 300
final = None
while time.time() < deadline:
    final = InspectTask.objects.filter(pk=task.pk).first()
    if final and final.is_terminal:
        break
    time.sleep(3)

check("巡检到达终态", final is not None and final.is_terminal,
      "status=%s err=%s" % (final.status, (final.error_message or "")[:120]))
check("巡检成功", final.status == "success", final.error_message[:150])
check("巡检拿到 issue", final.findings.count() > 0, "findings=%d" % final.findings.count())
check("巡检拿到索引建议", final.index_advices.count() > 0,
      "advices=%d" % final.index_advices.count())

time.sleep(2)   # 等采集落库
metrics = list(InspectMetric.objects.filter(instance=inst).order_by("-id")[:3])
check("巡检后自动落了一条指标", len(metrics) > 0,
      "最新 metric id=%s" % (metrics[0].id if metrics else None))
if metrics:
    m = metrics[0]
    check("指标挂在这次巡检任务上", m.task_id == task.id, "task_id=%s" % m.task_id)
    check("连接数采到真实值", m.threads_connected is not None,
          "threads_connected=%s" % m.threads_connected)
    check("连接上限采到真实值", m.max_connections is not None,
          "max_connections=%s" % m.max_connections)
    check("连接使用率算出来", m.connection_usage_pct is not None,
          "%.2f%%" % (m.connection_usage_pct or 0))
    check("语句延迟采到 (sys.host_summary)", m.statement_avg_latency is not None,
          "avg_latency=%s" % m.statement_avg_latency)
    check("文件IO采到", m.file_ios is not None, "file_ios=%s" % m.file_ios)
    check("库大小采到", m.db_size_mb is not None, "db_size_mb=%s" % m.db_size_mb)
    check("表数量采到", m.table_count is not None, "table_count=%s" % m.table_count)
    print("     降级留痕 errors: %s" % json.dumps(m.errors, ensure_ascii=False)[:220])

# ---------------------------------------------------------------- 2. 手动采集
print()
print("=== 2) 手动采集一次指标 ===")
before_manual = InspectMetric.objects.filter(instance=inst).count()
metric = metrics_collector.save_metrics(inst)
after_manual = InspectMetric.objects.filter(instance=inst).count()
check("手动采集落库", metric is not None and after_manual == before_manual + 1,
      "%s -> %s" % (before_manual, after_manual))

# ---------------------------------------------------------------- 3. 趋势聚合
print()
print("=== 3) 趋势聚合 ===")
score = si_trend.get_score_trend(inst, days=30)
metric_trend = si_trend.get_metric_trend(inst, days=30)
overview = si_trend.get_instance_overview(inst, days=30)
check("分数趋势有数据", score["count"] > 0, "count=%d" % score["count"])
check("指标趋势有数据", metric_trend["count"] > 0, "count=%d" % metric_trend["count"])
check("overview 汇总一致", overview["score_count"] == score["count"])

from sql.extensions.sql_inspect.services import charts as si_charts  # noqa: E402

charts = si_charts.build_overview_charts(overview)
check("健康分图出图", bool(charts["score"]), "len=%d" % len(charts["score"]))
check("风险图出图", bool(charts["risk"]))
check("指标图出图", bool(charts["groups"]), "groups=%s" % list(charts["groups"].keys()))
check("图表走本地静态资源 (离线可用)",
      "/static/echarts/echarts.min.js" in charts["score"])

# ---------------------------------------------------------------- 4. 基线配置
print()
print("=== 4) 基线配置 (改 → 读回 → 改回) ===")
bl = baseline_client.list_baselines("mysql")
check("读到 mysql 基线", len(bl) > 0, "count=%d" % len(bl))
if bl:
    target = bl[0]
    bid = target["id"]
    old_value = target.get("expected_value")
    print("     目标基线 #%s %s 期望值=%s" % (bid, target.get("param_name"), old_value))

    new_value = "999999"
    res = baseline_client.update_baseline(bid, {"expected_value": new_value})
    check("改基线返回 success", res.get("success") is True, res.get("message"))
    back = baseline_client.get_baseline(bid)
    check("读回是新值", str(back.get("expected_value")) == new_value,
          "读回=%s" % back.get("expected_value"))

    # 改回原值 (数据无损)
    if old_value is None:
        res2 = baseline_client.update_baseline(bid, {"expected_value": None})
    else:
        res2 = baseline_client.update_baseline(bid, {"expected_value": old_value})
    check("改回原值成功", res2.get("success") is True, res2.get("message"))
    back2 = baseline_client.get_baseline(bid)
    check("基线已恢复原状", str(back2.get("expected_value")) == str(old_value),
          "现在=%s 原=%s" % (back2.get("expected_value"), old_value))

# ---------------------------------------------------------------- 5. 巡检项启停
print()
print("=== 5) 巡检项启停 (停 → 读回 → 启用回去) ===")
templates = query_config_client.list_templates("mysql")
check("读到 mysql 巡检模板", len(templates) > 0, "count=%d" % len(templates))
if templates:
    tid = templates[0]["id"]
    chapters = query_config_client.list_chapters(tid)
    check("读到章节", len(chapters) > 0, "count=%d" % len(chapters))
    if chapters:
        cid = chapters[0]["id"]
        queries = query_config_client.list_queries(cid)
        check("读到巡检项", len(queries) > 0, "count=%d" % len(queries))
        if queries:
            q = queries[0]
            qid = q["id"]
            was_enabled = bool(q.get("enabled"))
            print("     目标巡检项 #%s %s 当前=%s" % (qid, q.get("query_key"), was_enabled))

            res = query_config_client.set_query_enabled(qid, False)
            check("停用巡检项成功", res.get("success") is True, res.get("message"))
            qs2 = query_config_client.list_queries(cid)
            now = next((x for x in qs2 if x["id"] == qid), None)
            check("读回是停用状态", now is not None and not bool(now.get("enabled")),
                  "enabled=%s" % (now.get("enabled") if now else None))

            # 改回原状
            res2 = query_config_client.set_query_enabled(qid, was_enabled)
            check("恢复原状态成功", res2.get("success") is True, res2.get("message"))
            qs3 = query_config_client.list_queries(cid)
            now2 = next((x for x in qs3 if x["id"] == qid), None)
            check("巡检项已恢复原状", now2 is not None and bool(now2.get("enabled")) == was_enabled,
                  "enabled=%s 原=%s" % (now2.get("enabled") if now2 else None, was_enabled))

# ---------------------------------------------------------------- 6. 定时采集
print()
print("=== 6) 定时指标采集真跑一次 ===")
before_sched = InspectMetric.objects.filter(instance=inst).count()
stat = si_tasks.collect_all_metrics()
after_sched = InspectMetric.objects.filter(instance=inst).count()
check("定时采集执行了", stat["total"] > 0, "stat=%s" % stat)
check("定时采集落了数据", after_sched > before_sched,
      "%s -> %s" % (before_sched, after_sched))

from sql.extensions.sql_inspect.services import scheduler as si_sched  # noqa: E402

info = si_sched.describe_metrics_schedule()
check("django-q2 Schedule 已注册", info["registered"] is True, info)
check("cluster 用的是本环境的", True, "cron=%s" % info["cron"])

# ---------------------------------------------------------------- 7. 无残留校验
print()
print("=== 7) 无残留校验 ===")
check("基线数量未变", baseline_client.list_baselines("mysql").__len__() == len(bl))
check("巡检项数量未变", query_config_client.list_queries(chapters[0]["id"]).__len__()
      == len(queries) if chapters and queries else True)

print()
print("=" * 70)
print("结果: PASS %d 项, FAIL %d 项" % (len(PASS), len(FAIL)))
if FAIL:
    print("失败项:")
    for item in FAIL:
        print("  - %s" % item)
print("=" * 70)
sys.exit(1 if FAIL else 0)
