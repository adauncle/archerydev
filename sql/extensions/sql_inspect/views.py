"""数据库巡检 —— 页面视图 + AJAX 端点。

## CUSTOM-MODIFIED: RaccoonX 接入 Archery Phase 1 (路 2) @ 2026-10-29 @ mavis
## 关联设计: docs/designs/2026-10-28_raccoonx-integration-design-v2.md §3.9 + §4
## 关联 changelog: docs/changelogs/2026-10-29_raccoonx-phase1-implementation.md

AJAX 统一返回: {"status": 0/1, "msg": "...", "data": {...}}
"""

import logging
from datetime import timedelta
from urllib.parse import quote

from django.contrib.auth.decorators import permission_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Avg, Count, Q
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from .models import InspectFinding, InspectIndexAdvice, InspectSchedule, InspectTask
from .services.issue_normalizer import LEVEL_LABELS, LEVEL_ORDER
from .services.perm_guard import can_access_instance, is_inspect_admin, visible_instances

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

    # Phase 1.5 B2: 批量体检要用 —— 只把"当前用户可见实例所属的资源组"给出去,
    # 避免出现"勾了组但组里的实例自己看不到"的困惑。
    #
    # ⚠️ 上游 Instance 与 ResourceGroup 是 **ManyToManyField** (sql/models.py:250),
    #    Instance 上**没有 group_id 属性** —— 用 getattr(i,'group_id') 永远拿到 None,
    #    会让资源组下拉恒空 (2026-10-29 修, 见 changelog
    #    docs/changelogs/2026-10-29_sql-inspect-batch-group-m2m-fix.md)。
    #    一个实例可以属于多个资源组, 所以要反着建 map, 不能取"第一个组"。
    from sql.models import ResourceGroup

    visible = list(instances.prefetch_related("resource_group"))
    group_map = {}
    for inst in visible:
        for grp in inst.resource_group.all():
            group_map.setdefault(grp.group_id, []).append(
                {"id": inst.id, "name": inst.instance_name}
            )
    resource_groups = []
    if group_map:
        for group in ResourceGroup.objects.filter(
            group_id__in=list(group_map.keys()), is_deleted=0,
        ).order_by("group_name"):
            resource_groups.append({
                "group_id": group.group_id,
                "group_name": group.group_name,
                "instances": group_map[group.group_id],
            })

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
        "resource_groups": resource_groups,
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
    InspectTask.objects.filter(pk=task.pk).update(status=task.status, finished_at=task.finished_at)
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


# ===========================================================================
# Phase 1.5 · 定时巡检 (B1) / 批量体检 (B2) / 报告下载 (B3)
# ===========================================================================


def _require_schedule_admin(request):
    """定时配置只给运维视角的人 (超管 / DBA 白名单)。

    设计稿 §4.6「P4 定时配置 (Phase 2, 仅 DBA)」。
    """
    if is_inspect_admin(request.user):
        return True
    raise PermissionDenied("仅 DBA 可管理定时巡检配置")


def _valid_cron(expression):
    """校验 cron 表达式 (交给 django-q2 用的 croniter 判)。

    自己写 cron 解析器 = 多一个能写错的地方; 借 django-q2 的依赖来判。
    """
    expression = (expression or "").strip()
    if not expression:
        return False, "cron 表达式为空"
    if len(expression) > 64:
        return False, "cron 表达式过长"
    try:
        from croniter import croniter

        if not croniter.is_valid(expression):
            return False, "cron 表达式不合法: %s" % expression
    except ImportError:
        # 没装 croniter 就只能做基本形状检查
        if len(expression.split()) not in (5, 6):
            return False, "cron 表达式应是 5 或 6 段: %s" % expression
    except Exception as exc:  # noqa: BLE001
        return False, "cron 表达式校验失败: %s" % exc
    return True, ""


@permission_required("sql_inspect.view_inspecttask", raise_exception=True)
def schedule_list(request):
    """定时巡检配置页 (B1)。"""
    _require_schedule_admin(request)
    from .services.scheduler import describe_schedule

    instances = visible_instances(request.user)
    schedules = InspectSchedule.objects.prefetch_related("instances").order_by("-id")
    rows = []
    for schedule in schedules:
        rows.append({
            "obj": schedule,
            "info": describe_schedule(schedule),
            "instance_names": [i.instance_name for i in schedule.instances.all()],
        })
    return render(request, "sql_inspect/schedule_list.html", {
        "rows": rows,
        "instances": instances,
        "instance_choices": instances,
        "status_filters": STATUS_FILTERS,
    })


