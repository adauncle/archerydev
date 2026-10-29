"""Phase 1.5 端到端真跑 (134 dev) —— B1/B2/B3/B5。

## 关联 changelog: docs/changelogs/2026-10-29_sql-inspect-phase15-capability-gap-fill.md §5

与 Phase 1 的 E2E 不同, 本脚本**真的等 cron 触发** (B1 核心验证点):
把 cron 设成每分钟, 等 qcluster 自己把它跑起来, 然后验证:
  - django-q2 Schedule 已注册 + next_run 正确
  - 到点后自动产出了 InspectTask (source=schedule)
  - 该 task 真的跑成 success, 且报告按 inspector token 匹配上了 (report_url 含 archery-<id>)

跑法:
    cd /opt/archery/prod && source venv/bin/activate && python manage.py shell < /root/_e2e_p15_134.py
"""
import os
import time
from datetime import timedelta

from django.utils import timezone

from sql.extensions.sql_inspect.models import InspectSchedule, InspectTask
from sql.extensions.sql_inspect.services.scheduler import (
    q_schedule_name,
    sync_schedule,
    unsync_schedule,
)
from sql.models import Instance, Users

PASS = 0
FAIL = 0
FAILURES = []


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [PASS] %s %s" % (name, detail))
    else:
        FAIL += 1
        FAILURES.append(name)
        print("  [FAIL] %s %s" % (name, detail))


def section(title):
    print()
    print("=" * 74)
    print(title)
    print("=" * 74)


# 选一个能连的实例 (tmp_probe_inst 的 host 是不完整的, 会失败)
inst = None
for i in Instance.objects.order_by("id"):
    if i.host and "." in str(i.host) and i.port:
        inst = i
        break
if inst is None:
    print("没有可用实例, 终止")
    raise SystemExit(1)

su = Users.objects.filter(is_superuser=True).first()
print("目标实例: #%s %s (%s:%s)" % (inst.id, inst.instance_name, inst.host, inst.port))
print("执行账号: %s" % (su.username if su else "-"))

created_task_ids = []
sched_id = None
start = timezone.now()

