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
    _mark_batch_finished(batch)
    logger.info("慢查分析分片 %s/%s 结束" % (batch_id, shard_index))


def _mark_batch_finished(batch):
    """批次进入终态时回写 ``finish_time``（**幂等**）。

    ## CUSTOM-MODIFIED: 2026-12-24 修批量链路 finish_time 恒为空 @ mavis
    ## 关联变更: docs/changelogs/2026-12-24_slowquery-prod-real-batch-findings.md §2

    ★ 背景: ``finish_time`` 全仓库**只有单条入口**（``views.start_single``）写；
      **批量/分片链路没人写** ⇒ 110 prod 上真跑一批（batch_id=1，3 条目全 success）
      跑完后 ``finish_time`` 仍是 NULL ⇒ 批次进度/详情接口对外承诺的
      ``finish_time`` 字段在批量场景恒为空（同一个字段两种语义）。

    ★ 与"批次终态只由条目派生"（设计稿 §5.4）**不冲突**:
      这里**不写状态**，只写"结束时间"这个时间戳；
      终态判定仍用**条目状态派生**（``item_status_counts``），
      不引入第三个状态来源。

    ★ 幂等: 已有值不覆盖 ⇒ 多片并发时先到先写，后到的片不改动。
    写失败只记日志、不影响条目结果（worker 纪律 1：不 raise）。
    """
    try:
        batch.refresh_from_db()
        counts = batch.item_status_counts()
        if not counts.get("total"):
            return
        if counts.get("pending") or counts.get("running"):
            return  # 还有条目没跑完 ⇒ 不是终态
        if batch.finish_time:
            return  # 已有值（先到的片写过了）⇒ 不覆盖
        batch.finish_time = datetime.datetime.now()
        batch.save(update_fields=["finish_time"])
        logger.info("慢查分析批次 %s 进入终态，finish_time=%s" % (batch.id, batch.finish_time))
    except Exception as exc:  # pragma: no cover - 兜底：不因结束时间写失败而丢结果
        logger.error("慢查分析批次 %s 回写 finish_time 失败\n%s" % (batch.id, exc))
