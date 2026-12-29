# -*- coding: utf-8 -*-
"""上线批次顺序卡点判定（本功能的核心）。

## CUSTOM-MODIFIED: 2026-12-25 新增 @ mavis
## 关联设计: docs/designs/2026-12-18_workflow-exec-order-design.md §4（卡点规则）
## 关联规划: docs/designs/2026-12-18_workflow-exec-order-dev-plan.md §3（Phase 1 交付物 1.1 / 1.2）
## 关联变更: docs/changelogs/2026-12-25_workflow-exec-order-phase1.md

## 判定算法（设计稿 §4.1）

    check_gate(workflow, user=None):
        if 功能未启用 or 卡点被旁路:      return PASS
        item = 该工单在批次中的成员记录
        if not item:                       return PASS          # 不在批次 → 行为与现在完全一致
        if 批次已中止:                     return PASS_NOTE
        if item.bypass:                    return PASS_NOTE     # 插队豁免 → 放行，但标注"已插队"
        predecessors = 同批次内 seq < item.seq 的成员
        blocking = 按批次策略挑出"还不该放行"的前置成员
        if not blocking:                   return PASS
        return BLOCK(reason = blocking 清单 + 该先执行谁)

## 三档强度（设计稿 §4.3）

===============  ====================================================
strict(默认)    前置成员必须**全部** ``workflow_finish`` 才放行
permissive      前置成员只要**不在执行中**就放行（已失败/已取消的可跳过）
warn            只提示不拦截
===============  ====================================================

## 关于"顺序互相等待（环）"的诚实实现

``seq`` 是全序时，前置集合恒为 ``seq`` 更小者 ⇒ **数学上不可能出现互相等待**。
真正会把人卡死的现实场景有三个，本模块都做了检测并给出对应话术：

1. **前置工单已失败**（``workflow_exception``）
   —— strict 下后续工单被**永久**拦住，批次再也推不动；
   （``workflow_abort`` 人工终止 = **作废**，已被重提 ⇒ **不挡**后面的工单，
   见 ``docs/changelogs/2026-12-29_release-batch-void-member.md`` §2）；
2. **批次内顺序号重复** —— 并发调序（未加锁的旧代码）可能写出重复 ``seq``，顺序不再全序；
3. **真正的环** —— 防御性检测：在"成员 → 其未完成前置成员"的有向图上做 DFS。
   数据正常时恒为空；一旦有人直接改库把顺序改乱，这一项会真的报出来。
"""

from django.conf import settings

from ..models import (
    POLICY_PERMISSIVE,
    POLICY_STRICT,
    POLICY_WARN,
    WORKFLOW_STATUS_ABORT,
    WORKFLOW_STATUS_EXCEPTION,
    WORKFLOW_STATUS_EXECUTING,
    WORKFLOW_STATUS_FINISH,
    WORKFLOW_STATUS_MANREVIEWING,
    WORKFLOW_STATUS_QUEUING,
    WORKFLOW_STATUS_TIMINGTASK,
    ReleaseBatchItem,
)
from .labels import can_view_workflow, workflow_label, workflow_label_seq

#: 卡点返回码
GATE_PASS = "PASS"
GATE_PASS_NOTE = "PASS_NOTE"
GATE_BLOCK = "BLOCK"

#: 处于"执行中"的一组工单状态（permissive 只被这一组拦住）
_RUNNING_STATUSES = (
    WORKFLOW_STATUS_EXECUTING,
    WORKFLOW_STATUS_QUEUING,
    WORKFLOW_STATUS_TIMINGTASK,
)

#: 处于"已失败 / 已中止"的一组工单状态
_FAILED_STATUSES = (WORKFLOW_STATUS_EXCEPTION, WORKFLOW_STATUS_ABORT)


