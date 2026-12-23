# -*- coding: utf-8 -*-
"""慢查分析 —— 分片 worker（Phase 3）。

## CUSTOM-MODIFIED: 2026-12-23 新增 @ mavis
## 关联设计: docs/designs/2026-12-22_slowquery-analysis-export-design.md §5.3
## 关联变更: docs/changelogs/2026-12-23_slowquery-phase3-batch-topn-progress.md

## worker 函数的三条纪律（全部来自 2026-12-18 工单执行顺序设计的教训 + django-q2 源码核实）

1. **不 raise**：worker 内部把每条 SQL 的异常吃住，写进 ``item.status=failed`` +
   ``error_message``。
   → 依据：django-q2 的 redis broker 是 ``rpush``/``blpop`` 的 fire-and-forget 模型
   （``django_q/brokers/redis_broker.py``），失败任务**不会自动重投**，
   raise 等于静默丢单。
2. **逐条落库**：每条 SQL 分析完立即 ``save()``，不攒到最后。
   → 依据：``Q_CLUSTER.timeout=60``，超时由 guard 判定后**reincarnate 整个 worker 进程**，
   任务在队列里直接消失；逐条落库保证"进程被打死也只丢当前这一条"。
3. **批次终态不依赖 django-q**：``batch.status`` 由条目实时派生，worker 不负责写批次终态。
   → 依据：django-q2 的 ``hook`` / ``post_execute`` 在 worker 被 kill 时不会触发，
   靠它回写必然出现"状态永远停住"。

## 任务参数必须可 JSON 序列化

task package 走 redis ⇒ 只传 int / list[int]；**Instance 对象由 worker 自己取**。
"""

import datetime
import logging

from ..models import SlowQueryAnalysisBatch, SlowQueryAnalysisItem
from . import engine

logger = logging.getLogger("default")


def _item_payload(item, batch):
    """条目 → engine.analyze 的输入。

    ★ 指标快照**用条目里冻结的那份**（触发时取的），worker **不重新取数** ——
    慢日志在持续增长，事后重算会让同一条 SQL 前后指标不一致。
    """
    return {
        "sample": item.sql_sample or "",
        "fingerprint": item.sql_fingerprint or "",
        "db_name": item.db_name or "",
        "metrics": item.metrics or {},
        "start_time": batch.start_time,
        "end_time": batch.end_time,
    }


def analyze_item(item, batch, instance=None):
    """分析单条条目并落库（**不 raise** —— 异常吃住并写进条目）。

    :return: ``(是否成功, 说明)``
    """
    from sql.models import Instance

    if instance is None:
        instance = Instance.objects.filter(instance_name=batch.instance_name).first()

    item.status = "running"
    item.heartbeat_at = datetime.datetime.now()
    item.save()

    try:
        result = engine.analyze(
            _item_payload(item, batch),
            engine_level=batch.engine_level or "online",
            generated_at=datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            instance=instance,
        )
    except Exception as exc:  # ★ 纪律 1：不 raise
        item.status = "failed"
        item.error_message = "分析失败：%s" % exc
        item.heartbeat_at = datetime.datetime.now()
        item.save()
        logger.error("慢查分析条目 %s 失败\n%s" % (item.id, exc))
        return False, str(exc)

    item.suggestions = result.get("suggestions") or []
    item.report_md = result.get("report_md") or ""
    item.analysis_scope = result.get("analysis_scope") or ""
    item.engine_used = result.get("engine_used") or ""
    item.level = result.get("level") or ""
    item.duration_ms = int(result.get("duration_ms") or 0)
    item.explain_plan = {
        "status": result.get("online_status") or "",
        "message": result.get("online_message") or "",
        "plan": result.get("explain") or {},
    }
    item.status = "success"
    item.error_message = ""
    item.heartbeat_at = datetime.datetime.now()
    item.save()  # ★ 纪律 2：逐条落库
    return True, ""


def run_shard(batch_id, shard_index, item_ids):
    """分片 worker 入口。

    :param batch_id: 批次 id
    :param shard_index: 分片序号（只用于日志）
    :param item_ids: 本片要处理的条目 id 列表
    """
    try:
        batch = SlowQueryAnalysisBatch.objects.get(id=batch_id)
    except Exception as exc:
        logger.error("慢查分析分片 %s/%s 取批次失败：%s" % (batch_id, shard_index, exc))
        return

    logger.info(
        "慢查分析分片 %s/%s 开始，共 %s 条" % (batch_id, shard_index, len(item_ids or []))
    )
    for item_id in item_ids or []:
        item = SlowQueryAnalysisItem.objects.filter(id=item_id).first()
        if item is None:
            continue
        if item.status == "success":
            continue  # 已完成（重试时不重复分析）
        analyze_item(item, batch)
    logger.info("慢查分析分片 %s/%s 结束" % (batch_id, shard_index))
