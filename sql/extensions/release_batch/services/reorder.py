# -*- coding: utf-8 -*-
"""上线批次的写操作：加成员 / 移除成员 / 整段重排 / 插队豁免 / 中止批次 / 变更策略。

## CUSTOM-MODIFIED: 2026-12-28 新增 @ mavis
## 关联设计: docs/designs/2026-12-18_workflow-exec-order-design.md §5.1 / §5.2 / §5.3 / §5.5
## 关联规划: docs/designs/2026-12-18_workflow-exec-order-dev-plan.md §4
## 关联变更: docs/changelogs/2026-12-28_workflow-exec-order-phase2.md

## 为什么每个写操作都是「一个事务 + 先锁批次行」（设计稿 §5.2）

整段重排是"读全部 → 改全部 → 写全部"，两个事务并发时后写的会覆盖先写的，
可能写乱顺序甚至产生重复 ``seq``。
⇒ 事务内先 ``select_for_update()`` 锁住**批次行**（本批次所有写操作的唯一入口，天然串行化），
再读成员、整段重写、最后写留痕 —— 全程一个事务。

锁顺序固定为「批次行 → 成员行」，两个写操作不会交叉持锁 ⇒ 不会死锁。

## 顺序不变式（设计稿 §3.5 不变式 #2）

``seq`` 在批次内恒为 **1..N 连续**，且**已开始的成员其 ``seq`` 永远不变**。
后者不是靠"记住旧值"实现的，而是靠"目标位置只能落在目标成员自己所在的连续可重排段内"
—— 挤不动别的段的成员 ⇒ 不变式自动成立。
"""

from django.db import transaction
from django.utils import timezone

from sql.models import SqlWorkflow

from ..models import (
    POLICY_CHOICES,
    WORKFLOW_STATUS_ABORT,
    WORKFLOW_STATUS_EXCEPTION,
    WORKFLOW_STATUS_EXECUTING,
    WORKFLOW_STATUS_FINISH,
    WORKFLOW_STATUS_MANREVIEWING,
    WORKFLOW_STATUS_QUEUING,
    WORKFLOW_STATUS_REVIEW_PASS,
    WORKFLOW_STATUS_TIMINGTASK,
    ReleaseBatch,
    ReleaseBatchItem,
    ReleaseBatchLog,
)

#: **尚未开始**的工单状态 —— 这些成员的顺序可以调整
NOT_STARTED_STATUSES = (
    WORKFLOW_STATUS_REVIEW_PASS,
    WORKFLOW_STATUS_MANREVIEWING,
)

#: **可以移出批次**的工单状态 —— 尚未开始的，加上「已人工终止」的。
#:
#: ## CUSTOM-MODIFIED: 2026-12-29 加人工终止 @ mavis
#: ## 关联: docs/changelogs/2026-12-29_release-batch-void-member.md §3
#: 作废（人工终止）的工单仍占着顺序位，必须能把它移走 ——
#: 否则它会永远卡在批次里，并把后面的工单挡在卡点外面。
REMOVABLE_STATUSES = NOT_STARTED_STATUSES + (WORKFLOW_STATUS_ABORT,)

#: **已经开始**的工单状态 —— 这些成员的顺序锁定，只读
STARTED_STATUSES = (
    WORKFLOW_STATUS_QUEUING,
    WORKFLOW_STATUS_TIMINGTASK,
    WORKFLOW_STATUS_EXECUTING,
    WORKFLOW_STATUS_FINISH,
    WORKFLOW_STATUS_EXCEPTION,
    WORKFLOW_STATUS_ABORT,
)

