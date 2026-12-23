# -*- coding: utf-8 -*-
"""慢查分析 —— 批次编排（Phase 3）。

## CUSTOM-MODIFIED: 2026-12-23 新增 @ mavis
## 关联设计: docs/designs/2026-12-22_slowquery-analysis-export-design.md §5.3 / §5.4 / §5.5 / §5.6
## 关联变更: docs/changelogs/2026-12-23_slowquery-phase3-batch-topn-progress.md

## 状态只存一处（设计稿 §5.4）

批次终态与计数**全部由条目实时派生**（:meth:`SlowQueryAnalysisBatch.derive_status`），
本模块**不写**批次状态列 —— 状态存两处必然打架。

## 分片调度的关键约束（2026-12-23 在 134 dev 核对 django-q2 1.9 源码）

1. **任务级 ``timeout`` 必须显式传**：worker 里是
   ``timer_value = task.pop("timeout", timeout)`` —— 任务没带 timeout 就用
   ``Conf.TIMEOUT``（= ``Q_CLUSTER["timeout"]`` = **60s**）。
   60s 是**集群默认值**不是"分片超时"：一条 10 条目的分片在 online 档
   很容易超过 60s ⇒ 被判超时 ⇒ **worker 被强制销毁，整个分片丢失**
   （redis broker 是 fire-and-forget，**不重投**）。
   ⇒ 本模块**总是**显式传 ``timeout=CUSTOM_SLOWQUERY_SHARD_TIMEOUT``（默认 900s）。
2. **任务参数必须可 JSON 序列化**：task package 走 redis ⇒ 只传
   int / int / list[int]，**Instance 对象由 worker 自己取**。
"""

import datetime
import logging

from django.conf import settings
from django_q.tasks import async_task

from ..models import SlowQueryAnalysisBatch, SlowQueryAnalysisItem

logger = logging.getLogger("default")

#: 分片任务的函数路径（**字符串形式** —— worker 反序列化后自己 import）
SHARD_TASK_PATH = "sql.extensions.slowquery_analyzer.services.shard.run_shard"


# ---------------------------------------------------------------- 配置

def _setting(name, default):
    """读配置（全部走 settings 里的 ``CUSTOM_SLOWQUERY_*``，环境变量注入）"""
    value = getattr(settings, name, None)
    if value is None or value == "":
        return default
    return value


def shard_size():
    return int(_setting("CUSTOM_SLOWQUERY_SHARD_SIZE", 10))


def max_batch_items():
    return int(_setting("CUSTOM_SLOWQUERY_MAX_BATCH_ITEMS", 100))


def topn_default():
    return int(_setting("CUSTOM_SLOWQUERY_TOPN_DEFAULT", 20))


def shard_timeout():
    return int(_setting("CUSTOM_SLOWQUERY_SHARD_TIMEOUT", 900))


def stale_after():
    return int(_setting("CUSTOM_SLOWQUERY_STALE_AFTER", 600))


# ---------------------------------------------------------------- 配额

class BatchLimitError(Exception):
    """超出配额（条数 / N / 并发）"""


def check_item_limit(count):
    """单批次条数上限（**勾选与 TOP N 两条入口都受此限**）"""
    limit = max_batch_items()
    if int(count or 0) > limit:
        raise BatchLimitError("单批次最多 %d 条，本次 %d 条" % (limit, int(count)))


def check_instance_busy(instance_name):
    """同实例并发批次上限 = 1。

    默认档是 ``online``（要连目标实例取执行计划），两个批次同时打同一实例
    会把实例打满 ⇒ 硬性拒绝。
    """
    busy = (
        SlowQueryAnalysisBatch.objects.filter(instance_name=instance_name)
        .filter(items__status__in=["pending", "running"])
        .distinct()
        .count()
    )
    if busy:
        raise BatchLimitError("该实例已有 %d 个批次在跑，请等它跑完再触发" % busy)


# ---------------------------------------------------------------- 批次

