# -*- coding: utf-8 -*-
"""上线批次事件的通知：收件人解析 + 文案构造。

## CUSTOM-MODIFIED: 2026-12-28 新增 @ mavis
## 关联设计: docs/designs/2026-12-18_workflow-exec-order-design.md §5.4
## 关联规划: docs/designs/2026-12-18_workflow-exec-order-dev-plan.md §4（交付物 2.8 / 2.9）
## 关联变更: docs/changelogs/2026-12-28_workflow-exec-order-phase2.md

## 为什么单独放一个模块

通知**通道**在 ``sql/notify.py``（上游文件，不动它的既有通道逻辑），
而**收件人怎么算、消息怎么写**是本功能的业务规则 ⇒ 放 app 里，随功能一起下线。

## 四个事件（设计稿 §5.4 原表 + Phase 7 追加）

===========================  ==========================================  ==============================
事件                          通知内容                                      收件人
===========================  ==========================================  ==============================
顺序被调整                     批次 X 的执行顺序已调整：wf#153 从第 4 位移到第 3 位（原因）  成员工单提交人 + 批次创建人
工单被卡                      批次 X 的 wf#152 未执行：顺序未满足，应先执行 wf#150            该工单提交人 + 批次创建人
定时执行到点被卡                批次 X 的 wf#152 定时执行未执行：顺序未满足…                  同上
批次被删除                     批次 X 已被删除：里面的工单不再受上线顺序约束（原因）              同上
===========================  ==========================================  ==============================

## CUSTOM-MODIFIED: 2026-12-29 追加「批次被删除」事件 @ mavis
## 关联: docs/changelogs/2026-12-29_release-batch-delete.md §2.5
## 删批次时**收件人要在删之前取**（批次删了就拿不到成员了）⇒ 见 ``member_recipients``。

## 通知失败绝不影响业务动作

调序 / 插队本身已经落库，通知只是附加动作 —— 本模块对外的每个入口都 try/except 兜底，
异常只记日志，不往上抛。
"""

import logging

from sql.models import Users
from sql.notify import ReleaseBatchEvent, notify_for_release_batch

from .gate import board_url

logger = logging.getLogger("default")


def _users_by_username(names):
    """用户名列表 → ``Users`` 列表（去重、跳过不存在的）。"""
    names = [n for n in dict.fromkeys(names or []) if n]
    if not names:
        return []
    return list(Users.objects.filter(username__in=names))


def _creator_of(batch):
    """批次创建人（用户名 + 显示名）。"""
    username = batch.created_by or ""
    display = batch.created_by_display or username
    return username, display


def _member_submitters(batch):
    """批次全部成员工单的提交人（去重）。"""
    usernames = [
        item.workflow.engineer
        for item in batch.items.select_related("workflow").all()
        if item.workflow_id and item.workflow.engineer
    ]
    return _users_by_username(usernames)


def _build_event(
    event,
    title,
    content,
    group_id,
    batch,
    workflow_id=0,
    operator="",
    operator_display="",
    recipients=None,
    cc_recipients=None,
):
    """组装一个 :class:`ReleaseBatchEvent` 载荷。"""
    return ReleaseBatchEvent(
        event=event,
        title=title,
        content=content,
        group_id=group_id or 0,
        batch_id=batch.id if batch else 0,
        batch_name=batch.name if batch else "",
        workflow_id=workflow_id or 0,
        operator=operator or "",
        operator_display=operator_display or "",
        recipients=recipients or [],
        cc_recipients=cc_recipients or [],
    )


def _send(event):
    """发送（失败只记日志，不影响业务）。"""
    try:
        notify_for_release_batch(event)
    except Exception:
        logger.error(
            "上线批次通知发送失败: event=%s batch_id=%s",
            event.event,
            event.batch_id,
            exc_info=True,
        )


# ==============================================================================
# 事件一：顺序被调整
# ==============================================================================


def notify_reordered(batch, item, before_seq, after_seq, reason="", operator="",
                     operator_display=""):
    """顺序被调整 —— 通知成员工单提交人 + 批次创建人。"""
    if not batch or not item:
        return
    try:
        detail = "（原因：%s）" % reason if reason else ""
        content = (
            "上线批次「%s」的执行顺序已调整：wf#%s 从第 %s 位移到第 %s 位%s。\n"
            "批次看板：%s"
            % (
                batch.name,
                item.workflow_id,
                before_seq,
                after_seq,
                detail,
                board_url(batch.id),
            )
        )
        recipients = _member_submitters(batch)
        creator_username, _ = _creator_of(batch)
        cc = [
            user
            for user in _users_by_username([creator_username])
            if user not in recipients
        ]
        event = _build_event(
            "reordered",
            "[Archery 通知]上线批次顺序已调整",
            content,
            batch.group_id,
            batch,
            workflow_id=item.workflow_id,
            operator=operator,
            operator_display=operator_display,
            recipients=recipients,
            cc_recipients=cc,
        )
        _send(event)
    except Exception:
        logger.error("上线批次「顺序被调整」通知构造失败", exc_info=True)


