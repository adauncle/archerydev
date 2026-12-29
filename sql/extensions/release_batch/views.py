# -*- coding: utf-8 -*-
"""上线批次 —— 只读看板 + 写操作（Phase 1 只读 / Phase 2 写操作）。

## CUSTOM-MODIFIED: 2026-12-25 新增 @ mavis
## CUSTOM-MODIFIED: 2026-12-28 补 Phase 2 写端点 @ mavis
## 关联设计: docs/designs/2026-12-18_workflow-exec-order-design.md §6（页面设计）/ §7（权限）
## 关联规划: docs/designs/2026-12-18_workflow-exec-order-dev-plan.md §3（Phase 1）/ §4（Phase 2）
## 关联变更: docs/changelogs/2026-12-25_workflow-exec-order-phase1.md
## 关联变更: docs/changelogs/2026-12-28_workflow-exec-order-phase2.md

## 页面

    GET  /release_batch/list/                  批次列表（只读）
    GET  /release_batch/detail/<batch_id>/      批次看板
    POST /release_batch/create/                新建批次
    POST /release_batch/create_with_items/     新建批次并加入工单（Phase 5）
    POST /release_batch/<batch_id>/member/add/     加入工单
    POST /release_batch/<batch_id>/member/add_batch/  批量加入工单（Phase 5）
    POST /release_batch/<batch_id>/member/remove/  移除工单
    POST /release_batch/<batch_id>/reorder/        调整顺序
    POST /release_batch/<batch_id>/bypass/         插队豁免 / 撤销插队
    POST /release_batch/<batch_id>/abort/          中止批次
    POST /release_batch/<batch_id>/policy/         变更卡点强度

**看板不直接执行工单**：行内的「去执行」跳工单详情页，复用平台既有的执行入口
（详情页会显示卡点提示）。

## 权限

- 列表页 / 看板页：``sql.view_releasebatch``
- 新建批次：``sql.add_releasebatch``
- 其余写操作：``sql.change_releasebatch``
- 可见范围与跨组打码：见 :mod:`sql.extensions.release_batch.services.board`
"""

from urllib.parse import quote

from django.contrib.auth.decorators import permission_required
from django.db import transaction
from django.http import HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from .models import (
    POLICY_CHOICES,
    POLICY_STRICT,
    WORKFLOW_STATUS_MANREVIEWING,
    ReleaseBatch,
    ReleaseBatchLog,
)
from .services import board as board_service
from .services import notify as notify_service
from .services import reorder as reorder_service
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


def _operator_fields(user):
    """(username, display) 二元组。"""
    return (
        getattr(user, "username", "") or "",
        _operator_display(user) if user else "",
    )


def _label_of(request, workflow_id, name=""):
    """工单在界面上的标识：**名称（wf#编号）**。

    ## CUSTOM-MODIFIED: 2026-12-29 工单标识改用工单名称 @ mavis
    ## 关联: docs/changelogs/2026-12-29_release-batch-workflow-label.md §2 / §3.5
    无权查看这个工单 ⇒ 只给 ``wf#编号``（名称不能露 —— 批次允许跨组收工单）。
    """
    masked = not board_service.can_view_workflow(request.user, workflow_id)
    return board_service.workflow_label(workflow_id, name, masked=masked)


def _get_batch(request, batch_id):
    """按可见范围取批次（看不见就是 404，不泄露"存在但无权"）。"""
    return get_object_or_404(
        board_service.visible_batches(request.user), pk=batch_id
    )


def _redirect_msg(batch_id, message):
    """回看板并带一条成功提示。"""
    url = board_url(batch_id)
    if message:
        url = "%s?msg=%s" % (url, quote(message))
    return HttpResponseRedirect(url)


def _redirect_err(batch_id, message):
    """回看板并带一条错误提示（业务错误不跳 error.html —— 留在看板上下文里更好用）。"""
    url = board_url(batch_id)
    if message:
        url = "%s?err=%s" % (url, quote(message))
    return HttpResponseRedirect(url)


def _redirect_list_msg(message):
    """回批次列表页并带一条提示（批次被删后看板已经不存在了）。"""
    url = reverse("release_batch:list")
    if message:
        url = "%s?msg=%s" % (url, quote(message))
    return HttpResponseRedirect(url)