#: **正在跑**的工单状态（已开始，但还没结束）
#:
#: ## CUSTOM-MODIFIED: 2026-12-29 新增，删除批次的护栏用 @ mavis
#: ## 关联: docs/changelogs/2026-12-29_release-batch-delete.md §2.2
#: 批次里有这些状态的成员时**不许删批次** —— 它们正在执行，删掉批次会让它们
#: 失去上线顺序的依据。已结束（完成 / 异常 / 终止）的成员不挡删除。
RUNNING_STATUSES = (
    WORKFLOW_STATUS_QUEUING,
    WORKFLOW_STATUS_TIMINGTASK,
    WORKFLOW_STATUS_EXECUTING,
)

#: 可以加入批次的工单状态（设计稿 §5.5）
#:
#: - ``workflow_review_pass``  ：已审批通过、尚未执行
#: - ``workflow_manreviewing`` ：审批中 —— 2026-12-29 放宽：先把上线顺序排好，
#:   等它审批通过再执行（批次语义是「这一批变更一起上线」，审批往往晚于建批次）
#:
#: 仍然拒绝的：排队中 / 定时执行中 / 执行中 / 已完成 / 已异常 / 已终止
#: —— 这些工单的顺序已经定死，加进批次没有意义。
## CUSTOM-MODIFIED: 2026-12-29 放宽成员资格（加审核中） @ mavis
## 关联: docs/changelogs/2026-12-29_workflow-exec-order-phase6.md §3.1
ADDABLE_STATUSES = (WORKFLOW_STATUS_REVIEW_PASS, WORKFLOW_STATUS_MANREVIEWING)


class BatchOperationError(Exception):
    """批次写操作的业务错误 —— 消息直接给用户看。"""


# ==============================================================================
# 判定助手
# ==============================================================================


def is_movable(item):
    """该成员的顺序是否**可以调整**（尚未开始）。

    与 :meth:`ReleaseBatchItem.is_locked` 的区别：
    ``is_locked`` 判的是"执行锁定"（决定是否隐藏「去执行」按钮）；
    本函数判的是"顺序锁定"（决定是否显示调序按钮）。
    """
    if not item.workflow_id:
        return False
    return item.workflow.status in NOT_STARTED_STATUSES


def is_removable(item):
    """该成员能否**移出批次**。

    ## CUSTOM-MODIFIED: 2026-12-29 新增 @ mavis
    ## 关联: docs/changelogs/2026-12-29_release-batch-void-member.md §3
    与 :func:`is_movable`（能否调序）**故意分开**：

    * 作废（人工终止）的工单不需要位置 —— 不可调序；
    * 但它占着顺序位 —— **必须能移走**，否则永远卡在批次里。
    """
    if not item.workflow_id:
        return False
    return item.workflow.status in REMOVABLE_STATUSES


def locked_refuse_message(item, action="移出批次"):
    """成员被锁定、不能做这个动作的原因 —— **按状态说准**。

    ## CUSTOM-MODIFIED: 2026-12-29 新增 @ mavis
    ## 关联: docs/changelogs/2026-12-29_release-batch-void-member.md §3.2
    原来只有一句"wf#x 已经开始执行，顺序已锁定，不能移出批次。"——
    对一张**从未执行**、只是被人工终止的工单，这句话是错的。
    """
    status = item.workflow.status if item.workflow_id else ""
    wid = item.workflow_id
    if status in (
        WORKFLOW_STATUS_QUEUING,
        WORKFLOW_STATUS_TIMINGTASK,
        WORKFLOW_STATUS_EXECUTING,
    ):
        return "wf#%s 正在执行中，顺序已锁定，不能%s。" % (wid, action)
    if status == WORKFLOW_STATUS_FINISH:
        return "wf#%s 已执行完成，顺序已锁定，不能%s。" % (wid, action)
    if status == WORKFLOW_STATUS_EXCEPTION:
        return (
            "wf#%s 执行异常，顺序已锁定，不能%s；请先处理异常，或中止整个批次。"
            % (wid, action)
        )
    return "wf#%s 当前状态不允许%s（顺序已锁定）。" % (wid, action)


