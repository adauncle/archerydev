"""数据库巡检 —— 页面视图 + AJAX 端点。

## CUSTOM-MODIFIED: RaccoonX 接入 Archery Phase 1 (路 2) @ 2026-10-29 @ mavis
## 关联设计: docs/designs/2026-10-28_raccoonx-integration-design-v2.md §3.9 + §4
## 关联 changelog: docs/changelogs/2026-10-29_raccoonx-phase1-implementation.md

AJAX 统一返回: {"status": 0/1, "msg": "...", "data": {...}}
"""

import logging
from datetime import timedelta

from django.contrib.auth.decorators import permission_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Avg, Count, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from .models import InspectFinding, InspectIndexAdvice, InspectTask
from .services.issue_normalizer import LEVEL_LABELS, LEVEL_ORDER
from .services.perm_guard import can_access_instance, visible_instances

logger = logging.getLogger("default")

## 每页条数
PAGE_SIZE = 20
## 状态筛选的可选值
STATUS_FILTERS = ("", "queued", "running", "success", "failed", "cancelled")


def _ok(data=None, msg=""):
    return JsonResponse({"status": 0, "msg": msg, "data": data or {}})


def _err(msg, code=1):
    return JsonResponse({"status": code, "msg": msg, "data": {}})


def _get_visible_task(request, task_id):
    """取任务, 并做实例可见性校验 (越权 → None)。"""
    task = get_object_or_404(InspectTask, pk=task_id)
    if not can_access_instance(request.user, task.instance):
        return None
    return task


# ===========================================================================
# 页面
# ===========================================================================

@permission_required("sql_inspect.view_inspecttask", raise_exception=True)
def task_list(request):
    """巡检任务列表页。"""
    instances = visible_instances(request.user)
    instance_id = request.GET.get("instance") or ""
    status = request.GET.get("status") or ""
    keyword = (request.GET.get("q") or "").strip()
    days = request.GET.get("days") or ""

    qs = InspectTask.objects.filter(instance__in=instances).select_related("instance")

    if instance_id:
        qs = qs.filter(instance_id=instance_id)
    if status in STATUS_FILTERS and status:
        qs = qs.filter(status=status)
    if keyword:
        qs = qs.filter(
            Q(instance__instance_name__icontains=keyword)
            | Q(db_name__icontains=keyword)
            | Q(inspector_token__icontains=keyword)
        )
    if days:
        try:
            span = int(days)
        except (TypeError, ValueError):
            span = 0
        if span > 0:
            qs = qs.filter(
                created_at__gte=timezone.now() - timedelta(days=span)
            )

    qs = qs.order_by("-created_at", "-id")

    # 统计卡 (跟 ddl_gh_ost/task_list.html 同款)
    all_qs = InspectTask.objects.filter(instance__in=instances)
    stats = {
        "total": all_qs.count(),
        "running": all_qs.filter(status__in=("queued", "running")).count(),
        "high_risk": all_qs.filter(risk_high__gt=0).count(),
        "avg_score": all_qs.filter(status="success").aggregate(
            v=Avg("health_score"))["v"],
    }

    paginator = Paginator(qs, PAGE_SIZE)
    page_number = request.GET.get("page") or 1
    page = paginator.get_page(page_number)

    context = {
        "tasks": page.object_list,
        "page": page,
        "paginator": paginator,
        "instances": instances,
        "instance_choices": instances,
        "selected_instance": instance_id,
        "selected_status": status,
        "keyword": keyword,
        "selected_days": days,
        "stats": stats,
        "status_filters": STATUS_FILTERS,
        "level_labels": LEVEL_LABELS,
        "running_count": stats["running"],
    }
    return render(request, "sql_inspect/task_list.html", context)


@permission_required("sql_inspect.view_inspecttask", raise_exception=True)
def task_detail(request, task_id):
    """巡检详情页 (决策 C 的核心落地页)。"""
    task = _get_visible_task(request, task_id)
    if task is None:
        raise PermissionDenied("无权访问该实例的巡检任务")

    findings = list(task.findings.all().order_by("id"))
    grouped = {level: [] for level in LEVEL_ORDER}
    for item in findings:
        grouped.setdefault(item.level, []).append(item)

    advices = list(task.index_advices.all().order_by(
        "-rows_examined", "affected_table", "affected_column",
    ))
    advice_grouped = {level: [] for level in LEVEL_ORDER}
    for item in advices:
        advice_grouped.setdefault(item.level, []).append(item)

    context = {
        "task": task,
        "grouped": grouped,
        "advice_grouped": advice_grouped,
        "advices": advices,
        "skips": task.index_skips or [],
        "level_labels": LEVEL_LABELS,
        "level_order": LEVEL_ORDER,
        "finding_total": len(findings),
        "advice_total": len(advices),
    }
    return render(request, "sql_inspect/task_detail.html", context)


# ===========================================================================
# AJAX 端点
# ===========================================================================

