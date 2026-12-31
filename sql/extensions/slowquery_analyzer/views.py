# -*- coding: utf-8 -*-
"""慢查分析 —— 视图（Phase 1 单条 / Phase 3 批量 + 进度页）。

## CUSTOM-MODIFIED: 2026-12-22 新增 @ mavis
## 关联设计: docs/designs/2026-12-22_slowquery-analysis-export-design.md §5.1
## 关联变更: docs/changelogs/2026-12-22_slowquery-phase1-l1-l2-report.md
## 关联变更: docs/changelogs/2026-12-23_slowquery-phase3-batch-topn-progress.md

端点：

* ``POST /slowquery/analysis/start_single/`` —— 单条触发（**同步执行**）
* ``GET  /slowquery/analysis/item/<id>/``      —— 取单条完整报告
* ``POST /slowquery/analysis/start/``          —— **批量**触发（勾选 SQLId 列表）
* ``POST /slowquery/analysis/start_topn/``     —— **TOP N** 触发
* ``GET  /slowquery/analysis/batch_status/<id>/`` —— 进度轮询（含卡死兜底）
* ``GET  /slowquery/analysis/batches/``        —— 批次列表
* ``GET  /slowquery/analysis/batch/<id>/``     —— 批次详情
* ``POST /slowquery/analysis/retry/<item_id>/`` —— 单条重试
* ``GET  /slowquery/analysis/progress/<id>/``  —— 进度页（HTML）
"""

import datetime
import logging

import simplejson as json
from django.conf import settings
from django.contrib.auth.decorators import permission_required
from django.http import HttpResponse
from django.shortcuts import render
from django.views.decorators.http import require_http_methods

from sql.models import Instance
from sql.utils.resource_group import user_instances

from .models import SlowQueryAnalysisBatch, SlowQueryAnalysisItem, SlowQueryCollectTask
from .services import batch as batch_service
from .services import collect as collect_service
from .services import collector, engine
from .services import exporter

logger = logging.getLogger("default")


def _json(data, status=0, msg=""):
    body = {"status": status, "msg": msg, "data": data}
    return HttpResponse(json.dumps(body), content_type="application/json")


def _resolve_instance(request, instance_name):
    """取实例并做权限校验（**与 ``sql/slowlog.py`` 同一口径**）。

    :return: ``(instance, error_response)`` —— 成功时 error_response 为 None
    """
    if not instance_name:
        return None, _json({}, status=1, msg="缺少参数：instance_name")
    try:
        instance = Instance.objects.get(instance_name=instance_name)
    except Instance.DoesNotExist:
        return None, _json({}, status=1, msg="实例不存在")

    try:
        user_instances(request.user, db_type=[instance.db_type]).get(
            instance_name=instance_name
        )
    except Exception:
        return None, _json({}, status=1, msg="你所在组未关联该实例")

    # Redis 实例的慢日志结构完全不同，本期只支持 MySQL
    if instance.db_type != "mysql":
        return None, _json({}, status=1, msg="当前仅支持 MySQL 实例的慢日志分析")
    return instance, None


def _parse_checksums(request):
    """从前端取 checksum 列表（勾选入口）。

    支持 ``SQLId`` / ``SQLIds`` 逗号分隔字符串与 ``SQLIds[]`` 列表三种形态。

    ★ 必须兼容 ``SQLIds[]``：jQuery 的 ``$.ajax`` 在 ``data`` 里放**数组**时，
    默认（``traditional=false``）会序列化成 ``SQLIds[]=a&SQLIds[]=b``，
    **键名带方括号** ⇒ ``request.POST.getlist("SQLIds")`` 取不到（返回空列表）。
    ⇒ 只认 ``SQLIds`` 的话，浏览器点「一键分析」会被后端判成"没勾选"。
    """
    raw = (
        request.POST.getlist("SQLIds")
        or request.POST.getlist("SQLIds[]")
        or request.POST.getlist("SQLId")
    )
    if not raw:
        single = request.POST.get("SQLId")
        raw = [single] if single else []
    out = []
    for item in raw:
        for part in str(item).split(","):
            part = part.strip()
            if part:
                out.append(part)
    return out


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