def remove_refuse_message(item):
    """移除被拒的原因（:func:`locked_refuse_message` 的「移出批次」说法）。"""
    return locked_refuse_message(item, "移出批次")


def movable_bounds(members):
    """每个可重排成员所在「连续可重排段」的边界。

    :param members: 按 ``(seq, id)`` 排好序的成员列表
    :return: ``{item_id: (起始 seq, 结束 seq)}``；不可重排的成员不在字典里
    """
    bounds = {}

    def _flush(run):
        if not run:
            return
        start, end = run[0].seq, run[-1].seq
        for member in run:
            bounds[member.id] = (start, end)

    run = []
    for member in members:
        if is_movable(member):
            run.append(member)
        else:
            _flush(run)
            run = []
    _flush(run)
    return bounds


def movable_segment(members, item):
    """目标成员所在的连续可重排段。

    :return: ``(段内成员列表, 起始 seq, 结束 seq)``；目标不可重排时返回 ``(None, None, None)``
    """
    if not is_movable(item):
        return None, None, None
    bounds = movable_bounds(members)
    bound = bounds.get(item.id)
    if not bound:
        return None, None, None
    start, end = bound
    segment = [m for m in members if start <= m.seq <= end and is_movable(m)]
    return segment, start, end


# ==============================================================================
# 内部工具
# ==============================================================================


def _lock_batch(batch_id):
    """锁住批次行（并发控制的第一步）。"""
    return ReleaseBatch.objects.select_for_update().get(pk=batch_id)


def _lock_members(batch_id):
    """锁住批次的全部成员（按 seq 排序）。"""
    return list(
        ReleaseBatchItem.objects.select_for_update()
        .filter(batch_id=batch_id)
        .select_related("workflow")
        .order_by("seq", "id")
    )


def _resequence(members):
    """整段重写 ``seq`` = 1..N，返回 ``[(成员, 新 seq), ...]``（只含 seq 变化的）。"""
    changed = []
    for index, member in enumerate(members, start=1):
        if member.seq != index:
            member.seq = index
            member.save(update_fields=["seq", "update_time"])
            changed.append((member, index))
    return changed


def _write_log(batch, operation_type, operation_info, operator, operator_display,
               before_seq=None, after_seq=None):
    """写一条操作留痕。

    ## CUSTOM-MODIFIED: 2026-12-29 留痕带批次名快照 @ mavis
    ## 关联: docs/changelogs/2026-12-29_release-batch-delete.md §2.3
    批次被删后留痕要活下来 ⇒ 批次名不能只存在 FK 里，得单独存一份快照。
    """
    return ReleaseBatchLog.objects.create(
        batch=batch,
        batch_name=(batch.name if batch else "")[:100],
        operation_type=operation_type,
        operation_info=operation_info[:500],
        before_seq=before_seq,
        after_seq=after_seq,
        operator=operator or "",
        operator_display=operator_display or "",
    )


def _operator_fields(user):
    """从 request.user 抽出 (operator, operator_display)。"""
    if user is None:
        return "", ""
    return getattr(user, "username", "") or "", getattr(user, "display", "") or (
        getattr(user, "username", "") or ""
    )


# ==============================================================================
# 加成员
# ==============================================================================


