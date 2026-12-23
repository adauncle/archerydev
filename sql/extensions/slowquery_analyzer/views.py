# -*- coding: utf-8 -*-
"""慢查分析 —— 视图（Phase 1：单条分析）。

## CUSTOM-MODIFIED: 2026-12-22 新增 @ mavis
## 关联设计: docs/designs/2026-12-22_slowquery-analysis-export-design.md §5.1
## 关联变更: docs/changelogs/2026-12-22_slowquery-phase1-l1-l2-report.md

Phase 1 只有两个端点：

* ``POST /slowquery/analysis/start_single/`` —— 单条触发（**同步执行**，Phase 1 不引入 django-q）
* ``GET  /slowquery/analysis/item/<id>/``      —— 取单条完整报告
"""

import datetime
import logging

import simplejson as json
from django.contrib.auth.decorators import permission_required
from django.http import HttpResponse

from sql.models import Instance
from sql.utils.resource_group import user_instances

from .models import SlowQueryAnalysisBatch, SlowQueryAnalysisItem
from .services import collector, engine

logger = logging.getLogger("default")


def _json(data, status=0, msg=""):
    body = {"status": status, "msg": msg, "data": data}
    return HttpResponse(json.dumps(body), content_type="application/json")


@permission_required("sql.slowquery_analyze", raise_exception=True)
def start_single(request):
    """单条触发分析。

    POST 参数：instance_name / SQLId(checksum) / engine_level / StartTime / EndTime / db_name
    """
    instance_name = request.POST.get("instance_name")
    checksum = request.POST.get("SQLId") or request.POST.get("checksum")
    # 默认档位是 online（设计稿 §3.3）—— Phase 2 才有真正的在线 EXPLAIN
    engine_level = request.POST.get("engine_level") or "online"
    start_time = request.POST.get("StartTime")
    end_time = request.POST.get("EndTime")
    db_name = request.POST.get("db_name") or ""

    if not instance_name or not checksum:
        return _json({}, status=1, msg="缺少参数：instance_name / SQLId")

    try:
        instance = Instance.objects.get(instance_name=instance_name)
    except Instance.DoesNotExist:
        return _json({}, status=1, msg="实例不存在")

    # 服务端权限校验（与 sql/slowlog.py 同一口径）
    try:
        user_instances(request.user, db_type=[instance.db_type]).get(
            instance_name=instance_name
        )
    except Exception:
        return _json({}, status=1, msg="你所在组未关联该实例")

    # Redis 实例的慢日志结构完全不同，本期只支持 MySQL
    if instance.db_type != "mysql":
        return _json({}, status=1, msg="当前仅支持 MySQL 实例的慢日志分析")

    try:
        data = collector.collect_single(
            instance,
            checksum,
            start_time=start_time,
            end_time=end_time,
            db_name=db_name,
        )
    except collector.CollectError as exc:
        return _json({}, status=1, msg=str(exc))
    except Exception as exc:  # pragma: no cover - 兜底
        logger.error("慢查分析取数失败\n%s" % exc)
        return _json({}, status=1, msg="取数失败：%s" % exc)

    data["instance_name"] = instance.instance_name

    batch = SlowQueryAnalysisBatch(
        instance_name=instance.instance_name,
        db_name=data.get("db_name") or db_name,
        start_time=data.get("start_time"),
        end_time=data.get("end_time"),
        engine_level=engine_level,
        trigger_type="single",
        created_by=getattr(request.user, "username", "") or "",
        created_by_display=getattr(request.user, "display", "") or "",
    )
    batch.save()

    item = SlowQueryAnalysisItem(
        batch=batch,
        checksum=checksum,
        instance_name=instance.instance_name,
        db_name=data.get("db_name") or db_name,
        sql_fingerprint=data.get("fingerprint") or "",
        sql_sample=data.get("sample") or "",
        metrics=data.get("metrics") or {},
        status="running",
    )
    item.save()

    try:
        result = engine.analyze(
            data,
            engine_level=engine_level,
            generated_at=datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            instance=instance,
        )
    except Exception as exc:  # pragma: no cover - 兜底
        logger.error("慢查分析失败\n%s" % exc)
        item.status = "failed"
        item.error_message = "分析失败：%s" % exc
        item.save()
        batch.finish_time = datetime.datetime.now()
        batch.error_message = item.error_message
        batch.save()
        return _json({"batch_id": batch.id, "item_id": item.id}, status=1, msg="分析失败：%s" % exc)

    item.suggestions = result["suggestions"]
    item.report_md = result["report_md"]
    item.analysis_scope = result["analysis_scope"]
    item.engine_used = result["engine_used"]
    item.level = result["level"]
    item.duration_ms = result["duration_ms"]
    # 在线分析留痕：成败 + 原因 + 执行计划快照（设计稿 §10 Phase 2）
    item.explain_plan = {
        "status": result.get("online_status") or "",
        "message": result.get("online_message") or "",
        "plan": result.get("explain") or {},
    }
    item.status = "success"
    item.heartbeat_at = datetime.datetime.now()
    item.save()

    batch.finish_time = datetime.datetime.now()
    batch.save()

    return _json(
        {
            "batch_id": batch.id,
            "item_id": item.id,
            "level": result["level"],
            "analysis_scope": result["analysis_scope"],
            "suggestion_count": len(result["suggestions"]),
            "duration_ms": result["duration_ms"],
        }
    )


@permission_required("sql.menu_slowquery", raise_exception=True)
def item(request, item_id):
    """取单条完整报告。"""
    try:
        obj = SlowQueryAnalysisItem.objects.get(id=item_id)
    except SlowQueryAnalysisItem.DoesNotExist:
        return _json({}, status=1, msg="分析记录不存在")

    return _json(
        {
            "id": obj.id,
            "batch_id": obj.batch_id,
            "instance_name": obj.instance_name,
            "db_name": obj.db_name,
            "checksum": obj.checksum,
            "level": obj.level,
            "analysis_scope": obj.analysis_scope,
            "engine_used": obj.engine_used,
            "status": obj.status,
            "error_message": obj.error_message,
            "duration_ms": obj.duration_ms,
            "suggestions": obj.suggestions,
            "report_md": obj.report_md,
            "explain_plan": obj.explain_plan or {},
            "sql_fingerprint": obj.sql_fingerprint,
            "create_time": obj.create_time.strftime("%Y-%m-%d %H:%M:%S")
            if obj.create_time
            else "",
        }
    )