# ---------------------------------------------------------------- Phase 3：批量 / TOP N


def _create_and_enqueue(request, instance, rows, engine_level, trigger_type):
    """建批次 → 建条目 → 切片入队（**勾选与 TOP N 两条入口共用**）。"""
    try:
        batch_service.check_instance_busy(instance.instance_name)
    except batch_service.BatchLimitError as exc:
        return _json({}, status=1, msg=str(exc))

    try:
        batch = batch_service.create_batch(
            instance,
            db_name=rows[0].get("db_name") if rows else "",
            start_time=rows[0].get("start_time") if rows else None,
            end_time=rows[0].get("end_time") if rows else None,
            engine_level=engine_level,
            trigger_type=trigger_type,
            rows=rows,
            created_by=getattr(request.user, "username", "") or "",
            created_by_display=getattr(request.user, "display", "") or "",
        )
    except batch_service.BatchLimitError as exc:
        return _json({}, status=1, msg=str(exc))

    shards = batch_service.enqueue_shards(batch)
    return _json(
        {
            "batch_id": batch.id,
            "total": len(rows),
            "shards": shards,
            "engine_level": engine_level,
            "trigger_type": trigger_type,
        }
    )


@permission_required("sql.slowquery_analyze", raise_exception=True)
def start(request):
    """**批量**触发分析（勾选入口）。

    POST 参数：instance_name / db_name / StartTime / EndTime / engine_level / SQLId（逗号分隔）
    """
    instance_name = request.POST.get("instance_name")
    engine_level = request.POST.get("engine_level") or "online"
    start_time = request.POST.get("StartTime")
    end_time = request.POST.get("EndTime")
    db_name = request.POST.get("db_name") or ""

    instance, error = _resolve_instance(request, instance_name)
    if error is not None:
        return error

    checksums = _parse_checksums(request)
    if not checksums:
        return _json({}, status=1, msg="请先勾选要分析的 SQL")

    try:
        start_dt, end_dt = collector.time_window(start_time, end_time)
    except collector.CollectError as exc:
        return _json({}, status=1, msg=str(exc))

    try:
        rows = collector.collect_batch(
            instance, checksums, start_dt, end_dt, db_name=db_name
        )
    except Exception as exc:  # pragma: no cover - 兜底
        logger.error("慢查批量取数失败\n%s" % exc)
        return _json({}, status=1, msg="取数失败：%s" % exc)

    if not rows:
        return _json({}, status=1, msg="选中的 SQL 在该时间窗内没有慢日志记录")

    return _create_and_enqueue(request, instance, rows, engine_level, "batch")


@permission_required("sql.slowquery_analyze", raise_exception=True)
def start_topn(request):
    """**TOP N** 触发分析。

    POST 参数：instance_name / db_name / StartTime / EndTime / engine_level / N / sort_key / sort_order
    """
    instance_name = request.POST.get("instance_name")
    engine_level = request.POST.get("engine_level") or "online"
    start_time = request.POST.get("StartTime")
    end_time = request.POST.get("EndTime")
    db_name = request.POST.get("db_name") or ""

    instance, error = _resolve_instance(request, instance_name)
    if error is not None:
        return error

    try:
        n = int(request.POST.get("N") or batch_service.topn_default())
    except (TypeError, ValueError):
        n = batch_service.topn_default()
    if n <= 0:
        return _json({}, status=1, msg="N 必须大于 0")
    try:
        batch_service.check_item_limit(n)
    except batch_service.BatchLimitError as exc:
        return _json({}, status=1, msg=str(exc))

    try:
        start_dt, end_dt = collector.time_window(start_time, end_time)
    except collector.CollectError as exc:
        return _json({}, status=1, msg=str(exc))

    sort_key = request.POST.get("sort_key") or request.POST.get("sortName")
    sort_order = request.POST.get("sort_order") or request.POST.get("sortOrder") or "desc"

    try:
        checksums = collector.list_checksums(
            instance,
            start_dt,
            end_dt,
            db_name=db_name,
            sort_key=sort_key,
            sort_order=sort_order,
            limit=n,
        )
    except Exception as exc:  # pragma: no cover - 兜底
        logger.error("慢查 TOP N 取数失败\n%s" % exc)
        return _json({}, status=1, msg="取数失败：%s" % exc)

    if not checksums:
        return _json({}, status=1, msg="该时间窗内没有慢日志记录")

    try:
        rows = collector.collect_batch(
            instance, checksums, start_dt, end_dt, db_name=db_name
        )
    except Exception as exc:  # pragma: no cover - 兜底
        logger.error("慢查 TOP N 批量聚合失败\n%s" % exc)
        return _json({}, status=1, msg="取数失败：%s" % exc)

    return _create_and_enqueue(request, instance, rows, engine_level, "batch")


