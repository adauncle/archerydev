# -*- coding: utf-8 -*-
"""上线批次看板 / 工单详情页区块的取数。

## CUSTOM-MODIFIED: 2026-12-25 新增 @ mavis
## 关联设计: docs/designs/2026-12-18_workflow-exec-order-design.md §6 / §7
## 关联变更: docs/changelogs/2026-12-25_workflow-exec-order-phase1.md

## 可见范围（设计稿 §7）

批次**允许跨组**收工单，但批次本身的可见范围按**主组**判定：

- 超管 / 审计员（``sql.audit_user``）：全量；
- 有 ``sql.sql_review`` 或 ``sql.sql_execute_for_resource_group``：看**本组**；
- 其他人：只看**自己创建**的批次。

跨组收进来的成员工单，仍按**该工单自己的权限**判定：无权查看的成员在看板上
只显示工单号与状态，名称 / 实例 / 库名打码。

## 工单标识（2026-12-29）

成员在界面上的标识是 **「名称（wf#编号）」**（编号必须保留 —— 同名工单存在）。
无权查看的成员只给 ``wf#编号``，名称不露。规则见 :mod:`.labels`。
"""

from ..models import WORKFLOW_STATUS_MANREVIEWING, ReleaseBatch, ReleaseBatchItem
from .gate import board_url, check_gate, detect_cycle
from .labels import (
    NAME_MAX_LEN,
    can_view_workflow,
    truncate_name,
    workflow_label,
)
from .reorder import is_movable, movable_bounds

__all__ = [
    "STATUS_TEXT",
    "BATCH_STATUS_TEXT",
    "status_text",
    "batch_status_text",
    "visible_batches",
    "can_view_workflow",
    "workflow_label",
    "truncate_name",
    "NAME_MAX_LEN",
    "user_group_choices",
    "workflow_detail_url",
    "is_http_url",
    "member_view",
    "batch_rows",
    "build_workflow_context",
    "detect_cycle",
]

#: 工单状态的中文说法
STATUS_TEXT = {
    "workflow_review_pass": "审批通过，待执行",
    "workflow_timingtask": "定时执行中",
    "workflow_queuing": "排队中",
    "workflow_executing": "执行中",
    "workflow_finish": "已完成",
    "workflow_exception": "已异常终止",
    "workflow_abort": "已终止",
    "workflow_manreviewing": "审批中",
}

#: 批次派生状态的中文说法
BATCH_STATUS_TEXT = {
    "pending": "待执行",
    "executing": "进行中",
    "finished": "已完成",
    "exception": "有异常",
    "aborted": "已中止",
}


def status_text(status):
    """工单状态 → 中文。"""
    return STATUS_TEXT.get(status, status or "未知")


def batch_status_text(status):
    """批次派生状态 → 中文。"""
    return BATCH_STATUS_TEXT.get(status, status or "未知")


def visible_batches(user):
    """按批次主组判定该用户可见的批次（设计稿 §7）。

    :return: ``ReleaseBatch`` QuerySet
    """
    if user.is_superuser or user.has_perm("sql.audit_user"):
        return ReleaseBatch.objects.all()
    if user.has_perm("sql.sql_review") or user.has_perm(
        "sql.sql_execute_for_resource_group"
    ):
        from sql.utils.resource_group import user_groups

        group_ids = [g.group_id for g in user_groups(user)]
        return ReleaseBatch.objects.filter(group_id__in=group_ids)
    return ReleaseBatch.objects.filter(created_by=user.username)


def workflow_detail_url(workflow_id):
    """工单详情页 URL（看板「去执行」按钮用）。

    用 reverse 取真值 —— 平台把 sql app 的路由挂在根路径，写死 "/sql/detail/" 会 404
    （changelog: 2026-12-28_workflow-exec-order-link-404.md）
    """
    try:
        from django.urls import reverse

        return reverse("sql:detail", args=(workflow_id,))
    except Exception:  # pragma: no cover —— 路由未就位时的兜底
        return "/detail/%s/" % workflow_id