def create_batch(
    instance,
    db_name="",
    start_time=None,
    end_time=None,
    engine_level="online",
    trigger_type="batch",
    rows=None,
    created_by="",
    created_by_display="",
):
    """建批次 + 建条目（``status=pending``）。

    :param rows: :func:`collector.collect_batch` 的返回值（每项含 checksum / sample / metrics）
    :return: ``SlowQueryAnalysisBatch``
    """
    rows = list(rows or [])
    check_item_limit(len(rows))

    batch = SlowQueryAnalysisBatch(
        instance_name=instance.instance_name,
        db_name=db_name or "",
        start_time=start_time,
        end_time=end_time,
        engine_level=engine_level,
        trigger_type=trigger_type,
        created_by=created_by or "",
        created_by_display=created_by_display or "",
    )
    batch.save()

    items = []
    for row in rows:
        item = SlowQueryAnalysisItem(
            batch=batch,
            checksum=row.get("checksum") or "",
            instance_name=instance.instance_name,
            db_name=row.get("db_name") or db_name or "",
            sql_fingerprint=row.get("fingerprint") or "",
            sql_sample=row.get("sample") or "",
            metrics=row.get("metrics") or {},
            status="pending",
        )
        item.save()
        items.append(item)
    return batch


def plan_shards(items, size=None):
    """把条目切成片。

    :return: list of list[item_id]
    """
    size = int(size or shard_size())
    if size <= 0:
        size = 1
    ids = [item.id for item in items]
    return [ids[i : i + size] for i in range(0, len(ids), size)]


def enqueue_shards(batch, items=None, size=None, timeout=None):
    """把分片交给 django-q（**每片一个进程**）。

    :return: 分片数
    """
    if items is None:
        items = list(batch.items.order_by("id"))
    shards = plan_shards(items, size=size)
    timeout = int(timeout or shard_timeout())
    for index, item_ids in enumerate(shards):
        async_task(
            SHARD_TASK_PATH,
            batch.id,
            index,
            item_ids,
            timeout=timeout,
            ack_failure=True,
            group="slowquery-analysis-%s" % batch.id,
            task_name="slowquery-analysis-%s-%s" % (batch.id, index),
        )
    logger.info(
        "慢查分析批次 %s 入队 %s 片（每片 %s 条，timeout=%ss）"
        % (batch.id, len(shards), size or shard_size(), timeout)
    )
    return len(shards)


def enqueue_single_item(item):
    """单条重试：把一个条目单独入队（走同一套分片链路）。"""
    timeout = int(shard_timeout())
    async_task(
        SHARD_TASK_PATH,
        item.batch_id,
        0,
        [item.id],
        timeout=timeout,
        ack_failure=True,
        group="slowquery-analysis-%s" % item.batch_id,
        task_name="slowquery-analysis-%s-retry-%s" % (item.batch_id, item.id),
    )
    return 1


# ---------------------------------------------------------------- 状态派生 / 卡死兜底

def mark_stale_items(batch, seconds=None):
    """卡死兜底（**读时修**，幂等，不依赖任何后台定时任务）。

    worker 被 guard 杀掉时，条目的 ``status`` 会永远停在 ``running``。
    ⇒ 把「running 且心跳早于 now - STALE_AFTER」的条目标记为 failed。

    :return: 被标记的条数
    """
    seconds = int(seconds if seconds is not None else stale_after())
    deadline = datetime.datetime.now() - datetime.timedelta(seconds=seconds)
    stale = batch.items.filter(status="running").filter(heartbeat_at__lt=deadline)
    count = 0
    for item in stale:
        item.status = "failed"
        item.error_message = "分析进程被中断，可重试"
        item.save()
        count += 1
    if count:
        logger.warning("慢查分析批次 %s：%s 条心跳过期，已标记为失败" % (batch.id, count))
    return count


def batch_progress(batch):
    """批次进度（派生，不落库）。

    :return: dict
    """
    counts = batch.item_status_counts()
    done = counts["success"] + counts["failed"] + counts["skipped"]
    total = counts["total"]
    percent = int(done * 100 / total) if total else 0
    return {
        "batch_id": batch.id,
        "status": batch.derive_status(),
        "total": total,
        "pending": counts["pending"],
        "running": counts["running"],
        "success": counts["success"],
        "failed": counts["failed"],
        "skipped": counts["skipped"],
        "done": done,
        "percent": percent,
    }
