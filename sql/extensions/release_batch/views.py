# -*- coding: utf-8 -*-
"""上线批次 —— 只读看板 + 新建批次（Phase 1）。

## CUSTOM-MODIFIED: 2026-12-25 新增 @ mavis
## 关联设计: docs/designs/2026-12-18_workflow-exec-order-design.md §6（页面设计）/ §7（权限）
## 关联规划: docs/designs/2026-12-18_workflow-exec-order-dev-plan.md §3（Phase 1 交付物 1.6 / 1.9）
## 关联变更: docs/changelogs/2026-12-25_workflow-exec-order-phase1.md

## 本阶段的页面只有三个

    GET  /release_batch/list/                批次列表（只读）
    GET  /release_batch/detail/<batch_id>/    批次看板（只读）
    POST /release_batch/create/              新建批次（Phase 1 的唯一写操作）

**看板不直接执行工单**：行内的「去执行」跳工单详情页，复用平台既有的执行入口
（详情页会显示卡点提示）。加成员 / 调序 / 插队 / 中止属写操作，落在 Phase 2。

## 权限

- 列表页 / 看板页：``sql.view_releasebatch``
- 新建批次：``sql.add_releasebatch``
- 可见范围与跨组打码：见 :mod:`sql.extensions.release_batch.services.board`
"""

from django.contrib.auth.decorators import permission_required
from django.http import HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from sql.utils.resource_group import user_groups

from .models import POLICY_CHOICES, POLICY_STRICT, ReleaseBatch, ReleaseBatchLog
from .services import board as board_service
from .services.gate import board_url

#: 批次状态筛选项（派生状态）
STATUS_FILTERS = (
    ("", "全部状态"),
    ("pending", "待执行"),
    ("executing", "进行中"),
    ("finished", "已完成"),
    ("exception", "有异常"),
    ("aborted", "已中止"),
)


def _operator_display(user):
    """操作人显示名（平台 User 模型有 display 属性，取不到就退回用户名）。"""
    return getattr(user, "display", "") or user.username


@permission_required("sql.view_releasebatch", raise_exception=True)
def list_view(request):
    """上线批次列表（只读）。

    筛选用 GET 参数：``status``（派生状态）、``keyword``（批次名关键字）。
    """
    batches = board_service.visible_batches(request.user)
    status_filter = (request.GET.get("status") or "").strip()
    keyword = (request.GET.get("keyword") or "").strip()

    rows = []
    for batch in batches:
        derived = batch.derive_status()
        counts = batch.item_status_counts()
        next_item = batch.next_item()
        rows.append(
            {
                "id": batch.id,
                "name": batch.name,
                "demand_url": batch.demand_url,
                "policy": batch.policy,
                "policy_text": batch.get_policy_display(),
                "group_id": batch.group_id,
                "created_by": batch.created_by_display or batch.created_by,
                "create_time": batch.create_time.strftime("%Y-%m-%d %H:%M"),
                "status": derived,
                "status_text": board_service.batch_status_text(derived),
                "finished": counts["finished"],
                "total": counts["total"],
                "progress": "%s/%s" % (counts["finished"], counts["total"]),
                "next_workflow_id": next_item.workflow_id if next_item else None,
                "next_seq": next_item.seq if next_item else None,
                "detail_url": board_url(batch.id),
            }
        )

    if status_filter:
        rows = [r for r in rows if r["status"] == status_filter]
    if keyword:
        kw = keyword.lower()
        rows = [r for r in rows if kw in (r["name"] or "").lower()]

    return render(
        request,
        "release_batch/list.html",
        {
            "rows": rows,
            "status_filter": status_filter,
            "keyword": keyword,
            "status_filters": STATUS_FILTERS,
            "can_create": request.user.has_perm("sql.add_releasebatch"),
            "group_choices": _group_choices(request.user),
        },
    )


@permission_required("sql.view_releasebatch", raise_exception=True)
def detail_view(request, batch_id):
    """批次看板（只读）。"""
    batch = get_object_or_404(
        board_service.visible_batches(request.user), pk=batch_id
    )
    derived = batch.derive_status()
    counts = batch.item_status_counts()
    next_item = batch.next_item()
    rows = board_service.batch_rows(batch, request.user)
    logs = batch.logs.all()[:50]
    return render(
        request,
        "release_batch/detail.html",
        {
            "batch": batch,
            "rows": rows,
            "logs": logs,
            "status": derived,
            "status_text": board_service.batch_status_text(derived),
            "policy_text": batch.get_policy_display(),
            "finished": counts["finished"],
            "total": counts["total"],
            "progress": "%s/%s" % (counts["finished"], counts["total"]),
            "next_workflow_id": next_item.workflow_id if next_item else None,
            "next_seq": next_item.seq if next_item else None,
            "can_change": request.user.has_perm("sql.change_releasebatch"),
        },
    )


@permission_required("sql.add_releasebatch", raise_exception=True)
@require_POST
def create_batch(request):
    """新建上线批次（Phase 1 的唯一写操作）。

    字段：名称 / 需求链接 / 主组 / 卡点强度 / 备注。
    """
    name = (request.POST.get("name") or "").strip()
    if not name:
        return render(request, "error.html", {"errMsg": "批次名不能为空。"})
    demand_url = (request.POST.get("demand_url") or "").strip()[:500]
    remark = (request.POST.get("remark") or "").strip()
    policy = (request.POST.get("policy") or POLICY_STRICT).strip()
    if policy not in dict(POLICY_CHOICES):
        policy = POLICY_STRICT
    try:
        group_id = int(request.POST.get("group_id") or 0)
    except (TypeError, ValueError):
        group_id = 0

    batch = ReleaseBatch.objects.create(
        name=name[:100],
        demand_url=demand_url,
        group_id=group_id,
        policy=policy,
        remark=remark,
        created_by=request.user.username,
        created_by_display=_operator_display(request.user),
    )
    ReleaseBatchLog.objects.create(
        batch=batch,
        operation_type="create",
        operation_info="新建上线批次「%s」（卡点强度：%s）" % (batch.name, policy),
        operator=request.user.username,
        operator_display=_operator_display(request.user),
    )
    return HttpResponseRedirect(reverse("release_batch:detail", args=(batch.id,)))


def _group_choices(user):
    """新建批次时的资源组下拉（该用户所在的组）。"""
    try:
        return [
            {"group_id": g.group_id, "group_name": g.group_name}
            for g in user_groups(user)
        ]
    except Exception:  # pragma: no cover —— 资源组读失败不该让页面 500
        return []
