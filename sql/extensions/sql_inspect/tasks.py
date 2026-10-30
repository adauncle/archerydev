"""巡检异步执行 (django-q2)。

## CUSTOM-MODIFIED: RaccoonX 接入 Archery Phase 1 (路 2) @ 2026-10-29 @ mavis
## 关联设计: docs/designs/2026-10-28_raccoonx-integration-design-v2.md §3.6
## 关联 changelog: docs/changelogs/2026-10-29_raccoonx-phase1-implementation.md

## 为什么用 django-q2 而不是 threading (偏差 3 的修正)
110 prod 是 gunicorn 多 worker (当前 5 个)。`threading.Thread` 起的后台线程
在 worker 被杀 / 重启 / HUP 时会**连带消失** → 任务永远卡在"巡检中"。

## 轮询为什么设计成"可重入"
不写长循环, 而是: 执行一次轮询 → 若未结束, **再排一个** qcluster task。
这样任何一个 worker 挂掉都不会丢任务 (下一个 task 照样跑),
且天然支持超时兜底 (轮次计数)。

## 路 2 的改动
- 触发时传 `inspector="archery-<task_id>"` → 报告名带这个 token
- 终态后从 **/api/reports** 按 token 取 issue (不是 inspect 接口的 findings —— 恒空)
- 额外跑一遍 Archery 侧自算索引建议 (services/index_advisor.py)
"""

import logging
import time
from datetime import timedelta

from django.conf import settings
from django.utils import timezone
from django_q.tasks import async_task

from .models import InspectTask
from .services.credentials import get_inspect_creds
from .services.raccoonx_client import (
    RaccoonXClient,
    RaccoonXError,
    build_inspector_token,
)
from .services.result_parser import generate_index_advice, parse_result

logger = logging.getLogger("default")

TERMINAL_STATUSES = ("success", "failed", "cancelled")
POLL_GROUP = "sql-inspect"
## 终态后取报告的重试次数 (RaccoonX 落盘报告可能比状态返回慢一拍)
REPORT_FETCH_RETRIES = 3
## 重试间隔(秒)
REPORT_FETCH_INTERVAL = 3

# ===========================================================================
# 并发闸门常量 (Phase 1.5)
# ===========================================================================

## RaccoonX 是**单进程 Flask** (socketio.run), 批量巡检时 N 个实例同时打过去会打它。
## 用 Django cache (Redis, cache.add 是原子的 SETNX) 做信号量:
## 最多 CUSTOM_SQL_INSPECT_MAX_CONCURRENT 个巡检同时在跑, 其余的延后重试。
##
## 槽位 TTL 必须 > 单次巡检最长耗时, 否则进程被 kill 时槽位会永久占住
## (只能靠 Redis 键过期自愈)。
SLOT_TTL_SECONDS = 1800
## 抢不到槽位时的等待间隔(秒)
SLOT_WAIT_SECONDS = 3
## 抢不到槽位的最大重试次数 (5 × 3s = 15s, 之后放弃并把任务标失败)
SLOT_MAX_RETRY = 5
## 槽位键前缀
SLOT_KEY_PREFIX = "sql_inspect:slot:"


def _max_concurrent():
    return max(1, int(getattr(settings, "CUSTOM_SQL_INSPECT_MAX_CONCURRENT", 2)))


def _cache():
    from django.core.cache import caches

    return caches["default"]


def _acquire_inspect_slot(task_id):
    """抢一个巡检并发槽位。

    Returns:
        str —— 抢到的槽位键; 没抢到返回空串
    """
    cache = _cache()
    limit = _max_concurrent()
    for i in range(limit):
        key = "%s%d" % (SLOT_KEY_PREFIX, i)
        # cache.add 是原子的 (Redis SETNX) → 不会两个进程抢到同一个槽
        if cache.add(key, task_id, timeout=SLOT_TTL_SECONDS):
            return key
    return ""


def _release_inspect_slot(task_id):
    """释放属于该 task 的槽位。"""
    try:
        cache = _cache()
        limit = _max_concurrent()
        for i in range(limit):
            key = "%s%d" % (SLOT_KEY_PREFIX, i)
            try:
                if cache.get(key) == task_id:
                    cache.delete(key)
                    return True
            except Exception:  # noqa: BLE001
                continue
    except Exception:  # noqa: BLE001
        logger.warning("释放巡检槽位失败 task=%s", task_id, exc_info=True)
    return False