@permission_required("sql_inspect.add_inspecttask", raise_exception=True)
@require_http_methods(["POST"])
def api_schedule_save(request):
    """新增 / 修改定时巡检配置 (B1)。"""
    _require_schedule_admin(request)
    from .services.scheduler import sync_schedule

    schedule_id = request.POST.get("schedule_id") or ""
    name = (request.POST.get("name") or "").strip()[:128]
    cron = (request.POST.get("cron") or "").strip()[:64]
    raw_ids = request.POST.get("instance_ids") or ""
    notify_high_risk = request.POST.get("notify_high_risk") in ("1", "true", "on")
    notify_daily_report = request.POST.get("notify_daily_report") in ("1", "true", "on")
    enabled = request.POST.get("enabled") in ("1", "true", "on")

    if not name:
        return _err("请填写名称")
    ok, err = _valid_cron(cron)
    if not ok:
        return _err(err)

    instance_ids = [x.strip() for x in raw_ids.split(",") if x.strip()]
    # 只允许选自己看得见的实例
    instances = visible_instances(request.user).filter(id__in=instance_ids)
    if not instances.exists():
        return _err("请至少选择一个可见的实例")

    schedule = None
    if schedule_id:
        schedule = InspectSchedule.objects.filter(pk=schedule_id).first()
        if schedule is None:
            return _err("定时配置不存在", code=404)

    if schedule is None:
        schedule = InspectSchedule(created_by=request.user)
    schedule.name = name
    schedule.cron_expression = cron
    schedule.notify_high_risk = notify_high_risk
    schedule.notify_daily_report = notify_daily_report
    schedule.enabled = enabled
    schedule.save()

    schedule.instances.set(list(instances))

    if not sync_schedule(schedule):
        return _err("定时配置已保存, 但同步到调度器失败, 请检查 qcluster 是否在跑")

    return _ok({"schedule_id": schedule.id}, "定时配置已保存")


@permission_required("sql_inspect.add_inspecttask", raise_exception=True)
@require_http_methods(["POST"])
def api_schedule_delete(request):
    """删除定时巡检配置 (B1)。"""
    _require_schedule_admin(request)
    from .services.scheduler import unsync_schedule

    schedule_id = request.POST.get("schedule_id") or ""
    schedule = InspectSchedule.objects.filter(pk=schedule_id).first()
    if schedule is None:
        return _err("定时配置不存在", code=404)
    unsync_schedule(schedule.id)
    schedule.delete()
    return _ok({}, "定时配置已删除")


@permission_required("sql_inspect.add_inspecttask", raise_exception=True)
@require_http_methods(["POST"])
def api_schedule_toggle(request):
    """启用 / 停用定时巡检配置 (B1)。"""
    _require_schedule_admin(request)
    from .services.scheduler import sync_schedule

    schedule_id = request.POST.get("schedule_id") or ""
    schedule = InspectSchedule.objects.filter(pk=schedule_id).first()
    if schedule is None:
        return _err("定时配置不存在", code=404)
    schedule.enabled = not schedule.enabled
    InspectSchedule.objects.filter(pk=schedule.pk).update(enabled=schedule.enabled)
    if not sync_schedule(schedule):
        return _err("状态已改, 但同步到调度器失败")
    return _ok({"enabled": schedule.enabled},
                "已启用" if schedule.enabled else "已停用")


@permission_required("sql_inspect.add_inspecttask", raise_exception=True)
@require_http_methods(["POST"])
def api_batch_start(request):
    """按资源组 / 指定实例批量体检 (B2)。"""
    from .tasks import create_batch_tasks

    group_id = (request.POST.get("group_id") or "").strip()
    raw_ids = (request.POST.get("instance_ids") or "").strip()

    instances = visible_instances(request.user)
    if group_id:
        from sql.models import ResourceGroup

        group = ResourceGroup.objects.filter(group_id=group_id).first()
        if group is None:
            return _err("资源组不存在")
        ids = list(group.instance_set.values_list("id", flat=True))
        instances = instances.filter(id__in=ids)
    elif raw_ids:
        ids = [x.strip() for x in raw_ids.split(",") if x.strip()]
        instances = instances.filter(id__in=ids)
    else:
        return _err("请选择资源组或实例")

    instances = list(instances)
    if not instances:
        return _err("没有可巡检的实例")

    created, skipped = create_batch_tasks(instances, request.user)
    msg = "已提交 %s 个巡检任务" % len(created)
    if skipped:
        msg += " (%s 个实例已有任务在跑, 已跳过)" % len(skipped)
    return _ok({
        "created": created,
        "skipped": skipped,
        "count": len(created),
    }, msg)