@permission_required("sql.menu_slowquery", raise_exception=True)
def batch_status(request, batch_id):
    """批次进度（轮询用）。

    ★ 顺带做一次**卡死兜底**（读时修，幂等）：把「running 且心跳过期」的条目标成 failed。
    """
    try:
        obj = SlowQueryAnalysisBatch.objects.get(id=batch_id)
    except SlowQueryAnalysisBatch.DoesNotExist:
        return _json({}, status=1, msg="批次不存在")

    batch_service.mark_stale_items(obj)

    progress = batch_service.batch_progress(obj)
    items = []
    for item in obj.items.order_by("id"):
        items.append(
            {
                "id": item.id,
                "checksum": item.checksum,
                "level": item.level,
                "status": item.status,
                "analysis_scope": item.analysis_scope,
                "engine_used": item.engine_used,
                "duration_ms": item.duration_ms,
                "error_message": item.error_message,
                "suggestion_count": len(item.suggestions or []),
                "sql_fingerprint": item.sql_fingerprint,
            }
        )
    progress["items"] = items
    progress["instance_name"] = obj.instance_name
    progress["db_name"] = obj.db_name
    progress["engine_level"] = obj.engine_level
    progress["trigger_type"] = obj.trigger_type
    progress["create_time"] = obj.create_time.strftime("%Y-%m-%d %H:%M:%S") if obj.create_time else ""
    progress["finish_time"] = obj.finish_time.strftime("%Y-%m-%d %H:%M:%S") if obj.finish_time else ""
    return _json(progress)


@permission_required("sql.menu_slowquery", raise_exception=True)
def batches(request):
    """批次列表（分页）。

    ★ 分页参数**POST / GET 都要认**：bootstrap-table 的 ``method:'post'`` 会把
    ``queryParams`` 返回的参数放进 **POST body**，而不是 query string ⇒
    只读 ``request.GET`` 的话 page/size/instance_name 永远取不到
    （⇒ 永远返回第 1 页、不过滤实例）。
    """
    def _param(name, default=None):
        value = request.POST.get(name)
        if value in (None, ""):
            value = request.GET.get(name)
        return default if value in (None, "") else value

    try:
        page = max(int(_param("page", 1)), 1)
        size = min(max(int(_param("size", 20)), 1), 100)
    except (TypeError, ValueError):
        page, size = 1, 20

    qs = SlowQueryAnalysisBatch.objects.all()
    instance_name = _param("instance_name")
    if instance_name:
        qs = qs.filter(instance_name=instance_name)

    total = qs.count()
    rows = []
    for obj in qs[(page - 1) * size : page * size]:
        progress = batch_service.batch_progress(obj)
        rows.append(
            {
                "id": obj.id,
                "instance_name": obj.instance_name,
                "db_name": obj.db_name,
                "engine_level": obj.engine_level,
                "trigger_type": obj.trigger_type,
                "created_by": obj.created_by_display or obj.created_by,
                "create_time": obj.create_time.strftime("%Y-%m-%d %H:%M:%S") if obj.create_time else "",
                "finish_time": obj.finish_time.strftime("%Y-%m-%d %H:%M:%S") if obj.finish_time else "",
                "status": progress["status"],
                "total": progress["total"],
                "success": progress["success"],
                "failed": progress["failed"],
                "running": progress["running"],
                "percent": progress["percent"],
            }
        )
    return _json({"total": total, "rows": rows, "page": page, "size": size})