def add_members_batch(batch_id, workflow_ids, operator, operator_display="", note=""):
    """批量把工单加入批次（追加到队尾）。

    与 :func:`add_member` 的差别：

    1. **一个事务**：整个批次在一个事务里，中途出现真正的异常 ⇒ 整体回滚，不留半截；
    2. **部分成功**：单个工单不合格 ⇒ **跳过并记原因**，其余照常加入
       （一次加八个，若因一个状态不对就全回滚，用户得反复试）；
    3. **顺序 = 工单号升序**（= 提交先后）：列表是服务端分页，"用户勾选的先后"
       跨页无法可靠还原，而 id 升序稳定可预期；
    4. **不锁工单行**：执行中的工单状态已是 queuing/executing，本就不满足加入条件；
       批量锁二十个工单行会与执行链抢锁（DBA 点一次"批量加入"可能卡在某个正在执行的工单上）。

    :param batch_id: 批次 id
    :param workflow_ids: 工单 id 列表
    :param operator: 操作人 username
    :param operator_display: 操作人显示名
    :param note: 批次内说明
    :return: ``{"batch", "added": [{"workflow_id", "seq", "name"}],
              "skipped": [{"workflow_id", "reason"}]}``
    """
    ids = []
    for raw in workflow_ids or []:
        try:
            wid = int(raw)
        except (TypeError, ValueError):
            continue
        if wid > 0 and wid not in ids:
            ids.append(wid)
    ids.sort()

    with transaction.atomic():
        batch = _lock_batch(batch_id)
        if batch.is_aborted:
            raise BatchOperationError("批次「%s」已中止，不能再加入工单。" % batch.name)

        members = _lock_members(batch_id)
        next_seq = max([m.seq for m in members], default=0) + 1

        added = []
        skipped = []
        for workflow_id in ids:
            existing = (
                ReleaseBatchItem.objects.select_for_update()
                .filter(workflow_id=workflow_id)
                .select_related("batch")
                .first()
            )
            if existing:
                skipped.append(
                    {
                        "workflow_id": workflow_id,
                        "reason": "已属于上线批次「%s」（一个工单最多属于一个批次）。"
                        % existing.batch.name,
                    }
                )
                continue

            workflow = SqlWorkflow.objects.filter(pk=workflow_id).first()
            if workflow is None:
                skipped.append(
                    {"workflow_id": workflow_id, "reason": "工单 wf#%s 不存在。" % workflow_id}
                )
                continue

            if workflow.status not in ADDABLE_STATUSES:
                skipped.append(
                    {
                        "workflow_id": workflow_id,
                        "reason": "状态是「%s」，只能加入「审批中」或「已审批通过、尚未执行」的工单。"
                        % workflow.get_status_display(),
                    }
                )
                continue

            item = ReleaseBatchItem.objects.create(
                batch=batch,
                workflow=workflow,
                seq=next_seq,
                note=(note or "")[:255],
            )
            _write_log(
                batch,
                "add_item",
                "把 wf#%s 加入批次（顺序 %s）" % (workflow_id, next_seq),
                operator,
                operator_display,
                after_seq=next_seq,
            )
            added.append(
                {
                    "workflow_id": workflow_id,
                    "seq": next_seq,
                    "name": workflow.workflow_name,
                }
            )
            next_seq += 1

        return {"batch": batch, "added": added, "skipped": skipped}


def add_member(batch_id, workflow_id, operator, operator_display="", note=""):
    """把工单加入批次（追加到队尾）。

    规则（设计稿 §5.5，2026-12-29 放宽成员资格）：

    1. 一个工单最多属于一个批次 → 已在别处则拒绝并说明所在批次；
    2. 只加「审批中」或「已审批通过、尚未执行」的工单；
    3. 批次已中止则拒绝。
    """
    with transaction.atomic():
        batch = _lock_batch(batch_id)
        if batch.is_aborted:
            raise BatchOperationError("批次「%s」已中止，不能再加入工单。" % batch.name)

        existing = (
            ReleaseBatchItem.objects.select_for_update()
            .filter(workflow_id=workflow_id)
            .select_related("batch")
            .first()
        )
        if existing:
            raise BatchOperationError(
                "该工单已属于上线批次「%s」，一个工单最多属于一个批次。"
                % existing.batch.name
            )

        try:
            workflow = SqlWorkflow.objects.select_for_update().get(pk=workflow_id)
        except SqlWorkflow.DoesNotExist:
            raise BatchOperationError("工单 wf#%s 不存在。" % workflow_id)

        if workflow.status not in ADDABLE_STATUSES:
            raise BatchOperationError(
                "只能加入「审批中」或「已审批通过、尚未执行」的工单；"
                "当前 wf#%s 的状态是 %s。"
                % (workflow_id, workflow.get_status_display())
            )

        members = _lock_members(batch_id)
        next_seq = max([m.seq for m in members], default=0) + 1
        item = ReleaseBatchItem.objects.create(
            batch=batch,
            workflow=workflow,
            seq=next_seq,
            note=(note or "")[:255],
        )
        _write_log(
            batch,
            "add_item",
            "把 wf#%s 加入批次（顺序 %s）" % (workflow_id, next_seq),
            operator,
            operator_display,
            after_seq=next_seq,
        )
        return {
            "batch": batch,
            "item": item,
            "workflow": workflow,
            "seq": next_seq,
            ## CUSTOM-MODIFIED: 2026-12-29 带上工单名称 @ mavis
            ## 关联: docs/changelogs/2026-12-29_release-batch-workflow-label.md §3.4
            "name": workflow.workflow_name,
        }