@permission_required("sql_inspect.view_inspecttask", raise_exception=True)
def api_download_report(request, task_id):
    """下载 Word 巡检报告 (B3)。

    ⚠️ 报告文件在 RaccoonX 那边, 这里转发一份给浏览器。
    文件名先过白名单 (services/raccoonx_client.py::sanitize_report_name),
    防路径穿越。
    """
    from .services.raccoonx_client import RaccoonXClient, RaccoonXError

    task = _get_visible_task(request, task_id)
    if task is None:
        raise PermissionDenied("无权访问该实例的巡检任务")
    if not task.report_url:
        return _err("该任务没有生成报告文件")

    try:
        content, filename = RaccoonXClient().download_report_file(task.report_url)
    except RaccoonXError as exc:
        return _err("下载报告失败: %s" % exc)
    except Exception as exc:  # noqa: BLE001
        logger.exception("下载报告失败 task=%s", task_id)
        return _err("下载报告失败: %s" % exc)

    response = HttpResponse(
        content,
        content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )
    # 中文文件名必须用 RFC 5987 编码, 否则浏览器拿到乱码
    response["Content-Disposition"] = "attachment; filename*=UTF-8''%s" % quote(filename)
    response["Content-Length"] = str(len(content))
    return response


# ===========================================================================
# Phase 2: 趋势分析 / 指标采集 / 基线配置 / 巡检项配置
# ===========================================================================
#
# CUSTOM-MODIFIED: RaccoonX 接入 Archery Phase 2 @ 2026-10-29 @ mavis
# 关联 changelog: docs/changelogs/2026-10-29_sql-inspect-phase2-metric-trend-baseline.md

## 可选的天数
TREND_DAY_CHOICES = (1, 7, 30, 90, 180, 365)
## 默认天数
TREND_DEFAULT_DAYS = 30
## 趋势页的两种看法 (Phase 3)
#   cumulative —— 累计水位 (Phase 2 原有)
#   delta     —— 增量/峰值/增长 (Phase 3 新增)
TREND_MODES = ("cumulative", "delta")


def _parse_days(raw):
    try:
        days = int(raw)
    except (TypeError, ValueError):
        return TREND_DEFAULT_DAYS
    return days if days in TREND_DAY_CHOICES else TREND_DEFAULT_DAYS