@permission_required("sql.menu_slowquery", raise_exception=True)
def batch_detail(request, batch_id):
    """批次详情（含条目列表）。"""
    try:
        obj = SlowQueryAnalysisBatch.objects.get(id=batch_id)
    except SlowQueryAnalysisBatch.DoesNotExist:
        return _json({}, status=1, msg="批次不存在")

    batch_service.mark_stale_items(obj)
    progress = batch_service.batch_progress(obj)
    items = []
    for item in obj.items.order_by("id"):
        items.append(
            {
                "id": item.id,
                "checksum": item.checksum,
                "level": item.level,
                "status": item.status,
                "analysis_scope": item.analysis_scope,
                "engine_used": item.engine_used,
                "duration_ms": item.duration_ms,
                "error_message": item.error_message,
                "suggestion_count": len(item.suggestions or []),
                "sql_fingerprint": item.sql_fingerprint,
                "report_md": item.report_md,
                "create_time": item.create_time.strftime("%Y-%m-%d %H:%M:%S") if item.create_time else "",
            }
        )
    progress["items"] = items
    progress["instance_name"] = obj.instance_name
    progress["db_name"] = obj.db_name
    progress["engine_level"] = obj.engine_level
    progress["trigger_type"] = obj.trigger_type
    progress["created_by"] = obj.created_by_display or obj.created_by
    progress["create_time"] = obj.create_time.strftime("%Y-%m-%d %H:%M:%S") if obj.create_time else ""
    progress["finish_time"] = obj.finish_time.strftime("%Y-%m-%d %H:%M:%S") if obj.finish_time else ""
    # 导出留痕（Phase 4）—— 前端按时间倒序展示
    progress["export_log"] = list(obj.export_log or [])
    return _json(progress)


# ---------------------------------------------------------------- Phase 4：导出


def _export_mask_enabled():
    """导出是否脱敏（开关默认 False = 不脱敏，已拍板）"""
    return bool(getattr(settings, "CUSTOM_SLOWQUERY_EXPORT_MASK_LITERAL", False))