def _update_task(task, *fields):
    """按字段名更新 task 的这些字段 (值从 task 对象上取)。

    ## ⚠️ 为什么不用 save(update_fields=...)
    Django 的 `save(update_fields=[...])` 在目标行**不存在**时抛
    `DatabaseError: Save with update_fields did not affect any rows`。

    巡检期间 task 完全可能被并发删掉 (DBA 手动删任务 / 批量测试清理 /
    重跑时清旧任务)。一旦抛异常:
        except 分支里的 save 会**再抛一次** →
        task 永远停在 running → 变成僵尸任务 (DBA-bug 46 的教训: 卡在 running)。

    → 改用 queryset.update(): 行不存在时静默返回 0, 不抛异常。

    实测证据: 134 dev qcluster 日志
        `Failed 'sql.extensions.sql_inspect.tasks.run_inspect' (xxx) -
         Save with update_fields did not affect any rows.`
    """
    values = {name: getattr(task, name) for name in fields}
    return InspectTask.objects.filter(pk=task.pk).update(**values)


# ===========================================================================
# 入口: HTTP 端点调用
# ===========================================================================

def create_inspect_task(instance, user, db_name="", source="manual"):
    """建 task + 排异步任务, 立即返回。

    Args:
        instance: 目标实例
        user:     创建人 (定时巡检时是定时配置的创建人)
        db_name:  发起时的备注 (MySQL 是实例级巡检, 不作为巡检参数)
        source:   manual / batch / schedule

    Returns:
        InspectTask
    """
    task = InspectTask.objects.create(
        instance=instance,
        db_name=db_name or "",
        status="queued",
        created_by=user,
        source=source,
    )
    # 巡检标识要在 task 建出来之后才有 (archery-<task_id>)
    task.inspector_token = build_inspector_token(task.id)
    _update_task(task, "inspector_token")
    schedule_run(task.id)
    return task


def schedule_run(task_id):
    """排一次 run_inspect。"""
    async_task(
        "sql.extensions.sql_inspect.tasks.run_inspect",
        task_id,
        group=POLL_GROUP,
        timeout=-1,
    )


# ===========================================================================
# 第一步: 触发巡检
# ===========================================================================

def run_inspect(task_id):
    """执行一次巡检: 调 RaccoonX 触发 + 落 task_id + 排下一次轮询。"""
    task = InspectTask.objects.filter(pk=task_id).first()
    if task is None:
        logger.warning("run_inspect: task %s 不存在", task_id)
        return
    if task.status not in ("queued", "running"):
        return

    # ---- 并发闸门: 抢不到就等一等再试 (别把 RaccoonX 打挂) ----
    slot_key = ""
    for attempt in range(SLOT_MAX_RETRY):
        slot_key = _acquire_inspect_slot(task_id)
        if slot_key:
            break
        logger.info("巡检并发已满 (%s), task=%s 第 %s 次等待",
                    _max_concurrent(), task_id, attempt + 1)
        time.sleep(SLOT_WAIT_SECONDS)
    if not slot_key:
        task.status = "failed"
        task.error_message = "巡检排队超时: 并发上限 %s, 等待 %s 秒仍未轮到" % (
            _max_concurrent(), SLOT_WAIT_SECONDS * SLOT_MAX_RETRY,
        )
        task.finished_at = timezone.now()
        _update_task(task, "status", "error_message", "finished_at")
        return

    try:
        creds = get_inspect_creds(task.instance)
        client = RaccoonXClient()
        resp = client.trigger_inspect(
            creds, inspector=task.inspector_token or build_inspector_token(task.id),
        )
        rc_id = resp.get("task_id") or resp.get("id")
        if not rc_id:
            raise RaccoonXError("RaccoonX 未返回 task_id: %s" % str(resp)[:300])
        task.raccoonx_task_id = str(rc_id)
        task.status = "running"
        _update_task(task, "raccoonx_task_id", "status")
    except Exception as exc:  # noqa: BLE001
        logger.exception("run_inspect 触发失败 task=%s", task_id)
        _release_inspect_slot(task_id)
        task.status = "failed"
        task.error_message = "触发巡检失败: %s" % exc
        task.finished_at = timezone.now()
        _update_task(task, "status", "error_message", "finished_at")
        return

    # 排下一次轮询
    schedule_poll(task.id, 0)


def schedule_poll(task_id, poll_count=0):
    """排一次轮询任务。"""
    async_task(
        "sql.extensions.sql_inspect.tasks.poll_inspect",
        task_id,
        poll_count,
        group=POLL_GROUP,
        timeout=-1,
    )