class GateResult(object):
    """卡点判定结果。

    :param status: ``PASS`` / ``PASS_NOTE`` / ``BLOCK``
    :param reason: **单行**说明（给 ``error.html`` 直接渲染）
    :param lines: 多行说明（给工单详情页区块渲染）
    :param batch: 所属批次（``ReleaseBatch`` 或 None）
    :param item: 成员记录（``ReleaseBatchItem`` 或 None）
    :param blocking: 挡住它的前置成员列表
    :param hints: 附加提示（失败前置 / 重复顺序号 / 环）
    """

    def __init__(
        self,
        status,
        reason="",
        lines=None,
        batch=None,
        item=None,
        blocking=None,
        hints=None,
    ):
        self.status = status
        self.reason = reason
        self.lines = lines or []
        self.batch = batch
        self.item = item
        self.blocking = blocking or []
        self.hints = hints or []

    @property
    def passed(self):
        """是否放行（``PASS`` / ``PASS_NOTE`` 都算放行）。"""
        return self.status in (GATE_PASS, GATE_PASS_NOTE)

    @property
    def is_block(self):
        """是否被拦住。"""
        return self.status == GATE_BLOCK

    @property
    def is_note(self):
        """是否"放行但有话说"（插队 / warn / 批次已中止）。"""
        return self.status == GATE_PASS_NOTE

    def __repr__(self):  # pragma: no cover —— 调试用
        return "<GateResult %s %s>" % (self.status, self.reason[:60])


# ==============================================================================
# 开关
# ==============================================================================


def feature_enabled():
    """功能总开关（``CUSTOM_RELEASE_BATCH_ENABLED``，默认 off）。

    off ⇒ 整套功能（看板路由 + 菜单 + 卡点）都不生效。
    """
    return bool(getattr(settings, "CUSTOM_RELEASE_BATCH_ENABLED", False))


def gate_enabled():
    """卡点旁路开关（``CUSTOM_RELEASE_BATCH_GATE_ENABLED``，默认 on）。

    off ⇒ 只旁路顺序卡点，其它功能不受影响（生产救火通道）。
    """
    return bool(getattr(settings, "CUSTOM_RELEASE_BATCH_GATE_ENABLED", True))


# ==============================================================================
# 工具
# ==============================================================================


def board_url(batch_id):
    """批次看板 URL（路由未注册时退回字面路径）。"""
    try:
        from django.urls import reverse

        return reverse("release_batch:detail", args=(batch_id,))
    except Exception:  # pragma: no cover —— 路由未注册时
        return "/release_batch/detail/%s/" % batch_id


def _member_masked(member, user=None):
    """该成员对当前用户是不是「看不见」（看不见 ⇒ 名称不能露）。"""
    if user is None:
        return True
    return not can_view_workflow(user, member.workflow_id)


def _member_label(member, user=None):
    """一个成员在话术里的标识。

    ## CUSTOM-MODIFIED: 2026-12-29 工单标识改用工单名称 @ mavis
    ## 关联: docs/changelogs/2026-12-29_release-batch-workflow-label.md §3.3
    有权查看 ⇒ 「名称（wf#编号）」；无权查看（或没有 user 上下文）⇒ 只给 ``wf#编号``。
    """
    name = member.workflow.workflow_name if member.workflow else ""
    return workflow_label(
        member.workflow_id, name, masked=_member_masked(member, user)
    )


def _describe(members, user=None):
    """把前置成员拼成「名称（wf#编号，顺序 1）、wf#151（顺序 2）」。

    ## CUSTOM-MODIFIED: 2026-12-29 带工单名称 @ mavis
    ## 关联: docs/changelogs/2026-12-29_release-batch-workflow-label.md §3.3
    没有 user 上下文（默认）时逐字沿用改动前的说法 —— 拿不到权限就不给名称。
    """
    parts = []
    for m in members:
        name = m.workflow.workflow_name if m.workflow else ""
        parts.append(
            workflow_label_seq(
                m.workflow_id, name, seq=m.seq, masked=_member_masked(m, user)
            )
        )
    return "、".join(parts)