@permission_required("sql.slowquery_export", raise_exception=True)
@require_http_methods(["GET"])
def export(request, batch_id, fmt):
    """导出批次整改单（xlsx / csv / md / html）。

    CUSTOM-MODIFIED: 2026-12-24 Phase 4 导出 @ mavis
    关联设计: docs/designs/2026-12-22_slowquery-analysis-export-design.md §7 / §8
    关联变更: docs/changelogs/2026-12-24_slowquery-phase4-export.md

    ★ 权限分权：导出用**独立**权限 ``sql.slowquery_export``（不是 ``sql.slowquery_analyze``）——
      能看报告的只读 DBA 不一定能导出（导出把 SQL 明文带出平台）。
    ★ 额外做**实例权限校验**（``user_instances``）—— 同上，导出比"看一眼"敏感得多。
    ★ 每次导出**追加**一条留痕（不含 SQL 原文）。
    """
    fmt = exporter.normalize_format(fmt)
    if not fmt:
        return _json({}, status=1, msg="不支持的导出格式（可选：xlsx / csv / md / html）")

    try:
        obj = SlowQueryAnalysisBatch.objects.get(id=batch_id)
    except SlowQueryAnalysisBatch.DoesNotExist:
        return _json({}, status=1, msg="批次不存在")

    # ---- 实例权限校验（导出把 SQL 明文带出平台 ⇒ 必须校验资源组）
    try:
        instance = Instance.objects.get(instance_name=obj.instance_name)
    except Instance.DoesNotExist:
        return _json({}, status=1, msg="实例不存在")
    try:
        user_instances(request.user, db_type=[instance.db_type]).get(
            instance_name=obj.instance_name
        )
    except Exception:
        return _json({}, status=1, msg="你所在组未关联该实例")

    items = list(obj.items.order_by("id"))
    item_dicts = [
        {
            "checksum": it.checksum,
            "instance_name": it.instance_name,
            "db_name": it.db_name,
            "level": it.level,
            "status": it.status,
            "analysis_scope": it.analysis_scope,
            "engine_used": it.engine_used,
            "duration_ms": it.duration_ms,
            "sql_fingerprint": it.sql_fingerprint,
            "sql_sample": it.sql_sample,
            "metrics": it.metrics,
            "suggestions": it.suggestions,
            "report_md": it.report_md,
            "error_message": it.error_message,
        }
        for it in items
    ]

    counts = obj.item_status_counts()
    now = datetime.datetime.now()
    mask_literal = _export_mask_enabled()
    batch_info = {
        "batch_id": obj.id,
        "instance_name": obj.instance_name,
        "db_name": obj.db_name,
        "start_time": obj.start_time.strftime("%Y-%m-%d %H:%M:%S") if obj.start_time else "",
        "end_time": obj.end_time.strftime("%Y-%m-%d %H:%M:%S") if obj.end_time else "",
        "engine_level": obj.engine_level,
        "trigger_type": obj.trigger_type,
        "created_by": obj.created_by_display or obj.created_by,
        "create_time": obj.create_time.strftime("%Y-%m-%d %H:%M:%S") if obj.create_time else "",
        "status": obj.derive_status(),
        "total": counts.get("total", 0),
        "success": counts.get("success", 0),
        "failed": counts.get("failed", 0),
    }

    data = exporter.build_data(
        batch_info,
        item_dicts,
        mask_literal=mask_literal,
        generated_at=now.strftime("%Y-%m-%d %H:%M:%S"),
    )
    try:
        content, content_type = exporter.render(data, fmt)
    except Exception as exc:  # pragma: no cover - 兜底
        logger.error("慢查导出失败\n%s" % exc)
        return _json({}, status=1, msg="导出失败：%s" % exc)

    filename = exporter.build_filename(obj.instance_name, obj.id, fmt, mask_literal, now)

    # ---- 导出留痕（逐次追加；**不含 SQL 原文**，只有文件名与计数）
    entry = {
        "time": now.strftime("%Y-%m-%d %H:%M:%S"),
        "operator": getattr(request.user, "username", "") or "",
        "operator_display": getattr(request.user, "display", "") or "",
        "format": fmt,
        "masked": mask_literal,
        "item_count": len(item_dicts),
        "filename": filename,
    }
    try:
        obj.export_log = list(obj.export_log or []) + [entry]
        obj.save(update_fields=["export_log"])
    except Exception as exc:  # pragma: no cover - 留痕失败不该让导出失败
        logger.error("慢查导出留痕失败\n%s" % exc)

    response = HttpResponse(content, content_type=content_type)
    response["Content-Disposition"] = 'attachment; filename="%s"' % filename
    response["X-Slowquery-Export-Filename"] = filename
    return response


@permission_required("sql.slowquery_analyze", raise_exception=True)
def retry(request, item_id):
    """单条重试（**走同一套分片链路**，不重新取数 —— 指标快照仍是冻结那份）。"""
    try:
        item = SlowQueryAnalysisItem.objects.get(id=item_id)
    except SlowQueryAnalysisItem.DoesNotExist:
        return _json({}, status=1, msg="分析记录不存在")

    item.status = "pending"
    item.error_message = ""
    item.heartbeat_at = None
    item.save()

    batch_service.enqueue_single_item(item)
    return _json({"item_id": item.id, "batch_id": item.batch_id, "status": item.status})


@permission_required("sql.menu_slowquery", raise_exception=True)
def progress_page(request, batch_id):
    """批次进度页（HTML）。

    新标签页打开 ⇒ 轮询 ``batch_status`` ⇒ 终态后停轮询。
    **不依赖 ``window.open`` 的返回值**（gh-ost 那边踩过 Electron 内置浏览器返回 null 的坑）。
    """
    try:
        obj = SlowQueryAnalysisBatch.objects.get(id=batch_id)
    except SlowQueryAnalysisBatch.DoesNotExist:
        return render(request, "error.html", {"errMsg": "批次不存在"})

    progress = batch_service.batch_progress(obj)
    return render(
        request,
        "slowquery_analyzer/progress_batch.html",
        {
            "batch": obj,
            "progress": progress,
            "batch_id": obj.id,
        },
    )