# ==============================================================================
# 只读页面
# ==============================================================================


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
        next_workflow = next_item.workflow if next_item else None
        rows.append(
            {
                "id": batch.id,
                "name": batch.name,
                "demand_url": batch.demand_url,
                # 只有 http/https 才当链接渲染（changelog: 2026-12-28_workflow-exec-order-link-404.md）
                "demand_is_link": board_service.is_http_url(batch.demand_url),
                "policy": batch.policy,
                "policy_text": batch.get_policy_display(),
                "group_id": batch.group_id,
                "created_by": batch.created_by_display or batch.created_by,
                "create_time": batch.create_time.strftime("%Y-%m-%d %H:%M"),
                "status": derived,
                "status_text": board_service.batch_status_text(derived),
                "finished": counts["finished"],
                "total": counts["total"],
                # CUSTOM-MODIFIED: 2026-12-29 进度分母不含作废成员 @ mavis
                # 关联: docs/changelogs/2026-12-29_release-batch-void-member.md §3.3
                "progress": "%s/%s" % (counts["finished"], counts["effective"]),
                "void_count": counts["void"],
                "next_workflow_id": next_item.workflow_id if next_item else None,
                "next_seq": next_item.seq if next_item else None,
                # CUSTOM-MODIFIED: 2026-12-29 下一个成员的标识带工单名称 @ mavis
                # 关联: docs/changelogs/2026-12-29_release-batch-workflow-label.md §3.5
                "next_label": _label_of(
                    request,
                    next_item.workflow_id,
                    next_workflow.workflow_name if next_workflow else "",
                )
                if next_item
                else "",
                # CUSTOM-MODIFIED: 2026-12-29 下一个成员的审批状态 @ mavis
                # 关联: docs/changelogs/2026-12-29_workflow-exec-order-phase6.md §3.3
                "next_status_text": board_service.status_text(next_item.workflow.status)
                if next_item
                else "",
                "next_waiting_review": bool(
                    next_item
                    and next_item.workflow.status == WORKFLOW_STATUS_MANREVIEWING
                ),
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
            # CUSTOM-MODIFIED: 2026-12-29 删除批次的权限位 @ mavis
            # 关联: docs/changelogs/2026-12-29_release-batch-delete.md §2.4
            "can_delete": request.user.has_perm("sql.delete_releasebatch"),
            "group_choices": board_service.user_group_choices(request.user),
            # CUSTOM-MODIFIED: 2026-12-29 列表页也显示提示条 @ mavis
            # 关联: docs/changelogs/2026-12-29_release-batch-delete.md §2.6
            # 删除批次成功后要跳回列表页 ⇒ 提示得在列表页看得见
            "flash_msg": (request.GET.get("msg") or "").strip(),
            "flash_err": (request.GET.get("err") or "").strip(),
        },
    )


@permission_required("sql.view_releasebatch", raise_exception=True)
def detail_view(request, batch_id):
    """批次看板。"""
    batch = _get_batch(request, batch_id)
    derived = batch.derive_status()
    counts = batch.item_status_counts()
    next_item = batch.next_item()
    rows = board_service.batch_rows(batch, request.user)
    logs = batch.logs.all()[:50]
    members = list(
        batch.items.select_related("workflow").order_by("seq", "id")
    )
    cycle = board_service.detect_cycle(members)
    bypass_count = len([r for r in rows if r["bypass"]])
    can_change = request.user.has_perm("sql.change_releasebatch")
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
            "policy_choices": POLICY_CHOICES,
            "finished": counts["finished"],
            "total": counts["total"],
            # CUSTOM-MODIFIED: 2026-12-29 进度分母不含作废成员 @ mavis
            # 关联: docs/changelogs/2026-12-29_release-batch-void-member.md §3.3
            "progress": "%s/%s" % (counts["finished"], counts["effective"]),
            "void_count": counts["void"],
            "next_workflow_id": next_item.workflow_id if next_item else None,
            "next_seq": next_item.seq if next_item else None,
            # CUSTOM-MODIFIED: 2026-12-29 下一个成员的标识带工单名称 @ mavis
            # 关联: docs/changelogs/2026-12-29_release-batch-workflow-label.md §3.5
            "next_label": _label_of(
                request,
                next_item.workflow_id,
                next_item.workflow.workflow_name if next_item and next_item.workflow else "",
            )
            if next_item
            else "",
            # CUSTOM-MODIFIED: 2026-12-29 下一个成员的审批状态 @ mavis
            # 关联: docs/changelogs/2026-12-29_workflow-exec-order-phase6.md §3.3
            "next_status_text": board_service.status_text(next_item.workflow.status)
            if next_item
            else "",
            "next_waiting_review": bool(
                next_item and next_item.workflow.status == WORKFLOW_STATUS_MANREVIEWING
            ),
            "can_change": can_change,
            # CUSTOM-MODIFIED: 2026-12-29 删除批次的权限位 @ mavis
            # 关联: docs/changelogs/2026-12-29_release-batch-delete.md §2.4
            "can_delete": request.user.has_perm("sql.delete_releasebatch"),
            "bypass_count": bypass_count,
            "has_cycle": bool(cycle),
            # 只有 http/https 才当链接渲染（changelog: 2026-12-28_workflow-exec-order-link-404.md）
            "demand_is_link": board_service.is_http_url(batch.demand_url),
            "flash_msg": (request.GET.get("msg") or "").strip(),
            "flash_err": (request.GET.get("err") or "").strip(),
        },
    )