# ==============================================================================
# 移除成员
# ==============================================================================


def remove_member(batch_id, item_id, operator, operator_display="", reason=""):
    """把工单移出批次（**不删工单本身**），并整段重排。

    ## CUSTOM-MODIFIED: 2026-12-29 放开「人工终止」的成员 @ mavis
    ## 关联: docs/changelogs/2026-12-29_release-batch-void-member.md §3
    已开始的成员不允许移除 —— 它的顺序是别人等待的依据。
    **例外**：作废（人工终止）的成员允许移除 —— 它已经被重提过，
    留着只会占着顺序位、把后面的工单挡在卡点外面。
    """
    with transaction.atomic():
        batch = _lock_batch(batch_id)
        members = _lock_members(batch_id)
        item = next((m for m in members if m.id == item_id), None)
        if item is None:
            raise BatchOperationError("该工单不在此批次中。")
        if not is_removable(item):
            raise BatchOperationError(remove_refuse_message(item))

        workflow_id = item.workflow_id
        before_seq = item.seq
        ## CUSTOM-MODIFIED: 2026-12-29 返回工单名称（视图拼提示要用）@ mavis
        ## 关联: docs/changelogs/2026-12-29_release-batch-workflow-label.md §3.4
        workflow_name = item.workflow.workflow_name if item.workflow else ""
        # ★ **先算"剩下的成员"，再删**。
        #   Django 的 Model.delete() 会把被删实例的 pk 置 None ⇒ 删完再按 id 过滤，
        #   已删成员的 id 变成 None，而 ``None != deleted_id`` 成立 ⇒ 它**不会被过滤掉**，
        #   整段重排就把它也算进去 ⇒ 删掉中间那个成员后，后面的成员序号一个都不动（静默失效）。
        deleted_id = item.id
        rest = [m for m in members if m.id != deleted_id]
        item.delete()

        _resequence(rest)
        _write_log(
            batch,
            "remove_item",
            "把 wf#%s 移出批次（原顺序 %s）%s"
            % (workflow_id, before_seq, "（原因：%s）" % reason if reason else ""),
            operator,
            operator_display,
            before_seq=before_seq,
            after_seq=None,
        )
        return {
            "batch": batch,
            "workflow_id": workflow_id,
            "name": workflow_name,
            "before_seq": before_seq,
        }


# ==============================================================================
# 调整顺序
# ==============================================================================


