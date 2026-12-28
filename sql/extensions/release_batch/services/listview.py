# -*- coding: utf-8 -*-
"""上线批次 —— 工单列表页的两列与批次筛选（Phase 3）。

## CUSTOM-MODIFIED: 2026-12-28 新增 @ mavis
## 关联设计: docs/designs/2026-12-18_workflow-exec-order-design.md §6.4 / §7
## 关联规划: docs/designs/2026-12-18_workflow-exec-order-dev-plan.md §5
## 关联变更: docs/changelogs/2026-12-28_workflow-exec-order-phase3.md

## 两列的口径（设计稿 §6.4 + §7）

- **上线批次列**：显示该工单所属批次的名字。**能看这个工单，就能看到它的批次上下文**
  —— 与 Phase 1 的工单详情页「上线批次」区块同一口径（那边也不额外按批次可见范围打码）。
- **顺序列**：``3/8``（我在第几位 / 批次共几个成员）；不在批次 ⇒ 空。
- **跳看板链接**：只有该用户**有权查看该批次**时才给（批次按主组判可见范围），
  无权查看时给纯文本 —— 既避免点进去 404，也不把批次内部结构暴露出去。
- **批次筛选**：下拉只列该用户可见的批次；传了看不见的批次 id ⇒ 返回**空结果集**
  （而不是忽略该参数 —— 忽略等于"批次不存在"，空集等于"这个批次里没有你能看的工单"，两者都不泄露）。

## 为什么取数逻辑不写在上游文件里

工单列表页与列表接口都是上游文件（``sql/sql_workflow.py`` / ``sql/templates/sqlworkflow.html``），
但"批次列怎么算"是本功能的业务规则 ⇒ 全部放 app 里，
上游文件只做一次 try/except 调用，**功能未启用 / 判定出错时行为与改动前完全一致**
（与 Phase 1 详情页区块同一套路）。
"""

from django.conf import settings
from django.db.models import Count

from ..models import ReleaseBatchItem
from .board import visible_batches
from .gate import board_url


def feature_enabled():
    """功能总开关（``CUSTOM_RELEASE_BATCH_ENABLED``，默认 off）。

    off ⇒ 列表页不出现这两列、不出现筛选下拉，行为与改动前完全一致。
    """
    return bool(getattr(settings, "CUSTOM_RELEASE_BATCH_ENABLED", False))


def visible_batch_ids(user):
    """该用户可见的批次 id 集合（按批次主组判可见范围，设计稿 §7）。"""
    try:
        return set(visible_batches(user).values_list("id", flat=True))
    except Exception:  # pragma: no cover —— 读失败按"什么都看不见"处理
        return set()


def visible_batch_choices(user, limit=200):
    """筛选下拉用的批次列表（可见范围 + 最近创建优先）。"""
    try:
        return list(visible_batches(user)[:limit])
    except Exception:  # pragma: no cover
        return []


def filter_queryset_by_batch(queryset, user, batch_id):
    """按批次过滤工单。

    - 批次不在该用户的可见范围 ⇒ **空结果集**（不泄露该批次是否存在）；
    - ``batch_id`` 非法 ⇒ 原样返回（由调用方决定是否忽略）。
    """
    try:
        batch_id = int(batch_id)
    except (TypeError, ValueError):
        return queryset
    if batch_id not in visible_batch_ids(user):
        return queryset.none()
    member_workflow_ids = ReleaseBatchItem.objects.filter(
        batch_id=batch_id
    ).values("workflow_id")
    return queryset.filter(id__in=member_workflow_ids)


def workflow_batch_map(workflow_ids, user):
    """一批工单的上线批次上下文。

    :param workflow_ids: 工单 id 列表
    :return: ``{workflow_id: {"batch_id", "batch_name", "seq", "total", "url"}}``
    """
    workflow_ids = [w for w in (workflow_ids or []) if w]
    if not workflow_ids:
        return {}
    items = list(
        ReleaseBatchItem.objects.filter(workflow_id__in=workflow_ids).select_related(
            "batch"
        )
    )
    if not items:
        return {}

    batch_ids = set(i.batch_id for i in items)
    # 批次总成员数（不是"当前页有几个"）
    totals = dict(
        ReleaseBatchItem.objects.filter(batch_id__in=batch_ids)
        .values_list("batch_id")
        .annotate(c=Count("id"))
    )
    visible_ids = visible_batch_ids(user)

    result = {}
    for item in items:
        result[item.workflow_id] = {
            "batch_id": item.batch_id,
            "batch_name": item.batch.name,
            "seq": item.seq,
            "total": totals.get(item.batch_id, 0),
            # 只有看得见的批次才给看板链接
            "url": board_url(item.batch_id) if item.batch_id in visible_ids else "",
        }
    return result


def decorate_rows(rows, user):
    """给工单列表页的行补上「上线批次 / 顺序」两列的数据。

    :param rows: ``_sql_workflow_list`` 组装好的行（dict 列表）
    :return: 同一个列表（原地补字段）
    """
    ids = [row.get("id") for row in rows if row.get("id")]
    mapping = workflow_batch_map(ids, user)
    for row in rows:
        info = mapping.get(row.get("id"))
        if not info:
            row["release_batch_id"] = 0
            row["release_batch_name"] = ""
            row["release_batch_seq"] = 0
            row["release_batch_total"] = 0
            row["release_batch_url"] = ""
        else:
            row["release_batch_id"] = info["batch_id"]
            row["release_batch_name"] = info["batch_name"]
            row["release_batch_seq"] = info["seq"]
            row["release_batch_total"] = info["total"]
            row["release_batch_url"] = info["url"]
    return rows