def _bucket_label(minutes):
    """桶大小(分钟) → 可读标签。"""
    minutes = int(minutes or 0)
    if not minutes:
        return "-"
    if minutes % 1440 == 0:
        return "%d 天" % (minutes // 1440)
    if minutes % 60 == 0:
        return "%d 小时" % (minutes // 60)
    return "%d 分钟" % minutes


def _require_config_admin(request):
    """基线 / 巡检项是 RaccoonX 的全局配置, 只给运维视角的人改。

    没配 RaccoonX 管理员凭据时, 由调用方降级成只读 (不崩页)。
    """
    if is_inspect_admin(request.user):
        return True
    raise PermissionDenied("仅 DBA 可修改巡检配置")


@permission_required("sql_inspect.view_inspecttask", raise_exception=True)
def trend(request):
    """趋势分析页。

    三块内容:
      1. 健康分 / 风险数趋势 —— 来自 ext_inspect_task (巡检时已落库)
      2. MySQL 资源水位趋势 —— 来自 ext_inspect_metric (Phase 2 新采)
      3. **增量视图** (mode=delta, Phase 3) —— 把累计快照还原成
         "这段时间新增/峰值/增长", 让定时巡检漏掉的负载尖峰能被看见

    ## CUSTOM-MODIFIED: RaccoonX 接入 Archery Phase 3 @ 2026-10-30 @ mavis
    ## 关联 changelog: docs/changelogs/2026-10-30_sql-inspect-highfreq-delta-view.md
    """
    from .services.charts import build_delta_charts, build_overview_charts
    from .services.trend import METRIC_FIELDS, get_delta_trend, get_instance_overview

    instances = visible_instances(request.user)
    instance_id = (request.GET.get("instance") or "").strip()
    days = _parse_days(request.GET.get("days"))
    mode = (request.GET.get("mode") or "cumulative").strip()
    if mode not in TREND_MODES:
        mode = "cumulative"

    instance = None
    if instance_id:
        instance = instances.filter(pk=instance_id).first()
        if instance is None:
            instance_id = ""

    overview = {}
    charts = {"score": "", "risk": "", "groups": {}}
    metric_groups = []
    delta = {}
    delta_charts = []
    delta_summary = {}

    if instance is not None:
        if mode == "delta":
            delta = get_delta_trend(instance, days)
            delta_charts = build_delta_charts(delta)
            delta_summary = delta.get("summary") or {}
        else:
            overview = get_instance_overview(instance, days)
            charts = build_overview_charts(overview)

    if mode == "cumulative":
        # 按分组整理指标定义, 并把对应的图表 HTML 合并进去。
        # ⚠️ 必须在 view 里合并 —— Django 的 {% if %} 标签**不支持带参数的过滤器**
        #    (写成 {% if charts.groups|get_item:group %} 会直接 KeyError → 500)。
        groups = {}
        for item in METRIC_FIELDS:
            groups.setdefault(item["group"], []).append(item)

        for group_name, items in groups.items():
            html = (charts.get("groups") or {}).get(group_name, "")
            if not html:
                continue
            metric_groups.append({"name": group_name, "items": items, "html": html})

    context = {
        "instances": instances,
        "instance": instance,
        "selected_instance": instance_id,
        "days": days,
        "day_choices": TREND_DAY_CHOICES,
        "mode": mode,
        "modes": TREND_MODES,
        "overview": overview,
        "charts": charts,
        "metric_groups": metric_groups,
        "score_count": overview.get("score_count", 0),
        "metric_count": overview.get("metric_count", 0),
        # ---- 增量视图 ----
        "delta": delta,
        "delta_charts": delta_charts,
        "delta_summary": delta_summary,
        "delta_bucket_minutes": delta.get("bucket_minutes", 0),
        "delta_bucket_label": _bucket_label(delta.get("bucket_minutes", 0)),
        "delta_samples": delta.get("samples", 0),
        "delta_count": delta.get("count", 0),
    }
    return render(request, "sql_inspect/trend.html", context)


@permission_required("sql_inspect.add_inspecttask", raise_exception=True)
@require_http_methods(["POST"])
def api_collect_metrics(request):
    """手动采集一次资源水位 (给"还没跑过巡检就想看水位"的场景用)。"""
    from .services.metrics_collector import save_metrics

    instance_id = (request.POST.get("instance_id") or "").strip()
    instance = visible_instances(request.user).filter(pk=instance_id).first()
    if instance is None:
        return _err("实例不存在或无权限")

    try:
        metric = save_metrics(instance)
    except Exception as exc:  # noqa: BLE001
        logger.exception("采集指标失败 instance=%s", instance_id)
        return _err("采集失败: %s" % exc)

    if metric is None:
        return _err("采集失败: 目标实例连不上或没有可读指标")

    return _ok({
        "metric_id": metric.id,
        "collected_at": metric.collected_at.strftime("%Y-%m-%d %H:%M:%S"),
        "errors": metric.errors or [],
    }, "采集完成")


@permission_required("sql_inspect.view_inspecttask", raise_exception=True)
def baseline_list(request):
    """巡检基线配置页 (代理 RaccoonX 的 /api/inspection/baselines)。

    ## CUSTOM-MODIFIED: 放开运算符 + 引擎内置基线纳管 @ 2026-11-02 @ mavis
    ## 关联 changelog: docs/changelogs/2026-11-02_sql-inspect-baseline-operator-and-engine-import.md
    """
    from .services.baseline_client import OPERATORS, list_baselines
    from .services.baseline_seed import ENGINE_BASELINE_SEEDS, EXCLUDED_PARAMS

    db_type = (request.GET.get("db_type") or "mysql").strip() or "mysql"
    keyword = (request.GET.get("q") or "").strip()
    risk_level = (request.GET.get("risk_level") or "").strip()

    error = ""
    items = []
    try:
        items = list_baselines(db_type)
    except Exception as exc:  # noqa: BLE001
        logger.warning("取基线清单失败: %s", exc)
        error = "读取基线清单失败: %s" % exc

    # 引擎内置基线纳管进度 (必须在过滤前算, 否则筛选会让计数乱跳)
    seeds = ENGINE_BASELINE_SEEDS.get(db_type) or []
    excluded = EXCLUDED_PARAMS.get(db_type) or {}
    existing_names = {str(it.get("param_name") or "") for it in items}
    pending_names = [
        s["param_name"] for s in seeds
        if s["param_name"] not in existing_names
        and s["param_name"] not in excluded
    ]

    if keyword:
        low = keyword.lower()
        items = [
            it for it in items
            if low in str(it.get("param_name") or "").lower()
            or low in str(it.get("description_zh") or "").lower()
        ]
    if risk_level:
        items = [
            it for it in items
            if str(it.get("risk_level") or "").upper() == risk_level.upper()
        ]

    context = {
        "items": items,
        "db_type": db_type,
        "keyword": keyword,
        "risk_level": risk_level,
        "risk_levels": ("HIGH", "MEDIUM", "LOW", "INFO"),
        "operators": OPERATORS,
        "total": len(items),
        "error": error,
        "can_edit": is_inspect_admin(request.user),
        # 引擎内置基线纳管
        "engine_seed_total": len(seeds),
        "engine_seed_pending": pending_names,
        "engine_seed_pending_count": len(pending_names),
        "engine_seed_excluded_count": len(excluded),
    }
    return render(request, "sql_inspect/baseline_list.html", context)


@permission_required("sql_inspect.add_inspecttask", raise_exception=True)
@require_http_methods(["POST"])
def api_baseline_update(request):
    """改一条基线的期望值 (代理 RaccoonX 的 PUT /api/inspection/baselines/<id>)。

    ## CUSTOM-MODIFIED: 支持改运算符 @ 2026-11-02 @ mavis
    ## 关联 changelog: docs/changelogs/2026-11-02_sql-inspect-baseline-operator-and-engine-import.md §4.1
    """
    from .services.baseline_client import MUTABLE_FIELDS, update_baseline

    _require_config_admin(request)

    baseline_id = (request.POST.get("baseline_id") or "").strip()
    if not baseline_id.isdigit():
        return _err("基线 ID 不合法")

    changes = {}
    for field in MUTABLE_FIELDS:
        if field in request.POST:
            value = request.POST.get(field)
            changes[field] = value if value != "" else None

    if not changes:
        return _err("没有要修改的字段")

    # BETWEEN 必须同时给上下界 —— 上游 _compare_baseline 缺任一个就直接判 ERROR
    if changes.get("operator") == "BETWEEN":
        lo = changes.get("expected_value_min")
        hi = changes.get("expected_value_max")
        if not lo or not hi:
            return _err("区间判定需要同时填写最小值和最大值")

    try:
        result = update_baseline(int(baseline_id), changes)
    except Exception as exc:  # noqa: BLE001
        logger.warning("改基线失败 id=%s: %s", baseline_id, exc)
        return _err("修改失败: %s" % exc)

    if not result.get("success"):
        return _err(result.get("message") or "修改失败")

    return _ok({"baseline_id": int(baseline_id)}, "基线已更新")


@permission_required("sql_inspect.add_inspecttask", raise_exception=True)
@require_http_methods(["POST"])
def api_baseline_import(request):
    """把「引擎内置基线」导入表基线 (幂等)。

    ## CUSTOM-MODIFIED: 引擎内置基线纳管 @ 2026-11-02 @ mavis
    ## 关联 changelog: docs/changelogs/2026-11-02_sql-inspect-baseline-operator-and-engine-import.md §4.2

    RaccoonX 内部有两套基线, 页面原本只管得着「表基线」那一套;
    引擎内置(硬编码)那一套只能出现在报告的「配置差距」章节里, DBA 碰不着。

    本端点把内置那套物化进表基线 —— 数据仍写在 RaccoonX 的 inspection.db,
    Archery 侧不建表, 也不改动 RaccoonX 上游任何文件。
    """
    from .services.baseline_seed import import_engine_baselines

    _require_config_admin(request)

    db_type = (request.POST.get("db_type") or "mysql").strip() or "mysql"

    try:
        result = import_engine_baselines(db_type)
    except Exception as exc:  # noqa: BLE001
        logger.warning("导入引擎内置基线失败 db_type=%s: %s", db_type, exc)
        return _err("导入失败: %s" % exc)

    created = result.get("created") or []
    skipped = result.get("skipped") or []
    normalized = result.get("normalized") or []
    failed = result.get("failed") or []

    if failed:
        msg = "导入完成: 新增 %d 条, 跳过 %d 条, 运算符归一 %d 条, 失败 %d 条" % (
            len(created), len(skipped), len(normalized), len(failed),
        )
        return _err(msg, code=1)

    msg = "导入完成: 新增 %d 条, 跳过 %d 条 (已存在), 运算符归一 %d 条" % (
        len(created), len(skipped), len(normalized),
    )
    return _ok({
        "created": created,
        "skipped": skipped,
        "normalized": normalized,
        "failed": failed,
    }, msg)


@permission_required("sql_inspect.view_inspecttask", raise_exception=True)
def query_config(request):
    """巡检项配置页 (代理 RaccoonX 的模板/章节/巡检项)。"""
    from .services.query_config_client import list_templates
    from .services.rx_admin import has_admin_creds

    db_type = (request.GET.get("db_type") or "mysql").strip() or "mysql"

    error = ""
    templates = []
    try:
        templates = list_templates(db_type)
    except Exception as exc:  # noqa: BLE001
        logger.warning("取巡检模板失败: %s", exc)
        error = "读取巡检模板失败: %s" % exc

    context = {
        "templates": templates,
        "db_type": db_type,
        "error": error,
        "can_edit": is_inspect_admin(request.user),
        # 没配 RaccoonX 管理员凭据 → 只能看不能改 (页面给出提示, 不崩)
        "has_admin_creds": has_admin_creds(),
    }
    return render(request, "sql_inspect/query_config.html", context)


@permission_required("sql_inspect.view_inspecttask", raise_exception=True)
@require_http_methods(["GET"])
def api_query_chapters(request):
    """某个模板下的章节列表 (懒加载)。"""
    from .services.query_config_client import list_chapters

    template_id = (request.GET.get("template_id") or "").strip()
    if not template_id.isdigit():
        return _err("模板 ID 不合法")
    try:
        chapters = list_chapters(int(template_id))
    except Exception as exc:  # noqa: BLE001
        logger.warning("取章节失败: %s", exc)
        return _err("读取章节失败: %s" % exc)
    return _ok({"chapters": chapters, "template_id": int(template_id)})


@permission_required("sql_inspect.view_inspecttask", raise_exception=True)
@require_http_methods(["GET"])
def api_query_items(request):
    """某个章节下的巡检项列表 (懒加载)。"""
    from .services.query_config_client import list_queries

    chapter_id = (request.GET.get("chapter_id") or "").strip()
    if not chapter_id.isdigit():
        return _err("章节 ID 不合法")
    try:
        queries = list_queries(int(chapter_id))
    except Exception as exc:  # noqa: BLE001
        logger.warning("取巡检项失败: %s", exc)
        return _err("读取巡检项失败: %s" % exc)
    return _ok({"queries": queries, "chapter_id": int(chapter_id)})


@permission_required("sql_inspect.add_inspecttask", raise_exception=True)
@require_http_methods(["POST"])
def api_query_toggle(request):
    """启用 / 停用一个巡检项。

    ⚠️ RaccoonX 侧这个写操作**需要管理员会话** (实测: 无 session → 403)。
    没配凭据时降级成明确报错, 不静默失败。
    """
    from .services.query_config_client import set_query_enabled
    from .services.rx_admin import RaccoonXAdminError

    _require_config_admin(request)

    query_id = (request.POST.get("query_id") or "").strip()
    if not query_id.isdigit():
        return _err("巡检项 ID 不合法")
    enabled = (request.POST.get("enabled") or "").strip().lower() in ("1", "true", "on", "yes")

    try:
        result = set_query_enabled(int(query_id), enabled)
    except RaccoonXAdminError as exc:
        return _err("操作失败: %s" % exc)
    except Exception as exc:  # noqa: BLE001
        logger.warning("启停巡检项失败 id=%s: %s", query_id, exc)
        return _err("操作失败: %s" % exc)

    if not result.get("success"):
        return _err(result.get("message") or "操作失败")

    return _ok({"query_id": int(query_id), "enabled": enabled},
                "已启用" if enabled else "已停用")