def is_http_url(value):
    """这个值该不该按「链接」渲染？

    只有 http/https 开头才算链接，其余按纯文本显示
    （changelog: 2026-12-28_workflow-exec-order-link-404.md）
    """
    v = (value or "").strip().lower()
    return v.startswith("http://") or v.startswith("https://")


def user_group_choices(user):
    """用户所在资源组（新建批次时的「主组」下拉）。

    批次主组决定这个批次谁可见（设计稿 §7），所以只能给用户自己执行权限所在的组。
    """
    try:
        from sql.utils.resource_group import user_groups

        return [
            {"group_id": g.group_id, "group_name": g.group_name}
            for g in user_groups(user)
        ]
    except Exception:  # pragma: no cover —— 资源组读失败不该让页面 500
        return []


def member_view(item, user):
    """把一个批次成员整理成看板可用的行数据（跨组打码在这里做）。

    无权查看的成员：只给工单号与状态，名称 / 实例 / 库名一律打码。
    """
    workflow = item.workflow
    row = {
        "item_id": item.id,
        "workflow_id": item.workflow_id,
        "seq": item.seq,
        "bypass": item.bypass,
        "bypass_reason": item.bypass_reason,
        "note": item.note,
        "status": workflow.status if workflow else "",
        "status_text": status_text(workflow.status if workflow else ""),
        "masked": False,
        "name": "",
        "instance": "",
        "db_name": "",
        "engineer": "",
        "locked": item.is_locked(),
        "finished": item.is_finished(),
        ## CUSTOM-MODIFIED: 2026-12-29 带出「作废」标记 @ mavis
        ## 关联: docs/changelogs/2026-12-29_release-batch-void-member.md §3
        ## 作废（人工终止）的成员：执行列显示「已终止」、不给插队控件。
        "void": item.is_void(),
        ## CUSTOM-MODIFIED: 2026-12-29 补「审批中」标记 @ mavis
        ## 关联: docs/changelogs/2026-12-29_workflow-exec-order-phase6.md §3.3
        ## 审批中的工单现在也能进批次了 —— 它还没到能执行的时候，
        ## 所以看板不给它「去执行」按钮，改为显示「审批中」。
        "waiting_review": bool(workflow)
        and workflow.status == WORKFLOW_STATUS_MANREVIEWING,
    }
    if can_view_workflow(user, item.workflow_id):
        row["name"] = workflow.workflow_name if workflow else ""
        row["instance"] = (
            "%s/%s" % (workflow.instance.instance_name, workflow.db_name)
            if workflow and workflow.instance_id
            else ""
        )
        row["db_name"] = workflow.db_name if workflow else ""
        row["engineer"] = workflow.engineer_display or workflow.engineer if workflow else ""
        row["detail_url"] = workflow_detail_url(item.workflow_id)
    else:
        row["masked"] = True
        row["detail_url"] = ""
    ## CUSTOM-MODIFIED: 2026-12-29 工单标识改用工单名称 @ mavis
    ## 关联: docs/changelogs/2026-12-29_release-batch-workflow-label.md §2 / §3.2
    ## 「名称（wf#编号）」；无权查看的成员只给编号（名称不能露）。
    row["label"] = workflow_label(
        item.workflow_id, row["name"], masked=row["masked"]
    )
    return row