def _status_text(status):
    """工单状态的中文说法（话术用）。"""
    ## CUSTOM-MODIFIED: 2026-12-29 补审批中 @ mavis
    ## 关联: docs/changelogs/2026-12-29_workflow-exec-order-phase6.md §3.3
    ## 放宽成员资格后「审批中」的工单也会成为批次成员 ⇒ 话术里要认得这个状态。
    return {
        WORKFLOW_STATUS_FINISH: "已完成",
        WORKFLOW_STATUS_EXECUTING: "执行中",
        WORKFLOW_STATUS_QUEUING: "排队中",
        WORKFLOW_STATUS_TIMINGTASK: "定时执行中",
        WORKFLOW_STATUS_EXCEPTION: "已异常终止",
        WORKFLOW_STATUS_ABORT: "已终止",
        WORKFLOW_STATUS_MANREVIEWING: "审批中",
    }.get(status, status or "未知")


def _waiting_review_text(members, user=None):
    """前置成员里「还在审批中」的那些 —— 拼成一句用户看得懂的解释。

    strict 卡点下，审批中的前置成员照样挡住后面的工单（顺序语义不变）。
    但「请先完成它们」对审批中的工单不成立 —— 它得先过审。
    ⇒ 这里补一句，把"等审批"这层意思说出来。

    ## CUSTOM-MODIFIED: 2026-12-29 带上工单名称 @ mavis
    ## 关联: docs/changelogs/2026-12-29_release-batch-workflow-label.md §3.3
    """
    waiting = [m for m in members if m.workflow.status == WORKFLOW_STATUS_MANREVIEWING]
    if not waiting:
        return ""
    return "其中 %s 还在审批中，要等它审批通过并执行完成后才轮到它。" % "、".join(
        _member_label(m, user) for m in waiting
    )


# ==============================================================================
# 顺序异常检测
# ==============================================================================


def detect_duplicate_seq(members):
    """检测批次内是否存在重复的顺序号。

    :return: 重复的 seq 列表（正常为空）
    """
    seen = {}
    for m in members:
        seen.setdefault(m.seq, 0)
        seen[m.seq] += 1
    return sorted([seq for seq, n in seen.items() if n > 1])


def detect_cycle(members):
    """在"成员 → 其未完成前置成员"的有向图上做 DFS 环检测。

    正常数据（``seq`` 全序）下恒返回空列表 —— 这是**防御性检测**：
    一旦顺序被改成非全序（直接改库 / 早期无锁调序写出重复 seq），这里能报出来。

    :return: 构成环的成员 id 列表（正常为空）
    """
    # 边：member -> 未完成的前置成员
    # （作废成员不算 —— 它不会被"等"，changelog: 2026-12-29_release-batch-void-member.md §3）
    edges = {}
    for m in members:
        edges[m.id] = [
            p.id
            for p in members
            if p.seq < m.seq
            and p.workflow.status != WORKFLOW_STATUS_FINISH
            and not p.is_void()
        ]

    WHITE, GREY, BLACK = 0, 1, 2
    color = dict((m.id, WHITE) for m in members)
    stack = []
    cycle = []

    def _dfs(node_id):
        color[node_id] = GREY
        stack.append(node_id)
        for nxt in edges.get(node_id, []):
            if color.get(nxt, BLACK) == GREY:
                # 找到环：截取 stack 里从 nxt 开始的一段
                idx = stack.index(nxt)
                cycle.extend(stack[idx:])
                return True
            if color.get(nxt, BLACK) == WHITE:
                if _dfs(nxt):
                    return True
        stack.pop()
        color[node_id] = BLACK
        return False

    for m in members:
        if color.get(m.id, WHITE) == WHITE:
            if _dfs(m.id):
                break
    return cycle