def reorder(batch_id, item_id, target_seq, operator, operator_display="", reason=""):
    """把成员移到第 ``target_seq`` 位。

    规则（设计稿 §5.1 / §5.2）：

    1. 目标成员必须尚未开始；
    2. 目标位置必须落在**目标成员自己所在的连续可重排段**内
       —— 否则会挤动已执行的成员；
    3. 一律整段重写 ``seq`` = 1..N，不做单点改。
    """
    with transaction.atomic():
        batch = _lock_batch(batch_id)
        if batch.is_aborted:
            raise BatchOperationError("批次「%s」已中止，顺序不可再调整。" % batch.name)

        members = _lock_members(batch_id)
        item = next((m for m in members if m.id == item_id), None)
        if item is None:
            raise BatchOperationError("该工单不在此批次中。")

        if not is_movable(item):
            raise BatchOperationError(locked_refuse_message(item, "调整"))

        segment, start_seq, end_seq = movable_segment(members, item)
        if not segment:
            raise BatchOperationError(
                "wf#%s 所在的可调整区间为空，顺序不可调整。" % item.workflow_id
            )

        try:
            target = int(target_seq)
        except (TypeError, ValueError):
            raise BatchOperationError("目标顺序号必须是整数。")

        if target < start_seq or target > end_seq:
            raise BatchOperationError(
                "目标顺序 %s 超出可调整范围（%s..%s）：已开始的成员顺序锁定，不能挤动。"
                % (target, start_seq, end_seq)
            )

        before_seq = item.seq
        if target == before_seq:
            return {
                "batch": batch,
                "item": item,
                "before_seq": before_seq,
                "after_seq": before_seq,
                "changed": False,
            }

        # 摘出 → 插入到目标位置（只在段内移动，段外成员的 seq 不受影响）
        segment.remove(item)
        segment.insert(target - start_seq, item)

        # 重建全局顺序：原段的位置换成新段，其余成员顺序不变
        run_ids = set(m.id for m in segment)
        new_order = []
        index = 0
        while index < len(members):
            current = members[index]
            if current.id in run_ids:
                new_order.extend(segment)
                index += len(segment)
            else:
                new_order.append(current)
                index += 1

        _resequence(new_order)
        _write_log(
            batch,
            "reorder",
            "把 wf#%s 从第 %s 位移到第 %s 位%s"
            % (
                item.workflow_id,
                before_seq,
                item.seq,
                "（原因：%s）" % reason if reason else "",
            ),
            operator,
            operator_display,
            before_seq=before_seq,
            after_seq=item.seq,
        )
        return {
            "batch": batch,
            "item": item,
            "before_seq": before_seq,
            "after_seq": item.seq,
            "changed": True,
        }


# ==============================================================================
# 插队豁免
# ==============================================================================


def set_bypass(batch_id, item_id, enabled, reason="", operator="", operator_display=""):
    """给单个工单开 / 撤销插队豁免。

    - 开启：**原因必填**；
    - 撤销：清空原因，回到正常顺序约束；
    - 只对该工单生效，不影响同批次其它成员。
    """
    with transaction.atomic():
        batch = _lock_batch(batch_id)
        members = _lock_members(batch_id)
        item = next((m for m in members if m.id == item_id), None)
        if item is None:
            raise BatchOperationError("该工单不在此批次中。")

        if enabled:
            reason = (reason or "").strip()
            if not reason:
                raise BatchOperationError("插队豁免必须填写原因。")
            item.bypass = True
            item.bypass_reason = reason[:255]
            _write_log(
                batch,
                "bypass",
                "给 wf#%s 开插队豁免（原因：%s）" % (item.workflow_id, reason),
                operator,
                operator_display,
                after_seq=item.seq,
            )
        else:
            item.bypass = False
            item.bypass_reason = ""
            _write_log(
                batch,
                "unbatch",
                "撤销 wf#%s 的插队豁免" % item.workflow_id,
                operator,
                operator_display,
                after_seq=item.seq,
            )
        item.save(update_fields=["bypass", "bypass_reason", "update_time"])
        return {
            "batch": batch,
            "item": item,
            "enabled": bool(enabled),
        }


# ==============================================================================
# 中止批次 / 变更卡点强度
# ==============================================================================