try:
    # =====================================================================
    section("T1 · B1 定时巡检 —— 注册 django-q2 Schedule")
    # =====================================================================
    sched = InspectSchedule.objects.create(
        name="e2e_p15_cron", cron_expression="* * * * *", enabled=True,
        created_by=su,
    )
    sched_id = sched.id
    sched.instances.set([inst])
    created_task_ids = []

    ok = sync_schedule(sched)
    sched.refresh_from_db()
    check("sync_schedule 返回 True", ok is True)
    check("q_schedule_name 已写回", sched.q_schedule_name == q_schedule_name(sched.id),
          sched.q_schedule_name)

    from django_q.models import Schedule

    qs = Schedule.objects.filter(name=sched.q_schedule_name).first()
    check("django-q2 Schedule 已注册", qs is not None)
    if qs:
        check("schedule_type = 'C' (cron)", qs.schedule_type == "C", qs.schedule_type)
        check("func 指向 scheduled_run",
              qs.func == "sql.extensions.sql_inspect.tasks.scheduled_run", qs.func)
        check("repeats = -1 (无限循环)", qs.repeats == -1, str(qs.repeats))
        check("next_run 已算出 (croniter 可用)", qs.next_run is not None, str(qs.next_run))
        wait = (qs.next_run - timezone.now()).total_seconds() if qs.next_run else 999
        check("next_run 在 2 分钟内", wait <= 120, "%.0f 秒后" % wait)
        print("  next_run = %s (%.0f 秒后触发)" % (qs.next_run, wait))

    # =====================================================================
    section("T2 · B1 ★ 等 cron 自己触发 (真跑, 最多等 300 秒)")
    # =====================================================================
    # ⚠️ django-q2 的 scheduler **每 30 秒才扫一次** (cluster.py: `counter >= 30`),
    #    所以 cron 到点后最多有 30 秒延迟 → 等待窗口必须够长,
    #    且起点要卡在 next_run 之后 (否则会在 scheduler 扫到之前就超时退出)。
    start = timezone.now()
    triggered = []
    deadline = start + timedelta(seconds=300)
    print("  等待窗口: 最多 300 秒 (scheduler 每 30 秒扫一次)")
    while timezone.now() < deadline:
        triggered = list(InspectTask.objects.filter(
            source="schedule", created_at__gte=start,
        ))
        if triggered:
            break
        time.sleep(5)

    check("cron 到点后自动产出了任务", len(triggered) > 0,
          "产出 %d 个" % len(triggered))
    if not triggered:
        print("  (未触发, 检查 qcluster 日志与 django_q Schedule)")
    else:
        t0 = triggered[0]
        created_task_ids = [t.id for t in triggered]
        print("  新任务: %s" % [(t.id, t.status) for t in triggered])
        check("source = schedule", t0.source == "schedule", t0.source)
        check("inspector_token = archery-<id>", t0.inspector_token == "archery-%s" % t0.id,
              t0.inspector_token)
        check("创建人是定时配置的创建人", t0.created_by_id == su.id)

        # 等它跑完
        deadline = timezone.now() + timedelta(seconds=180)
        while timezone.now() < deadline:
            t0.refresh_from_db()
            if t0.status in ("success", "failed", "cancelled"):
                break
            time.sleep(3)
        check("定时任务跑到终态", t0.status in ("success", "failed", "cancelled"),
              t0.status)
        check("定时任务 status = success", t0.status == "success",
              "error=%s" % t0.error_message[:120])
        check("健康分已算出", t0.health_score is not None, str(t0.health_score))
        check("报告按 token 匹配上了", bool(t0.report_url) and t0.inspector_token in t0.report_url,
              t0.report_url)
        print("  报告: %s" % t0.report_url)

    # =====================================================================
    section("T3 · B1 停用后调度器里不再有它")
    # =====================================================================
    sched.enabled = False
    sched.save(update_fields=["enabled"])
    sync_schedule(sched)
    check("停用后 django-q2 Schedule 已删",
          not Schedule.objects.filter(name=q_schedule_name(sched.id)).exists())

    # =====================================================================
    section("T4 · B2 批量体检")
    # =====================================================================
    from sql.extensions.sql_inspect import tasks as it

    created, skipped = it.create_batch_tasks([inst], su)
    check("批量建任务成功", len(created) == 1, "created=%s skipped=%s" % (created, skipped))
    if created:
        bt = InspectTask.objects.get(pk=created[0])
        check("source = batch", bt.source == "batch", bt.source)
        created_task_ids.append(bt.id)
        # 重复批量 → 应被跳过
        created2, skipped2 = it.create_batch_tasks([inst], su)
        check("重复批量被跳过 (不重复建任务)", len(created2) == 0 and len(skipped2) == 1,
              "created=%s skipped=%s" % (created2, skipped2))

    # =====================================================================
    section("T5 · B3 报告下载 (真实二进制)")
    # =====================================================================
    from sql.extensions.sql_inspect.services.raccoonx_client import (
        RaccoonXClient,
        sanitize_report_name,
    )

    check("路径穿越被挡: ../etc/passwd",
          sanitize_report_name("../../etc/passwd") == "")
    check("路径穿越被挡: a/b.docx", sanitize_report_name("a/b.docx") == "")
    check("非 docx 被挡: x.pdf", sanitize_report_name("x.pdf") == "")

    done = InspectTask.objects.filter(
        status="success", report_url__gt="",
    ).order_by("-id").first()
    if done is None:
        check("有可下载报告的任务", False, "没有 success 且有 report_url 的任务")
    else:
        content, name = RaccoonXClient().download_report_file(done.report_url)
        check("下载到内容", len(content) > 1000, "%d 字节" % len(content))
        check("是合法 docx (PK 头)", content.startswith(b"PK"),
              repr(content[:4]))
        check("文件名回显正确", name == done.report_url, name)

    # =====================================================================
    section("T6 · B5 通知 (无 webhook 时必须优雅跳过, 不能抛异常)")
    # =====================================================================
    from sql.extensions.sql_inspect.services.notify import notify_inspect_done

    manual = InspectTask.objects.filter(source="manual", status="success").first()
    if manual:
        res = notify_inspect_done(manual)
        check("手动触发不推通知", res == {"group": False, "person": False}, str(res))
    else:
        print("  (没有 manual 任务, 跳过该项)")

    batch_task = InspectTask.objects.filter(source="batch", status="success").first()
    if batch_task:
        try:
            res = notify_inspect_done(batch_task)
            check("批量任务通知不抛异常", isinstance(res, dict), str(res))
        except Exception as exc:  # noqa: BLE001
            check("批量任务通知不抛异常", False, str(exc))
    else:
        print("  (没有 batch 任务, 跳过该项)")

finally:
    # =====================================================================
    section("清理")
    # =====================================================================
    # ⚠️ 清理顺序很重要 (实测踩到):
    #   先删 schedule (停掉定时源) → 再等所有测试 task 跑到终态 → 最后删 task。
    #   否则会在 task 还在跑的时候把它删掉 → run_inspect 里 save 撞上
    #   "Save with update_fields did not affect any rows"。
    if sched_id:
        unsync_schedule(sched_id)
        InspectSchedule.objects.filter(pk=sched_id).delete()
        print("  已删除定时配置 #%s" % sched_id)

    # 等所有本轮新建的 task 跑完 (最多 120 秒)
    deadline = timezone.now() + timedelta(seconds=120)
    while timezone.now() < deadline:
        pending = InspectTask.objects.filter(
            id__in=created_task_ids,
            status__in=("queued", "running"),
        ).count()
        if not pending:
            break
        time.sleep(3)

    if created_task_ids:
        n = InspectTask.objects.filter(id__in=created_task_ids).delete()
        print("  已删除测试任务 %s (%s 条)" % (created_task_ids, n))
    # 兜底: 清掉本轮遗留的 schedule/batch 任务
    leftover = InspectTask.objects.filter(
        source__in=("schedule", "batch"), created_at__gte=start,
    ).values_list("id", flat=True)
    if leftover:
        InspectTask.objects.filter(id__in=list(leftover)).delete()
        print("  已清理遗留任务 %s" % list(leftover))

print()
print("=" * 74)
print("总计: PASS %d / FAIL %d" % (PASS, FAIL))
if FAILURES:
    print("失败项: %s" % ", ".join(FAILURES))
print("=" * 74)