def batch_rows(batch, user):
    """批次看板的成员行（按 seq 排序）。

    ## CUSTOM-MODIFIED: 2026-12-28 标注可重排区间 @ mavis
    ## 关联: docs/changelogs/2026-12-28_workflow-exec-order-phase2.md §3.3
    每行带出 ``movable``（能不能调序）、``min_seq`` / ``max_seq``（可调区间的上下界）、
    ``can_up`` / ``can_down``（上移 / 下移按钮是否可用）—— 模板据此渲染调序控件。
    """
    items = list(
        batch.items.select_related("workflow", "workflow__instance").order_by(
            "seq", "id"
        )
    )
    bounds = movable_bounds(items)
    rows = []
    for item in items:
        row = member_view(item, user)
        bound = bounds.get(item.id)
        movable = bool(bound) and is_movable(item)
        row["movable"] = movable
        row["min_seq"] = bound[0] if bound else item.seq
        row["max_seq"] = bound[1] if bound else item.seq
        row["can_up"] = bool(movable and item.seq > row["min_seq"])
        row["can_down"] = bool(movable and item.seq < row["max_seq"])
        row["seq_locked"] = not movable
        rows.append(row)
    return rows


def build_workflow_context(workflow, user=None):
    """工单详情页「上线批次」区块需要的上下文。

    :param workflow: ``SqlWorkflow`` 实例
    :param user: 当前用户（用于按权限打码；``None`` ⇒ 保守只给工单号）
    :return: dict（不在批次时 ``in_batch`` 为 False，其余字段为空）

    ## CUSTOM-MODIFIED: 2026-12-29 加 user 参数 + 标识改用工单名称 @ mavis
    ## 关联: docs/changelogs/2026-12-29_release-batch-workflow-label.md §3.2
    「上一个 / 下一个 / 下一个该执行」都要按**该工单自己的查看权限**决定露不露名称
    ⇒ 需要 user 上下文；``user=None`` 时一律只给 ``wf#编号``。
    """
    ctx = {
        "in_batch": False,
        "batch_id": None,
        "batch_name": "",
        "batch_url": "",
        "seq": 0,
        "total": 0,
        "prev": None,
        "next": None,
        "next_to_run": None,
        "bypass": False,
        "bypass_reason": "",
        "gate_status": "",
        "gate_reason": "",
        "gate_lines": [],
        "blocking": [],
        "policy": "",
    }
    item = (
        ReleaseBatchItem.objects.select_related("batch")
        .filter(workflow_id=getattr(workflow, "id", None))
        .first()
    )
    if item is None:
        return ctx

    batch = item.batch
    members = list(
        batch.items.select_related("workflow").order_by("seq", "id")
    )
    total = len(members)

    def _brief(m):
        if m is None:
            return None
        name = m.workflow.workflow_name if m.workflow else ""
        masked = True if user is None else not can_view_workflow(user, m.workflow_id)
        return {
            "workflow_id": m.workflow_id,
            "seq": m.seq,
            "name": "" if masked else name,
            ## CUSTOM-MODIFIED: 2026-12-29 标识改用工单名称 @ mavis
            ## 关联: docs/changelogs/2026-12-29_release-batch-workflow-label.md §2
            "label": workflow_label(m.workflow_id, name, masked=masked),
            "status": m.workflow.status if m.workflow else "",
            "status_text": status_text(m.workflow.status if m.workflow else ""),
        }

    prev_member = None
    next_member = None
    for m in members:
        if m.seq < item.seq:
            prev_member = m
        elif m.seq > item.seq and next_member is None:
            next_member = m

    result = check_gate(workflow, user)

    ctx.update(
        {
            "in_batch": True,
            "batch_id": batch.id,
            "batch_name": batch.name,
            "batch_url": board_url(batch.id),
            "seq": item.seq,
            "total": total,
            "prev": _brief(prev_member),
            "next": _brief(next_member),
            "next_to_run": _brief(batch.next_item()),
            "bypass": item.bypass,
            "bypass_reason": item.bypass_reason,
            "gate_status": result.status,
            "gate_reason": result.reason,
            "gate_lines": result.lines,
            "blocking": [
                {
                    "workflow_id": m.workflow_id,
                    "seq": m.seq,
                    "status": m.workflow.status if m.workflow else "",
                    "status_text": status_text(
                        m.workflow.status if m.workflow else ""
                    ),
                }
                for m in result.blocking
            ],
            "policy": batch.policy,
        }
    )
    return ctx