def detect_failed_predecessors(members):
    """挑出"已失败 / 已中止"的前置成员 —— strict 下它们会永久拦住后续工单。

    ## CUSTOM-MODIFIED: 2026-12-29 作废成员排除 @ mavis
    ## 关联: docs/changelogs/2026-12-29_release-batch-void-member.md §3
    人工终止的成员是**作废**（已被重提），不再属于"卡住后续"的那一类。
    """
    return [
        m
        for m in members
        if m.workflow.status in _FAILED_STATUSES and not m.is_void()
    ]


# ==============================================================================
# 主判定
# ==============================================================================


def check_gate(workflow, user=None):
    """顺序卡点判定。

    :param workflow: ``SqlWorkflow`` 实例（或任何带 ``id`` 的对象）
    :param user: 当前用户（话术里带工单名称时按权限打码；``None`` ⇒ 只给工单号）
    :return: :class:`GateResult`

    ## CUSTOM-MODIFIED: 2026-12-29 加 user 参数 @ mavis
    ## 关联: docs/changelogs/2026-12-29_release-batch-workflow-label.md §3.3
    ★ **判定逻辑一个字没动** —— ``user`` 只影响话术里点名前置成员时带不带名称。
    """
    # ---- 1. 开关：功能总开关 + 卡点旁路开关 ----
    if not feature_enabled():
        return GateResult(GATE_PASS, reason="上线批次功能未启用，跳过顺序卡点。")
    if not gate_enabled():
        return GateResult(GATE_PASS, reason="顺序卡点已被全局开关旁路。")

    workflow_id = getattr(workflow, "id", None)
    if not workflow_id:
        return GateResult(GATE_PASS, reason="无工单号，跳过顺序卡点。")

    # ---- 2. 不在批次 ⇒ 零侵入 ----
    item = (
        ReleaseBatchItem.objects.select_related("batch")
        .filter(workflow_id=workflow_id)
        .first()
    )
    if item is None:
        return GateResult(
            GATE_PASS, reason="该工单不属于任何上线批次，行为与改动前完全一致。"
        )

    batch = item.batch
    batch_name = batch.name
    url = board_url(batch.id)

    # ---- 3. 批次已中止 ⇒ 顺序约束解除（否则该批次的所有工单会被永久卡死）----
    if batch.is_aborted:
        reason = "上线批次「%s」已人工中止，顺序约束已解除。" % batch_name
        return GateResult(
            GATE_PASS_NOTE,
            reason=reason,
            lines=[reason],
            batch=batch,
            item=item,
        )

    # ---- 4. 插队豁免 ⇒ 放行 + 标注 ----
    if item.bypass:
        reason = "该工单已插队豁免（原因：%s），可先行执行。" % (
            item.bypass_reason or "未填写",
        )
        return GateResult(
            GATE_PASS_NOTE,
            reason=reason,
            lines=[reason],
            batch=batch,
            item=item,
        )

    # ---- 5. 取同批次全部成员，算前置 ----
    members = list(
        batch.items.select_related("workflow").order_by("seq", "id")
    )
    total = len(members)
    predecessors = [m for m in members if m.seq < item.seq]
    # ★ **作废成员（人工终止）不算前置** ——
    #   它已经被重提过了，等它"完成"没有意义；
    #   若把它算进来，strict 下它会**永久**挡住后面的工单。
    #   关联: docs/changelogs/2026-12-29_release-batch-void-member.md §3
    unfinished = [
        m
        for m in predecessors
        if m.workflow.status != WORKFLOW_STATUS_FINISH and not m.is_void()
    ]

    policy = batch.policy
    if policy == POLICY_WARN:
        # warn：只提示不拦截
        if unfinished:
            reason = (
                "该工单属于上线批次「%s」，当前顺序 %s/%s；前面还有 %s 个工单未完成：%s；"
                "本批次卡点强度为 warn，只提示不拦截。"
                % (
                    batch_name,
                    item.seq,
                    total,
                    len(unfinished),
                    _describe(unfinished, user),
                )
            )
            waiting_text = _waiting_review_text(unfinished, user)
            if waiting_text:
                reason = reason + waiting_text
        else:
            reason = "该工单属于上线批次「%s」，当前顺序 %s/%s。" % (
                batch_name,
                item.seq,
                total,
            )
        return GateResult(
            GATE_PASS_NOTE,
            reason=reason,
            lines=reason.split("；"),
            batch=batch,
            item=item,
            blocking=unfinished,
        )

    if policy == POLICY_PERMISSIVE:
        # permissive：只有"正在执行中"的前置才拦
        blocking = [m for m in unfinished if m.workflow.status in _RUNNING_STATUSES]
        verb = "正在执行"
    else:
        # strict（默认）：前置必须全部 workflow_finish
        blocking = unfinished
        verb = "未完成"

    if not blocking:
        reason = "该工单属于上线批次「%s」，当前顺序 %s/%s；顺序满足，放行。" % (
            batch_name,
            item.seq,
            total,
        )
        return GateResult(
            GATE_PASS,
            reason=reason,
            lines=reason.split("；"),
            batch=batch,
            item=item,
        )

    # ---- 6. 被拦：拼话术 ----
    hints = []
    # CUSTOM-MODIFIED: 2026-12-29 审批中提示 @ mavis
    # 关联: docs/changelogs/2026-12-29_workflow-exec-order-phase6.md §3.2 / §3.3
    # strict 下审批中的前置成员照样挡住后面的（顺序语义不变），但要说清"得先等审批"。
    waiting_text = _waiting_review_text(blocking, user)
    if waiting_text:
        hints.append(waiting_text)
    failed = detect_failed_predecessors(blocking)
    if failed:
        hints.append(
            "前置工单 %s 已失败或已终止，strict 卡点会持续拦住后续工单；"
            "可把批次策略切为 permissive，或对该工单使用插队豁免。"
            % "、".join(_member_label(m, user) for m in failed)
        )
    dup = detect_duplicate_seq(members)
    if dup:
        hints.append(
            "检测到批次内存在重复顺序号（%s），并发调整顺序可能导致顺序错乱，请重新调整顺序。"
            % "、".join(str(s) for s in dup)
        )
    cycle = detect_cycle(members)
    if cycle:
        hints.append(
            "检测到顺序互相等待，请调整顺序或用插队豁免解开。"
        )

    reason = (
        "该工单属于上线批次「%s」，当前顺序 %s/%s；前面还有 %s 个工单%s：%s；"
        "请先完成它们，或到批次看板（%s）调整顺序。"
        % (
            batch_name,
            item.seq,
            total,
            len(blocking),
            verb,
            _describe(blocking, user),
            url,
        )
    )
    if hints:
        reason = reason + "".join(hints)

    lines = [
        "该工单属于上线批次「%s」，当前顺序 %s/%s。" % (batch_name, item.seq, total),
        "前面还有 %s 个工单%s：%s。" % (len(blocking), verb, _describe(blocking, user)),
        "请先完成它们，或到批次看板（%s）调整顺序。" % url,
    ]
    lines.extend(hints)

    return GateResult(
        GATE_BLOCK,
        reason=reason,
        lines=lines,
        batch=batch,
        item=item,
        blocking=blocking,
        hints=hints,
    )


def build_block_message(result):
    """把 :class:`GateResult` 拼成给 ``execute_result`` 用的错误说明（多行）。"""
    if not result.lines:
        return result.reason
    return "\n".join(result.lines)


def describe_blocking(result, user=None):
    """被挡住的前置成员的可读描述（详情页用）。

    ## CUSTOM-MODIFIED: 2026-12-29 补 label 字段 @ mavis
    ## 关联: docs/changelogs/2026-12-29_release-batch-workflow-label.md §3.3
    """
    return [
        {
            "workflow_id": m.workflow_id,
            "seq": m.seq,
            "status": m.workflow.status,
            "status_text": _status_text(m.workflow.status),
            "label": _member_label(m, user),
        }
        for m in result.blocking
    ]
