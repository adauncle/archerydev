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
# 入口: HTTP 端点调用
# ===========================================================================

def create_inspect_task(instance, user, db_name=""):
    """建 task + 排异步任务, 立即返回。

    Returns:
        InspectTask
    """
    task = InspectTask.objects.create(
        instance=instance,
        db_name=db_name or "",
        status="queued",
        created_by=user,
    )
    # 巡检标识要在 task 建出来之后才有 (archery-<task_id>)
    task.inspector_token = build_inspector_token(task.id)
    task.save(update_fields=["inspector_token"])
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
        task.save(update_fields=["raccoonx_task_id", "status"])
    except Exception as exc:  # noqa: BLE001
        logger.exception("run_inspect 触发失败 task=%s", task_id)
        task.status = "failed"
        task.error_message = "触发巡检失败: %s" % exc
        task.finished_at = timezone.now()
        task.save(update_fields=["status", "error_message", "finished_at"])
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
            task.status = "failed"
            task.error_message = "RaccoonX 轮询超时 (%d 次): %s" % (max_poll, exc)
            task.finished_at = timezone.now()
            task.save(update_fields=["status", "error_message", "finished_at"])
        else:
            schedule_poll(task_id, poll_count + 1)
        return

    rc_status = str(data.get("status") or "").lower()
    if rc_status in ("success", "done", "completed", "finished"):
        _finalize(task, data)
    elif rc_status in ("failed", "error", "cancelled"):
        task.status = "failed"
        task.error_message = str(
            data.get("error") or data.get("message") or "RaccoonX 巡检失败"
        )
        task.finished_at = timezone.now()
        task.save(update_fields=["status", "error_message", "finished_at"])
    else:
        if poll_count + 1 >= max_poll:
            task.status = "failed"
            task.error_message = "RaccoonX 轮询超时 (%d 次 × %ds)" % (max_poll, interval)
            task.finished_at = timezone.now()
            task.save(update_fields=["status", "error_message", "finished_at"])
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
            task.save(update_fields=["report_url"])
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
    task.save(update_fields=[
        "status", "error_message", "finished_at", "duration_seconds",
    ])
