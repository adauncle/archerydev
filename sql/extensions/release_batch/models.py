# -*- coding: utf-8 -*-
"""上线批次（ReleaseBatch）—— 数据模型。

## CUSTOM-MODIFIED: 2026-12-25 新增 @ mavis
## 关联设计: docs/designs/2026-12-18_workflow-exec-order-design.md §3 / §4
## 关联规划: docs/designs/2026-12-18_workflow-exec-order-dev-plan.md §2
## 关联变更: docs/changelogs/2026-12-25_workflow-exec-order-phase0.md

## 状态只存一处（设计稿 §3.4）

``ReleaseBatch`` **不设** ``status`` 列 —— 批次状态由成员工单的工单状态**实时派生**
（:meth:`ReleaseBatch.derive_status`）。理由：状态存两处必然打架
（gh-ost 那边已踩过"progress 快照与终态不一致"的坑）。

唯一的例外是 ``aborted``：批次被**人为中止**是人工事件、不是派生值，
用独立的 ``is_aborted`` 标志位表达，避免把"派生态"与"人工态"塞进同一个字段。

## seq 不建唯一约束（设计稿 §5.2）

``seq`` 只加普通索引 —— 顺序调整一律"整段重排"（事务内重写 1..N）；
若建 ``(batch, seq)`` 唯一约束，整段重排写到一半就会撞约束。
连续性由"整段重排"这条约定保证，并由 Phase 2 的 reorder + 单测守住。
"""

from django.core.exceptions import ValidationError
from django.db import models

#: 工单状态常量（与 sql/models.py 里的字面量一致，避免散落字符串）
WORKFLOW_STATUS_QUEUING = "workflow_queuing"
WORKFLOW_STATUS_EXECUTING = "workflow_executing"
WORKFLOW_STATUS_TIMINGTASK = "workflow_timingtask"
WORKFLOW_STATUS_FINISH = "workflow_finish"
WORKFLOW_STATUS_EXCEPTION = "workflow_exception"
WORKFLOW_STATUS_ABORT = "workflow_abort"
## CUSTOM-MODIFIED: 2026-12-28 补两个状态常量（Phase 2 的"可重排"判定要用） @ mavis
WORKFLOW_STATUS_REVIEW_PASS = "workflow_review_pass"
WORKFLOW_STATUS_MANREVIEWING = "workflow_manreviewing"

#: 卡点强度（批次级可配，默认 strict）
POLICY_STRICT = "strict"
POLICY_PERMISSIVE = "permissive"
POLICY_WARN = "warn"
POLICY_CHOICES = (
    (POLICY_STRICT, "strict（顺序不对就执行不了，默认）"),
    (POLICY_PERMISSIVE, "permissive（前置不在执行中即放行）"),
    (POLICY_WARN, "warn（只提示不拦截）"),
)

#: 留痕的操作类型
OPERATION_TYPES = (
    ("create", "新建批次"),
    ("add_item", "加入工单"),
    ("remove_item", "移除工单"),
    ("reorder", "调整顺序"),
    ("bypass", "插队豁免"),
    ("unbatch", "撤销插队"),
    ("abort", "中止批次"),
    ("policy_change", "变更卡点强度"),
    ## CUSTOM-MODIFIED: 2026-12-29 新增「删除批次」操作类型 @ mavis
    ## 关联: docs/changelogs/2026-12-29_release-batch-delete.md
    ("delete", "删除批次"),
)