# ---------------------------------------------------------------- 慢日志采集（手动触发 DB 侧管道）

@permission_required("sql.slowquery_collect", raise_exception=True)
@require_http_methods(["POST"])
def collect_preview(request):
    """**只读**预览：跑两个远端脚本的 ``--dry-run``（不动任何文件）。

    返回两段原始输出，供弹窗展示；前端确认后才真正执行。
    """
    try:
        data = collect_service.preview()
    except collect_service.CollectError as exc:
        return _json({}, status=1, msg=str(exc))
    return _json(data)


@permission_required("sql.slowquery_collect", raise_exception=True)
@require_http_methods(["POST"])
def collect_start(request):
    """真正执行一次采集（**异步**）：先封口，再分析。

    ★ 立即返回 task_id，页面轮询 :func:`collect_status`。
    """
    if not collect_service.is_enabled():
        return _json({}, status=1, msg="慢日志采集未启用")
    task = SlowQueryCollectTask.objects.create(
        host=collect_service.host(),
        created_by=getattr(request.user, "username", "") or "",
        created_by_display=getattr(request.user, "display", "") or "",
    )
    try:
        collect_service.enqueue(task)
    except Exception as exc:  # pragma: no cover - 入队失败
        task.status = "failed"
        task.error_message = "任务入队失败：%s" % exc
        task.save(update_fields=["status", "error_message"])
        return _json({}, status=1, msg="任务入队失败：%s" % exc)
    return _json({"task_id": task.id})


@permission_required("sql.slowquery_collect", raise_exception=True)
def collect_status(request, task_id):
    """采集任务状态与结果（轮询用）。

    ★ 顺带做一次**卡死兜底**（读时修，幂等）：把「running 且心跳过期」的条目标成 failed。
    """
    collect_service.mark_stale_tasks(task_id=task_id)
    obj = SlowQueryCollectTask.objects.filter(id=task_id).first()
    if obj is None:
        return _json({}, status=1, msg="任务不存在")
    return _json(
        {
            "id": obj.id,
            "status": obj.status,
            "host": obj.host,
            "files_analyzed": obj.files_analyzed,
            "fingerprints": obj.fingerprints,
            "events": obj.events,
            "skipped": obj.skipped,
            "failed_files": obj.failed_files,
            "degraded": obj.degraded,
            "cut_output": obj.cut_output,
            "analyze_output": obj.analyze_output,
            "error_message": obj.error_message,
            "created_by": obj.created_by_display or obj.created_by,
            "create_time": obj.create_time.strftime("%Y-%m-%d %H:%M:%S") if obj.create_time else "",
            "finish_time": obj.finish_time.strftime("%Y-%m-%d %H:%M:%S") if obj.finish_time else "",
        }
    )


@permission_required("sql.slowquery_collect", raise_exception=True)
def collect_tasks(request):
    """最近若干次采集任务（审计 + 页面刷新后仍能看到上一次结果）。"""
    collect_service.mark_stale_tasks()
    rows = []
    for obj in SlowQueryCollectTask.objects.all()[:20]:
        rows.append(
            {
                "id": obj.id,
                "status": obj.status,
                "host": obj.host,
                "files_analyzed": obj.files_analyzed,
                "fingerprints": obj.fingerprints,
                "events": obj.events,
                "failed_files": obj.failed_files,
                "created_by": obj.created_by_display or obj.created_by,
                "create_time": obj.create_time.strftime("%Y-%m-%d %H:%M:%S") if obj.create_time else "",
                "finish_time": obj.finish_time.strftime("%Y-%m-%d %H:%M:%S") if obj.finish_time else "",
            }
        )
    return _json({"rows": rows})