def abort_batch(batch_id, reason, operator, operator_display=""):
    """人工中止批次 —— 顺序约束立即解除（否则该批次会永久卡死）。"""
    with transaction.atomic():
        batch = _lock_batch(batch_id)
        if batch.is_aborted:
            raise BatchOperationError("批次「%s」已经中止过了。" % batch.name)
        reason = (reason or "").strip()
        if not reason:
            raise BatchOperationError("中止批次必须填写原因。")
        batch.is_aborted = True
        batch.abort_reason = reason[:255]
        batch.abort_time = timezone.now()
        batch.save(update_fields=["is_aborted", "abort_reason", "abort_time"])
        _write_log(
            batch,
            "abort",
            "中止批次（原因：%s）" % reason,
            operator,
            operator_display,
        )
        return {"batch": batch}


def change_policy(batch_id, policy, operator, operator_display=""):
    """变更批次卡点强度。"""
    with transaction.atomic():
        batch = _lock_batch(batch_id)
        if policy not in dict(POLICY_CHOICES):
            raise BatchOperationError("未知的卡点强度：%s。" % policy)
        before = batch.policy
        if before == policy:
            return {"batch": batch, "before": before, "after": policy, "changed": False}
        batch.policy = policy
        batch.save(update_fields=["policy"])
        _write_log(
            batch,
            "policy_change",
            "卡点强度从 %s 改为 %s" % (before, policy),
            operator,
            operator_display,
        )
        return {"batch": batch, "before": before, "after": policy, "changed": True}


# ==============================================================================
# 删除批次
# ==============================================================================


def delete_batch(batch_id, reason, operator, operator_display=""):
    """删除上线批次（**工单本身不删**）。

    ## CUSTOM-MODIFIED: 2026-12-29 新增 @ mavis
    ## 关联: docs/changelogs/2026-12-29_release-batch-delete.md §2

    规则：

    1. **原因必填** —— 删除不可逆，得说清为什么；
    2. 批次里有成员**正在跑**（排队 / 定时执行 / 执行中）⇒ **拒绝**，
       它们正在执行，删批次会让它们失去上线顺序依据；
    3. 删的是**批次 + 成员记录**（级联），``SqlWorkflow`` **不动** ——
       工单及其执行历史原样保留；
    4. **先留痕再删批次**：留痕表的 FK 是 ``SET_NULL``，批次删了留痕还在，
       批次名靠快照字段保留。

    :param batch_id: 批次 id
    :param reason: 删除原因（必填）
    :param operator: 操作人 username
    :param operator_display: 操作人显示名
    :return: ``{"batch_name", "member_count", "workflow_ids", "reason"}``
    """
    with transaction.atomic():
        batch = _lock_batch(batch_id)
        members = _lock_members(batch_id)

        reason = (reason or "").strip()
        if not reason:
            raise BatchOperationError("删除批次必须填写原因。")

        running = [
            m for m in members if m.workflow and m.workflow.status in RUNNING_STATUSES
        ]
        if running:
            detail = "、".join("wf#%s" % m.workflow_id for m in running)
            raise BatchOperationError(
                "批次里有 %s 个工单正在执行 / 排队（%s），"
                "删掉批次会让它们失去上线顺序的依据，不能删；等它们执行完再删。"
                % (len(running), detail)
            )

        workflow_ids = [m.workflow_id for m in members]
        member_desc = (
            "、".join("wf#%s" % wid for wid in workflow_ids) if workflow_ids else "（空批次）"
        )
        _write_log(
            batch,
            "delete",
            "删除批次「%s」（成员 %s 个：%s）（原因：%s）"
            % (batch.name, len(workflow_ids), member_desc, reason),
            operator,
            operator_display,
        )
        # ★ 留痕已写好，现在才删批次 —— ReleaseBatchLog.batch 是 SET_NULL，
        #   留痕行会留下来（batch_id 置空，batch_name 快照保留批次名）。
        batch_name = batch.name
        batch.delete()
        return {
            "batch_name": batch_name,
            "member_count": len(workflow_ids),
            "workflow_ids": workflow_ids,
            "reason": reason,
        }