class ReleaseBatch(models.Model):
    """上线批次 —— 一次上线的容器。

    批次内工单通过 :class:`ReleaseBatchItem` 挂接，按 ``seq`` 决定执行顺序；
    卡点判定（设计稿 §4）由 Phase 1 的 ``services/gate.py`` 负责。
    """

    name = models.CharField("批次名", max_length=100)
    demand_url = models.CharField("需求 / 上线单链接", max_length=500, blank=True, default="")
    group_id = models.IntegerField("主组（批次负责组）", default=0)
    policy = models.CharField(
        "卡点强度", max_length=20, default=POLICY_STRICT, choices=POLICY_CHOICES
    )
    remark = models.TextField("备注", blank=True, default="")

    created_by = models.CharField("创建人", max_length=30, blank=True, default="")
    created_by_display = models.CharField("创建人显示名", max_length=50, blank=True, default="")
    create_time = models.DateTimeField("创建时间", auto_now_add=True)
    finish_time = models.DateTimeField("完成时间", null=True, blank=True)

    # ---- 人工中止（不是派生状态，见文件头说明）----
    is_aborted = models.BooleanField("已人工中止", default=False)
    abort_reason = models.CharField("中止原因", max_length=255, blank=True, default="")
    abort_time = models.DateTimeField("中止时间", null=True, blank=True)

    class Meta:
        db_table = "release_batch"
        verbose_name = "上线批次"
        verbose_name_plural = "上线批次"
        ordering = ("-create_time",)

    def __str__(self):
        return self.name

    # ---------------------------------------------------------------- 派生状态

    def item_status_counts(self):
        """成员工单按工单状态分组计数（派生，不落库）。

        ## CUSTOM-MODIFIED: 2026-12-29 拆出「作废」口径 @ mavis
        ## 关联: docs/changelogs/2026-12-29_release-batch-void-member.md §3
        ``workflow_abort``（人工终止）的成员是**作废**的 —— 它不计入异常、
        也不计入进度分母（``effective``）。``total`` 仍是全部成员数
        （顺序位置、删除确认里的成员数要用它）。

        :return: dict(total/effective/void/pending/queuing/executing/timingtask/finished/exception)
        """
        counts = {
            "total": 0,
            "effective": 0,
            "void": 0,
            "pending": 0,
            "queuing": 0,
            "executing": 0,
            "timingtask": 0,
            "finished": 0,
            "exception": 0,
        }
        for item in self.items.select_related("workflow").all():
            counts["total"] += 1
            status = item.workflow.status if item.workflow_id else ""
            if status == WORKFLOW_STATUS_EXECUTING:
                counts["executing"] += 1
            elif status == WORKFLOW_STATUS_QUEUING:
                counts["queuing"] += 1
            elif status == WORKFLOW_STATUS_TIMINGTASK:
                counts["timingtask"] += 1
            elif status == WORKFLOW_STATUS_FINISH:
                counts["finished"] += 1
            elif status == WORKFLOW_STATUS_ABORT:
                # 作废（人工终止）—— 不是异常，不计入进度
                counts["void"] += 1
            elif status == WORKFLOW_STATUS_EXCEPTION:
                counts["exception"] += 1
            else:
                counts["pending"] += 1
        counts["effective"] = counts["total"] - counts["void"]
        return counts

    def derive_status(self):
        """批次状态（派生，不落库）。

        优先级：aborted → executing → exception → finished → pending。

        ## CUSTOM-MODIFIED: 2026-12-29 作废成员不影响批次状态 @ mavis
        ## 关联: docs/changelogs/2026-12-29_release-batch-void-member.md §3
        分母用**有效成员数**（不含人工终止的作废成员）——
        作废的工单已被重提，不该让批次显示「有异常」。
        """
        if self.is_aborted:
            return "aborted"
        counts = self.item_status_counts()
        total = counts["effective"]
        if total == 0:
            return "pending"
        if counts["executing"] or counts["queuing"]:
            return "executing"
        if counts["exception"]:
            return "exception"
        if counts["finished"] == total:
            return "finished"
        return "pending"

    def progress(self):
        """进度（已完成数 / 有效成员数），列表页显示 "3/8 已完成"。

        ## CUSTOM-MODIFIED: 2026-12-29 分母不含作废成员 @ mavis
        ## 关联: docs/changelogs/2026-12-29_release-batch-void-member.md §3.3
        """
        counts = self.item_status_counts()
        return counts["finished"], counts["effective"]

    def next_item(self):
        """下一个该执行的成员（设计稿 §2）。

        = 批次内第一个「未完成且未插队豁免」的工单。

        ## CUSTOM-MODIFIED: 2026-12-29 跳过作废成员 @ mavis
        ## 关联: docs/changelogs/2026-12-29_release-batch-void-member.md §3
        作废（人工终止）的工单不会被推成「下一个该执行」——
        否则 DBA 会被引导去执行一张已经作废的单。
        """
        for item in self.items.select_related("workflow").order_by("seq", "id"):
            if item.bypass:
                continue
            if item.is_finished():
                continue
            if item.is_void():
                continue
            return item
        return None