# ==============================================================================
# 事件二 / 三：工单被卡 / 定时到点被卡
# ==============================================================================


def notify_blocked(gate_result, timing=False):
    """工单被卡 / 定时到点被卡 —— 通知该工单提交人 + 批次创建人。

    :param gate_result: :class:`sql.extensions.release_batch.services.gate.GateResult`
    :param timing: True = 定时/队列到点被卡；False = 手工点执行被拦
    """
    try:
        batch = getattr(gate_result, "batch", None)
        item = getattr(gate_result, "item", None)
        if not batch or not item:
            return
        workflow = item.workflow
        blocking = getattr(gate_result, "blocking", None) or []
        first = blocking[0] if blocking else None
        should = (
            "，应先执行 wf#%s" % first.workflow_id if first is not None else ""
        )
        prefix = "定时执行未执行" if timing else "未执行"
        content = (
            "上线批次「%s」的 wf#%s %s：顺序未满足%s。\n"
            "批次看板：%s"
            % (batch.name, item.workflow_id, prefix, should, board_url(batch.id))
        )
        submitter = workflow.engineer if _has_submitter(workflow) else ""
        recipients = _users_by_username([submitter])
        creator_username, _ = _creator_of(batch)
        cc = [
            user
            for user in _users_by_username([creator_username])
            if user not in recipients
        ]
        event = _build_event(
            "timing_blocked" if timing else "blocked",
            "[Archery 通知]上线批次%s" % ("定时执行被卡" if timing else "工单被卡"),
            content,
            batch.group_id,
            batch,
            workflow_id=item.workflow_id,
            recipients=recipients,
            cc_recipients=cc,
        )
        _send(event)
    except Exception:
        logger.error("上线批次「工单被卡」通知构造失败", exc_info=True)


def _has_submitter(workflow):
    """工单对象是否存在且有提交人（提交人是「工单被卡」通知的主送）。"""
    return bool(workflow and getattr(workflow, "engineer", ""))


# ==============================================================================
# 事件四：批次被删除
# ==============================================================================


## CUSTOM-MODIFIED: 2026-12-29 新增「批次被删除」事件 @ mavis
## 关联: docs/changelogs/2026-12-29_release-batch-delete.md §2.5
def member_recipients(batch):
    """批次通知的收件人（成员工单提交人 + 批次创建人）。

    删批次这类操作，批次删掉之后就拿不到成员了 ⇒ 收件人必须在**删之前**取。

    :return: ``(主送列表, 抄送列表)``
    """
    recipients = _member_submitters(batch)
    creator_username, _ = _creator_of(batch)
    cc = [
        user
        for user in _users_by_username([creator_username])
        if user not in recipients
    ]
    return recipients, cc


def notify_deleted(batch_name, workflow_ids, reason="", recipients=None,
                   cc_recipients=None, operator="", operator_display=""):
    """批次被删除 —— 里面的工单**不再受上线顺序约束** ⇒ 通知工单提交人。

    批次没了 ⇒ 不能再给批次看板链接（会 404），改成给批次列表页。
    """
    try:
        ids = list(workflow_ids or [])
        if ids:
            member_desc = "、".join("wf#%s" % wid for wid in ids)
            member_line = "批次里的工单（%s）" % member_desc
        else:
            member_line = "批次里没有工单"
        content = (
            "上线批次「%s」已被删除。\n"
            "%s不再受上线顺序约束，可以自行执行。\n"
            "删除原因：%s\n"
            "批次列表：%s"
            % (
                batch_name,
                member_line,
                reason,
                _batch_list_url(),
            )
        )
        event = ReleaseBatchEvent(
            event="deleted",
            title="[Archery 通知]上线批次已删除",
            content=content,
            group_id=0,
            batch_id=0,
            batch_name=batch_name,
            workflow_id=0,
            operator=operator or "",
            operator_display=operator_display or "",
            recipients=recipients or [],
            cc_recipients=cc_recipients or [],
        )
        _send(event)
    except Exception:
        logger.error("上线批次「批次被删除」通知构造失败", exc_info=True)


def _batch_list_url():
    """批次列表页 URL（批次已删，看板链接会 404）。"""
    try:
        from django.urls import reverse

        return reverse("release_batch:list")
    except Exception:  # pragma: no cover —— 路由未就位时的兜底
        return "/release_batch/list/"