@permission_required("sql_inspect.add_inspecttask", raise_exception=True)
@require_http_methods(["POST"])
def api_start(request):
    """一键巡检: 建任务 + 排异步。"""
    instance_id = request.POST.get("instance_id") or ""
    db_name = (request.POST.get("db_name") or "").strip()

    instances = visible_instances(request.user)
    instance = instances.filter(pk=instance_id).first()
    if instance is None:
        return _err("实例不存在或无权限")

    # 防止重复提交: 同一实例已有在跑的任务
    running = InspectTask.objects.filter(
        instance=instance, status__in=("queued", "running"),
    ).count()
    if running:
        return _err("该实例已有 %d 个巡检任务在跑, 请等它结束" % running)

    from .tasks import create_inspect_task

    try:
        task = create_inspect_task(instance, request.user, db_name=db_name)
    except Exception as exc:  # noqa: BLE001
        logger.exception("创建巡检任务失败")
        return _err("创建巡检任务失败: %s" % exc)

    return _ok({"task_id": task.id}, "已提交, 巡检在后台执行")


@permission_required("sql_inspect.view_inspecttask", raise_exception=True)
@require_http_methods(["GET"])
def api_task_status(request, task_id):
    """查任务状态 (列表页轮询用)。"""
    task = _get_visible_task(request, task_id)
    if task is None:
        return _err("任务不存在或无权限")

    progress_hint = ""
    if task.status == "queued":
        progress_hint = "排队中"
    elif task.status == "running":
        progress_hint = "巡检中 (RaccoonX 正在扫描)"
    elif task.status == "failed":
        progress_hint = task.error_message[:200]

    return _ok({
        "id": task.id,
        "status": task.status,
        "status_display": task.get_status_display(),
        "health_score": task.health_score,
        "risk_high": task.risk_high,
        "risk_medium": task.risk_medium,
        "risk_low": task.risk_low,
        "risk_info": task.risk_info,
        "progress_hint": progress_hint,
    })


@permission_required("sql_inspect.view_inspecttask", raise_exception=True)
@require_http_methods(["GET"])
def api_copy_sql(request, task_id, finding_id):
    """取 finding 的建议 SQL 原文。

    ⚠️ 设计意图: **前端不要把 SQL 直接塞进 HTML** (转义/XSS 风险 + 复制不完整)。
    前端点"复制" → AJAX 拿原文 → 写进剪贴板 → 同时填充可编辑文本区。
    """
    task = _get_visible_task(request, task_id)
    if task is None:
        return _err("任务不存在或无权限")
    finding = InspectFinding.objects.filter(pk=finding_id, task=task).first()
    if finding is None:
        # AJAX 端点不返回 HTML 404 页, 返回 JSON + 404 状态码
        resp = _err("finding 不存在或不属于该任务", code=404)
        resp.status_code = 404
        return resp
    return _ok({
        "suggested_sql": finding.suggested_sql,
        "title": finding.title,
        "category": finding.category,
        "level": finding.level,
        "affected_object": finding.affected_object,
    })


@permission_required("sql_inspect.view_inspecttask", raise_exception=True)
@require_http_methods(["GET"])
def api_copy_advice_sql(request, task_id, advice_id):
    """取索引建议的建索引 DDL 原文 (路 2 核心产物的复制通道)。"""
    task = _get_visible_task(request, task_id)
    if task is None:
        return _err("任务不存在或无权限")
    advice = InspectIndexAdvice.objects.filter(pk=advice_id, task=task).first()
    if advice is None:
        resp = _err("索引建议不存在或不属于该任务", code=404)
        resp.status_code = 404
        return resp
    return _ok({
        "suggested_sql": advice.suggested_sql,
        "title": "建议为 %s 建索引" % advice.affected_object,
        "category": "index",
        "level": advice.level,
        "affected_object": advice.affected_object,
    })


@permission_required("sql_inspect.change_inspecttask", raise_exception=True)
@require_http_methods(["POST"])
def api_cancel(request, task_id):
    """取消巡检 (只能取消还在跑的)。"""
    task = _get_visible_task(request, task_id)
    if task is None:
        return _err("任务不存在或无权限")
    if task.status in ("success", "failed", "cancelled"):
        return _err("任务已结束, 无法取消")
    task.status = "cancelled"
    task.finished_at = timezone.now()
    task.save(update_fields=["status", "finished_at"])
    return _ok({"status": task.status}, "已取消")


@permission_required("sql_inspect.add_inspecttask", raise_exception=True)
@require_http_methods(["POST"])
def api_rerun(request, task_id):
    """重新巡检: 用同一个实例建新任务。"""
    task = _get_visible_task(request, task_id)
    if task is None:
        return _err("任务不存在或无权限")

    running = InspectTask.objects.filter(
        instance=task.instance, status__in=("queued", "running"),
    ).count()
    if running:
        return _err("该实例已有 %d 个巡检任务在跑, 请等它结束" % running)

    from .tasks import create_inspect_task

    try:
        new_task = create_inspect_task(
            task.instance, request.user, db_name=task.db_name,
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("重新巡检失败")
        return _err("重新巡检失败: %s" % exc)
    return _ok({"task_id": new_task.id}, "已提交新的巡检任务")