class ReleaseBatchItem(models.Model):
    """批次成员 —— 一个工单 + 它的顺序号 + 是否插队豁免。

    不变式（设计稿 §3.5）在本类里的落点：

    1. 一个工单最多属于一个批次 → ``workflow`` 是一对一（``OneToOneField``，
       即"FK + unique"，DB 层就是唯一约束）；
    2. 同批次内 ``seq`` 连续 1..N → 不建唯一约束，靠"整段重排"（Phase 2）；
    3. 已 executing/finish/exception 的成员顺序锁定 → :meth:`is_locked`；
    4. ``bypass=True`` 必须填原因 → :meth:`save` 校验；
    5. 卡点只看同批次内 ``seq`` 更小的成员 → :meth:`predecessors`。
    """

    batch = models.ForeignKey(
        "release_batch.ReleaseBatch",
        on_delete=models.CASCADE,
        related_name="items",
        verbose_name="上线批次",
    )
    workflow = models.OneToOneField(
        "sql.SqlWorkflow",
        on_delete=models.CASCADE,
        related_name="release_batch_item",
        verbose_name="工单",
        ## CUSTOM-MODIFIED: 2026-12-31 不建数据库级外键约束 @ mavis
        ## 110 prod 是 **MySQL 5.7**（dev 是 8.0）⇒ 5.7 不允许 bigint 外键指向 int 列，
        ## 而 Django 给外键列建的是 bigint、``sql_workflow.id`` 在 prod 上是 int(11)
        ## ⇒ 建表时直接报 MySQL 1215 "Cannot add foreign key constraint"。
        ## ⇒ 只去掉**数据库级**约束，ORM 关系（item.workflow / 级联删除）完全不变。
        ## 关联: docs/changelogs/2026-12-31_workflow-exec-order-phase4-mysql57-fk.md
        db_constraint=False,
    )
    seq = models.IntegerField("顺序号（1..N）", default=0)
    bypass = models.BooleanField("插队豁免", default=False)
    bypass_reason = models.CharField("插队原因", max_length=255, blank=True, default="")
    note = models.CharField("批次内说明", max_length=255, blank=True, default="")
    create_time = models.DateTimeField("加入时间", auto_now_add=True)
    update_time = models.DateTimeField("更新时间", auto_now=True)

    class Meta:
        db_table = "release_batch_item"
        verbose_name = "上线批次成员"
        verbose_name_plural = "上线批次成员"
        ordering = ("batch_id", "seq", "id")
        indexes = [models.Index(fields=["batch", "seq"], name="rb_item_batch_seq_idx")]

    def __str__(self):
        return "batch=%s seq=%s wf=%s" % (self.batch_id, self.seq, self.workflow_id)

    def save(self, *args, **kwargs):
        """保存前校验：插队豁免必须填原因（不变式 4）。"""
        if self.bypass and not (self.bypass_reason or "").strip():
            raise ValidationError({"bypass_reason": "插队豁免必须填写原因"})
        super().save(*args, **kwargs)

    # ---------------------------------------------------------------- 判定助手

    def is_void(self):
        """该成员对应的工单是否已被**人工终止**（作废）。

        作废的工单在批次里等于"不在批次里"：不挡后面的卡点、不计进度、
        不影响批次状态、不会被推成「下一个该执行」——
        但仍允许手动移出批次（它占着顺序位）。

        ## CUSTOM-MODIFIED: 2026-12-29 新增 @ mavis
        ## 关联: docs/changelogs/2026-12-29_release-batch-void-member.md §3
        """
        if not self.workflow_id:
            return False
        return self.workflow.status == WORKFLOW_STATUS_ABORT

    def is_finished(self):
        """该成员对应的工单是否已完成（workflow_finish）。"""
        return bool(self.workflow_id) and self.workflow.status == WORKFLOW_STATUS_FINISH

    def is_locked(self):
        """执行锁定（不变式 3）—— 已 executing / finish / exception 的成员不可再改顺序。

        ## CUSTOM-MODIFIED: 2026-12-28 补 abort @ mavis
        ## 已终止的工单同样不该被拖动顺序（它的位置是别人等待的依据）。
        """
        if not self.workflow_id:
            return False
        return self.workflow.status in (
            WORKFLOW_STATUS_EXECUTING,
            WORKFLOW_STATUS_FINISH,
            WORKFLOW_STATUS_EXCEPTION,
            WORKFLOW_STATUS_ABORT,
        )

    def is_seq_locked(self):
        """顺序锁定 —— 已经开始（含排队 / 定时 / 已终止）的成员顺序只读。

        ## CUSTOM-MODIFIED: 2026-12-28 新增 @ mavis
        ## 与 :meth:`is_locked` 区分：
        ##   ``is_locked``       = 执行锁定 ⇒ 决定是否隐藏「去执行」按钮；
        ##   ``is_seq_locked``   = 顺序锁定 ⇒ 决定是否显示调序按钮。
        ## 排队中 / 定时执行中的工单还没执行完，仍可「去执行」（排队重试），
        ## 但它们的顺序已经不能动了 —— 两者不能混成一个判定。
        """
        from .services.reorder import is_movable

        return not is_movable(self)

    def predecessors(self):
        """同批次内 ``seq`` 更小的成员（不变式 5：卡点只看这些）。

        :return: QuerySet，按 (seq, id) 排序
        """
        return ReleaseBatchItem.objects.filter(batch_id=self.batch_id, seq__lt=self.seq).order_by(
            "seq", "id"
        )