@permission_required("sql.add_releasebatch", raise_exception=True)
@require_POST
def create_batch(request):
    """新建上线批次。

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


# ==============================================================================
# Phase 2 写操作
# ==============================================================================


@permission_required("sql.change_releasebatch", raise_exception=True)
@require_POST
def add_member(request, batch_id):
    """把工单加入批次（追加到队尾）。

    设计稿 §5.5：**候选范围 = 自己有权限查看的工单** —— 加成员不能成为跨组偷看的旁路。
    """
    _get_batch(request, batch_id)
    raw_workflow_id = (request.POST.get("workflow_id") or "").strip()
    note = (request.POST.get("note") or "").strip()
    if not raw_workflow_id.isdigit() or int(raw_workflow_id) <= 0:
        return _redirect_err(batch_id, "工单号必须是正整数。")
    workflow_id = int(raw_workflow_id)

    if not board_service.can_view_workflow(request.user, workflow_id):
        return _redirect_err(
            batch_id, "无权查看 wf#%s，不能把它加入批次。" % workflow_id
        )

    operator, display = _operator_fields(request.user)
    try:
        result = reorder_service.add_member(
            batch_id, workflow_id, operator, display, note
        )
    except reorder_service.BatchOperationError as exc:
        return _redirect_err(batch_id, str(exc))
    ## CUSTOM-MODIFIED: 2026-12-29 提示里用工单名称 @ mavis
    ## 关联: docs/changelogs/2026-12-29_release-batch-workflow-label.md §3.5
    return _redirect_msg(
        batch_id,
        "已把 %s 加入批次（顺序 %s）。"
        % (_label_of(request, workflow_id, result.get("name") or ""), result["seq"]),
    )


@permission_required("sql.change_releasebatch", raise_exception=True)
@require_POST
def remove_member(request, batch_id):
    """把工单移出批次（不删工单本身），并整段重排。"""
    _get_batch(request, batch_id)
    raw_item_id = (request.POST.get("item_id") or "").strip()
    reason = (request.POST.get("reason") or "").strip()
    if not raw_item_id.isdigit() or int(raw_item_id) <= 0:
        return _redirect_err(batch_id, "成员记录 ID 必须是正整数。")

    operator, display = _operator_fields(request.user)
    try:
        result = reorder_service.remove_member(
            batch_id, int(raw_item_id), operator, display, reason
        )
    except reorder_service.BatchOperationError as exc:
        return _redirect_err(batch_id, str(exc))
    ## CUSTOM-MODIFIED: 2026-12-29 提示里用工单名称 @ mavis
    ## 关联: docs/changelogs/2026-12-29_release-batch-workflow-label.md §3.5
    return _redirect_msg(
        batch_id,
        "已把 %s 移出批次，剩余成员顺序已重排。"
        % _label_of(request, result["workflow_id"], result.get("name") or ""),
    )


@permission_required("sql.change_releasebatch", raise_exception=True)
@require_POST
def reorder(request, batch_id):
    """调整顺序 —— 统一走 ``reorder(batch, item, target_seq)``。"""
    batch = _get_batch(request, batch_id)
    raw_item_id = (request.POST.get("item_id") or "").strip()
    reason = (request.POST.get("reason") or "").strip()
    # 目标顺序号有两个来源：调序按钮自带 value（target_seq），
    # 或行内输入框（target_seq_input）。按钮优先，没有按钮才用输入框。
    raw_target = (request.POST.get("target_seq") or "").strip()
    if not raw_target:
        raw_target = (request.POST.get("target_seq_input") or "").strip()
    if not raw_item_id.isdigit() or int(raw_item_id) <= 0:
        return _redirect_err(batch_id, "成员记录 ID 必须是正整数。")
    if not raw_target.isdigit() or int(raw_target) <= 0:
        return _redirect_err(batch_id, "目标顺序号必须是正整数。")

    operator, display = _operator_fields(request.user)
    try:
        result = reorder_service.reorder(
            batch_id, int(raw_item_id), int(raw_target), operator, display, reason
        )
    except reorder_service.BatchOperationError as exc:
        return _redirect_err(batch_id, str(exc))

    if not result.get("changed"):
        return _redirect_msg(batch_id, "顺序未发生变化。")
    item = result["item"]
    # 通知：顺序被调整（设计稿 §5.4）
    notify_service.notify_reordered(
        batch,
        item,
        result["before_seq"],
        result["after_seq"],
        reason,
        operator,
        display,
    )
    return _redirect_msg(
        batch_id,
        "已把 %s 从第 %s 位移到第 %s 位。"
        % (
            _label_of(
                request,
                item.workflow_id,
                item.workflow.workflow_name if item.workflow else "",
            ),
            result["before_seq"],
            result["after_seq"],
        ),
    )


@permission_required("sql.change_releasebatch", raise_exception=True)
@require_POST
def bypass(request, batch_id):
    """插队豁免 / 撤销插队（``action=bypass`` / ``action=unbypass``）。"""
    _get_batch(request, batch_id)
    raw_item_id = (request.POST.get("item_id") or "").strip()
    reason = (request.POST.get("reason") or "").strip()
    action = (request.POST.get("action") or "bypass").strip()
    if not raw_item_id.isdigit() or int(raw_item_id) <= 0:
        return _redirect_err(batch_id, "成员记录 ID 必须是正整数。")

    operator, display = _operator_fields(request.user)
    enabled = action != "unbypass"
    try:
        result = reorder_service.set_bypass(
            batch_id, int(raw_item_id), enabled, reason, operator, display
        )
    except reorder_service.BatchOperationError as exc:
        return _redirect_err(batch_id, str(exc))
    item = result["item"]
    ## CUSTOM-MODIFIED: 2026-12-29 提示里用工单名称 @ mavis
    ## 关联: docs/changelogs/2026-12-29_release-batch-workflow-label.md §3.5
    label = _label_of(
        request,
        item.workflow_id,
        item.workflow.workflow_name if item.workflow else "",
    )
    if enabled:
        return _redirect_msg(
            batch_id, "已给 %s 开插队豁免（原因：%s）。" % (label, reason)
        )
    return _redirect_msg(batch_id, "已撤销 %s 的插队豁免。" % label)


@permission_required("sql.change_releasebatch", raise_exception=True)
@require_POST
def abort(request, batch_id):
    """中止批次 —— 顺序约束立即解除（否则该批次会永久卡死）。"""
    _get_batch(request, batch_id)
    reason = (request.POST.get("reason") or "").strip()
    operator, display = _operator_fields(request.user)
    try:
        reorder_service.abort_batch(batch_id, reason, operator, display)
    except reorder_service.BatchOperationError as exc:
        return _redirect_err(batch_id, str(exc))
    return _redirect_msg(batch_id, "批次已中止，顺序约束已解除。")


@permission_required("sql.change_releasebatch", raise_exception=True)
@require_POST
def policy(request, batch_id):
    """变更批次卡点强度（strict / permissive / warn）。"""
    _get_batch(request, batch_id)
    new_policy = (request.POST.get("policy") or "").strip()
    operator, display = _operator_fields(request.user)
    try:
        result = reorder_service.change_policy(
            batch_id, new_policy, operator, display
        )
    except reorder_service.BatchOperationError as exc:
        return _redirect_err(batch_id, str(exc))
    if not result.get("changed"):
        return _redirect_msg(batch_id, "卡点强度未发生变化。")
    return _redirect_msg(
        batch_id,
        "卡点强度已从 %s 改为 %s。"
        % (result["before"], result["after"]),
    )


# ==============================================================================
# Phase 7 删除批次
# ==============================================================================


@permission_required("sql.delete_releasebatch", raise_exception=True)
@require_POST
def delete(request, batch_id):
    """删除上线批次（**工单本身不删**）。

    ## CUSTOM-MODIFIED: 2026-12-29 新增 @ mavis
    ## 关联: docs/changelogs/2026-12-29_release-batch-delete.md §2

    - 权限：``sql.delete_releasebatch``（独立于 ``change_releasebatch``）；
    - 原因必填；
    - 批次删掉后看板不存在了 ⇒ 成功跳**列表页**，失败跳回看板（批次还在）。
    """
    batch = _get_batch(request, batch_id)
    reason = (request.POST.get("reason") or "").strip()
    operator, display = _operator_fields(request.user)

    # ★ 收件人必须在**删之前**取 —— 批次删了就拿不到成员提交人了
    recipients, cc = notify_service.member_recipients(batch)

    try:
        result = reorder_service.delete_batch(batch_id, reason, operator, display)
    except reorder_service.BatchOperationError as exc:
        return _redirect_err(batch_id, str(exc))

    notify_service.notify_deleted(
        result["batch_name"],
        result["workflow_ids"],
        reason,
        recipients,
        cc,
        operator,
        display,
    )
    # 删除提示写明「不可撤销」：docs/changelogs/2026-12-29_release-batch-delete-hardening.md §2.2
    return _redirect_list_msg(
        "已删除批次「%s」（%s 个工单）。删除不可撤销；批次内的工单不再受上线顺序约束。"
        % (result["batch_name"], result["member_count"])
    )


# ==============================================================================
# Phase 5 批量加入
# ==============================================================================


def _parse_ids(raw):
    """解析工单 id 列表（逗号 / 空格 / 换行分隔，也接受重复参数）。"""
    if not raw:
        return []
    if isinstance(raw, (list, tuple)):
        out = []
        for item in raw:
            out.extend(_parse_ids(item))
        return out
    out = []
    for chunk in str(raw).replace("\n", ",").replace(" ", ",").split(","):
        chunk = chunk.strip()
        if chunk.isdigit():
            out.append(int(chunk))
    return out


def _split_by_permission(user, workflow_ids):
    """按「能不能查看这个工单」拆成 (可加入, 无权查看的工单列表)。"""
    allowed = []
    denied = []
    for workflow_id in workflow_ids:
        if board_service.can_view_workflow(user, workflow_id):
            allowed.append(workflow_id)
        else:
            denied.append(
                {"workflow_id": workflow_id, "reason": "无权查看 wf#%s。" % workflow_id}
            )
    return allowed, denied


@permission_required("sql.change_releasebatch", raise_exception=True)
@require_POST
def add_members(request, batch_id):
    """批量加入工单（工单列表页勾选后一次提交）。"""
    _get_batch(request, batch_id)
    workflow_ids = _parse_ids(request.POST.get("workflow_ids"))
    if not workflow_ids:
        return JsonResponse({"ok": False, "error": "没有选中任何工单。"}, status=400)

    operator, display = _operator_fields(request.user)
    allowed, denied = _split_by_permission(request.user, workflow_ids)
    try:
        result = reorder_service.add_members_batch(
            batch_id, allowed, operator, display, request.POST.get("note") or ""
        )
    except reorder_service.BatchOperationError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)

    return JsonResponse(
        {
            "ok": True,
            "added": result["added"],
            "skipped": denied + result["skipped"],
            "batch_url": board_url(batch_id),
        }
    )


@permission_required("sql.add_releasebatch", raise_exception=True)
@permission_required("sql.change_releasebatch", raise_exception=True)
@require_POST
def create_with_items(request):
    """新建批次并加入工单（一个事务：失败则批次也不留下）。"""
    name = (request.POST.get("name") or "").strip()
    if not name:
        return JsonResponse({"ok": False, "error": "批次名不能为空。"}, status=400)

    demand_url = (request.POST.get("demand_url") or "").strip()[:500]
    remark = (request.POST.get("remark") or "").strip()
    policy = (request.POST.get("policy") or POLICY_STRICT).strip()
    if policy not in dict(POLICY_CHOICES):
        policy = POLICY_STRICT
    try:
        group_id = int(request.POST.get("group_id") or 0)
    except (TypeError, ValueError):
        group_id = 0

    workflow_ids = _parse_ids(request.POST.get("workflow_ids"))
    operator, display = _operator_fields(request.user)
    allowed, denied = _split_by_permission(request.user, workflow_ids)

    try:
        with transaction.atomic():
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
            result = reorder_service.add_members_batch(
                batch.id, allowed, operator, display
            )
    except reorder_service.BatchOperationError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)

    return JsonResponse(
        {
            "ok": True,
            "batch_id": batch.id,
            "batch_url": board_url(batch.id),
            "added": result["added"],
            "skipped": denied + result["skipped"],
        }
    )


def _group_choices(user):
    """新建批次时的资源组下拉（该用户所在的组）。"""
    return board_service.user_group_choices(user)