# ===========================================================================
# 第二步: 轮询
# ===========================================================================

def poll_inspect(task_id, poll_count=0):
    """轮询一次: 查状态 → 未结束就再排一次; 结束就解析落库。"""
    interval = getattr(settings, "CUSTOM_SQL_INSPECT_POLL_INTERVAL", 5)
    max_poll = getattr(settings, "CUSTOM_SQL_INSPECT_MAX_POLL", 120)

    task = InspectTask.objects.filter(pk=task_id).first()
    if task is None or task.status in TERMINAL_STATUSES:
        return

    time.sleep(interval)

    try:
        client = RaccoonXClient()
        data = client.get_task(task.raccoonx_task_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("poll_inspect 查询失败 task=%s err=%s", task_id, exc)
        if poll_count + 1 >= max_poll:
            _release_inspect_slot(task_id)
            task.status = "failed"
            task.error_message = "RaccoonX 轮询超时 (%d 次): %s" % (max_poll, exc)
            task.finished_at = timezone.now()
            _update_task(task, "status", "error_message", "finished_at")
        else:
            schedule_poll(task_id, poll_count + 1)
        return

    rc_status = str(data.get("status") or "").lower()
    if rc_status in ("success", "done", "completed", "finished"):
        _finalize(task, data)
    elif rc_status in ("failed", "error", "cancelled"):
        _release_inspect_slot(task_id)
        task.status = "failed"
        task.error_message = str(
            data.get("error") or data.get("message") or "RaccoonX 巡检失败"
        )
        task.finished_at = timezone.now()
        _update_task(task, "status", "error_message", "finished_at")
    else:
        if poll_count + 1 >= max_poll:
            task.status = "failed"
            task.error_message = "RaccoonX 轮询超时 (%d 次 × %ds)" % (max_poll, interval)
            task.finished_at = timezone.now()
            _update_task(task, "status", "error_message", "finished_at")
        else:
            schedule_poll(task_id, poll_count + 1)


# ===========================================================================
# 第三步: 终态落库
# ===========================================================================

def _fetch_issues_with_retry(client, token):
    """按 token 取 issue 清单, 失败重试。

    RaccoonX 状态先变 success、报告文件稍后才落盘的情况实测存在,
    所以这里重试几次再放弃。
    """
    last_err = None
    for attempt in range(REPORT_FETCH_RETRIES):
        try:
            issues, report = client.fetch_issues_by_token(token)
            if issues:
                return issues, report
            last_err = "报告里没有 auto_analyze 数据"
        except Exception as exc:  # noqa: BLE001
            last_err = str(exc)
        if attempt + 1 < REPORT_FETCH_RETRIES:
            time.sleep(REPORT_FETCH_INTERVAL)
    logger.warning("取 issue 清单失败 token=%s: %s", token, last_err)
    return [], None


def _finalize(task, data):
    """终态: 解析结果落库 + 自算索引建议。"""
    started = task.created_at
    try:
        client = RaccoonXClient()
        token = task.inspector_token or build_inspector_token(task.id)
        issues, report = _fetch_issues_with_retry(client, token)

        counts = parse_result(task, data, issues)

        if report:
            name = str(report.get("name") or "")
            task.report_url = name
            _update_task(task, "report_url")
            logger.info(
                "巡检结果落库 task=%s 报告=%s issue=%d (高%d 中%d 低%d 提示%d)",
                task.id, name, sum(counts.values()),
                counts["high"], counts["medium"], counts["low"], counts["info"],
            )

        # Archery 侧自算索引建议 (路 2 核心) —— 失败不阻断
        advices, skips = generate_index_advice(task)
        logger.info(
            "自算索引建议 task=%s 建议=%d 跳过=%d", task.id, advices, skips,
        )

        # CUSTOM-MODIFIED: Phase 2 采集资源水位 @ 2026-10-29 @ mavis
        # 关联 changelog: docs/changelogs/2026-10-29_sql-inspect-phase2-metric-trend-baseline.md
        # 趋势图需要连续的水位点 —— 每次巡检结束顺手采一条。
        # 失败**绝不**影响巡检结论 (采集是锦上添花, 巡检才是主菜)。
        try:
            from .services.metrics_collector import save_metrics

            metric = save_metrics(task.instance, task=task)
            if metric is not None:
                logger.info("资源水位采集完成 task=%s metric=%s", task.id, metric.id)
            else:
                logger.warning("资源水位采集为空 task=%s", task.id)
        except Exception:  # noqa: BLE001
            logger.warning("资源水位采集失败 task=%s", task.id, exc_info=True)

        task.status = "success"
    except Exception as exc:  # noqa: BLE001
        logger.exception("解析巡检结果失败 task=%s", task.id)
        task.status = "failed"
        task.error_message = "解析结果失败: %s" % exc

    if started:
        task.duration_seconds = max(
            0, int((timezone.now() - started).total_seconds()),
        )
    task.finished_at = timezone.now()
    _update_task(task, "status", "error_message", "finished_at", "duration_seconds")

    # 释放并发槽位 (失败路径也要放, 否则槽位要等 TTL 才回收)
    _release_inspect_slot(task.id)

    # 通知 (Phase 1.5 B5): 失败不发, 手动触发不发
    if task.status == "success":
        try:
            from .services.notify import notify_inspect_done

            notify_inspect_done(task)
        except Exception:  # noqa: BLE001
            # 通知失败**绝不**影响巡检结果
            logger.warning("巡检通知失败 task=%s", task.id, exc_info=True)


# ===========================================================================
# 批量体检 (Phase 1.5 B2)
# ===========================================================================


def create_batch_tasks(instances, user, db_name=""):
    """按一组实例批量建巡检任务。

    同一实例已有在跑的任务就跳过 (不重复建) —— 否则批量点两遍会起两轮巡检。

    Returns:
        tuple[list[int], list[str]] —— (新建的 task id 列表, 被跳过的实例名列表)
    """
    created = []
    skipped = []
    for instance in instances:
        running = InspectTask.objects.filter(
            instance=instance, status__in=("queued", "running"),
        ).count()
        if running:
            skipped.append(instance.instance_name)
            continue
        try:
            task = create_inspect_task(
                instance, user, db_name=db_name, source="batch",
            )
            created.append(task.id)
        except Exception:  # noqa: BLE001
            logger.exception("批量建任务失败 instance=%s", instance.id)
            skipped.append(instance.instance_name)
    return created, skipped


# ===========================================================================
# 定时巡检入口 (Phase 1.5 B1)
# ===========================================================================


def scheduled_run(schedule_id):
    """django-q2 定时任务的入口。

    django-q2 的 ``func`` 用字符串路径 ``"模块路径.函数名"`` 调到这里,
    ``args`` 是 JSON 数组 ``[schedule_id]`` (见 services/scheduler.py)。

    ## 为什么走这条链路而不是 RaccoonX 自带的 scheduler
    详见 services/scheduler.py 顶部注释 —— 两个独立原因:
    job 存明文密码 + 没有 inspector token 导致报告匹配不上。

    Returns:
        list[int] —— 新建的 task id
    """
    from .models import InspectSchedule

    # 防御: django-q2 投递任务时若 args 是非 tuple 的单值, 会被包成 ([2],)
    # → 这里收到的是 list 而不是 int。取第一个元素 (见 services/scheduler.py 的注释)。
    if isinstance(schedule_id, (list, tuple)):
        schedule_id = schedule_id[0] if schedule_id else None

    schedule = InspectSchedule.objects.filter(pk=schedule_id).first()
    if schedule is None:
        logger.warning("定时巡检 #%s 不存在, 跳过", schedule_id)
        return []
    if not schedule.enabled:
        logger.info("定时巡检 #%s 已停用, 跳过", schedule_id)
        return []

    instances = list(schedule.instances.all())
    if not instances:
        logger.info("定时巡检 #%s 没配实例, 跳过", schedule_id)
        return []

    created, skipped = create_batch_tasks(
        instances, schedule.created_by, db_name=schedule.db_names or "",
    )
    # 批量建的是 batch 来源, 这里改成 schedule 以便通知走定时口径
    InspectTask.objects.filter(id__in=created).update(source="schedule")

    schedule.last_run_at = timezone.now()
    InspectSchedule.objects.filter(pk=schedule.pk).update(last_run_at=schedule.last_run_at)
    logger.info(
        "定时巡检 #%s (%s) 执行完毕: 新建 %s 个, 跳过 %s 个",
        schedule_id, schedule.name, len(created), len(skipped),
    )
    return created


# ===========================================================================
# 定时指标采集 (Phase 2 P1-1 / P2)
# ===========================================================================
#
# CUSTOM-MODIFIED: RaccoonX 接入 Archery Phase 2 @ 2026-10-29 @ mavis
# 关联 changelog: docs/changelogs/2026-10-29_sql-inspect-phase2-metric-trend-baseline.md


## 定时水位采集的并发锁键
##
## Phase 3 改动 (2026-10-30): 采样频率提到 1 分钟一档后, **必须加锁**。
##   最坏情况: 目标 MySQL 挂住 (read_timeout=30s) × 19 个实例 = 570 秒 > 60 秒,
##   下一轮就会**重入** → 同一时刻产生重复采样, 增量算法会被污染。
METRICS_LOCK_KEY = "sql_inspect:metrics:collect_lock"
METRICS_LOCK_TTL = 300  # 5 分钟, 覆盖最坏情况的采集时长


def _metric_retention_days():
    """水位快照保留天数 (Phase 3)。"""
    try:
        return max(1, int(getattr(settings, "CUSTOM_SQL_INSPECT_METRIC_RETENTION_DAYS", 30)))
    except (TypeError, ValueError):
        return 30


def purge_old_metrics(days=None):
    """删除过期的水位快照 (Phase 3)。

    1 分钟一档 × 19 个实例 = 27,360 行/天, 不清理的话一年上千万行。
    挂在采集任务里顺带做 —— 删 0 行是常态, 不需要单独开一个调度器。

    Returns:
        int —— 删掉的行数
    """
    from .models import InspectMetric

    days = days or _metric_retention_days()
    cutoff = timezone.now() - timedelta(days=days)
    try:
        deleted, _ = InspectMetric.objects.filter(collected_at__lt=cutoff).delete()
    except Exception:  # noqa: BLE001
        logger.warning("清理过期水位快照失败", exc_info=True)
        return 0
    if deleted:
        logger.info("清理过期水位快照 %s 条 (保留 %s 天)", deleted, days)
    return deleted


def collect_all_metrics():
    """定时采集资源水位 (django-q2 入口)。

    采集范围 = **已经被纳入巡检管理的实例**:
      - 跑过巡检的 (InspectTask 里有它的记录)
      - 或被某个启用的定时巡检引用着
    → 不会去碰用户没管的实例, 也不碰 RaccoonX 都没配过的。

    ## CUSTOM-MODIFIED: RaccoonX 接入 Archery Phase 3 @ 2026-10-30 @ mavis
    ## 关联 changelog: docs/changelogs/2026-10-30_sql-inspect-highfreq-delta-view.md

    Returns:
        dict: {"total": n, "ok": n, "fail": n}
    """
    from .models import InspectSchedule, InspectTask
    from .services.metrics_collector import save_metrics

    # ---- 并发锁: 上一轮还没跑完就跳过本轮 (1 分钟一档时必须) ----
    cache = _cache()
    if not cache.add(METRICS_LOCK_KEY, 1, timeout=METRICS_LOCK_TTL):
        logger.info("上一轮水位采集还在跑, 跳过本轮")
        return {"total": 0, "ok": 0, "fail": 0, "skipped": True}

    try:
        return _collect_all_metrics_inner(save_metrics, InspectSchedule, InspectTask)
    finally:
        cache.delete(METRICS_LOCK_KEY)


def _collect_all_metrics_inner(save_metrics, InspectSchedule, InspectTask):
    instance_ids = set(
        InspectTask.objects.values_list("instance_id", flat=True).distinct()
    )
    for schedule in InspectSchedule.objects.filter(enabled=True):
        instance_ids.update(
            schedule.instances.values_list("id", flat=True)
        )

    if not instance_ids:
        logger.info("没有纳入巡检管理的实例, 跳过本次水位采集")
        return {"total": 0, "ok": 0, "fail": 0}

    from sql.models import Instance

    instances = list(Instance.objects.filter(id__in=instance_ids))
    stat = {"total": len(instances), "ok": 0, "fail": 0}
    for instance in instances:
        try:
            metric = save_metrics(instance)
        except Exception:  # noqa: BLE001
            logger.warning("定时水位采集失败 instance=%s", instance.id, exc_info=True)
            stat["fail"] += 1
            continue
        if metric is None:
            stat["fail"] += 1
        else:
            stat["ok"] += 1

    logger.info("定时水位采集完成: %s", stat)

    # ---- 顺带清理过期快照 (Phase 3) ----
    try:
        purge_old_metrics()
    except Exception:  # noqa: BLE001
        logger.warning("清理过期水位快照异常 (不影响采集结果)", exc_info=True)

    return stat