class ReleaseBatchLog(models.Model):
    """上线批次操作留痕。

    顺序调整属于生产变更动作，**必须**留痕（谁、何时、从哪到哪、为什么）。

    ## CUSTOM-MODIFIED: 2026-12-29 留痕要在「删除批次」之后活下来 @ mavis
    ## 关联: docs/changelogs/2026-12-29_release-batch-delete.md §2.3

    ``batch`` 原本是 ``on_delete=CASCADE`` ⇒ 批次一删，留痕跟着全没了，
    「谁在何时以什么原因删了这个批次」就查不到了。
    ⇒ 改成 ``SET_NULL + null=True``：批次删掉后留痕行还在，只是 ``batch_id`` 置空；
    批次名靠 :attr:`batch_name` 快照字段保留 ⇒ admin 里仍看得出是哪个批次。
    """

    batch = models.ForeignKey(
        "release_batch.ReleaseBatch",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="logs",
        verbose_name="上线批次",
    )
    ## 批次名快照 —— 批次被删后，靠它认出留痕属于哪个批次
    batch_name = models.CharField("批次名（删除后留痕用）", max_length=100, blank=True, default="")
    operation_type = models.CharField("操作类型", max_length=30, choices=OPERATION_TYPES)
    operation_info = models.CharField("操作说明", max_length=500, blank=True, default="")
    before_seq = models.IntegerField("调整前顺序号", null=True, blank=True)
    after_seq = models.IntegerField("调整后顺序号", null=True, blank=True)
    operator = models.CharField("操作人", max_length=30, blank=True, default="")
    operator_display = models.CharField("操作人显示名", max_length=50, blank=True, default="")
    create_time = models.DateTimeField("操作时间", auto_now_add=True)

    class Meta:
        db_table = "release_batch_log"
        verbose_name = "上线批次操作留痕"
        verbose_name_plural = "上线批次操作留痕"
        ordering = ("-create_time",)

    def __str__(self):
        # 批次被删后 batch_id 为空 ⇒ 用批次名快照兜底，别显示成 "None"
        name = self.batch.name if self.batch_id else (self.batch_name or "-")
        return "batch=%s %s %s" % (name, self.operation_type, self.operation_info)
