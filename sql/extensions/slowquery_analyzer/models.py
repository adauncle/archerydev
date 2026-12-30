# -*- coding: utf-8 -*-
"""慢查分析 —— 数据模型（分析批次 + 单条分析结果）。

## CUSTOM-MODIFIED: 2026-12-22 新增 @ mavis
## 关联设计: docs/designs/2026-12-22_slowquery-analysis-export-design.md §4.3 / §5.4
## 关联变更: docs/changelogs/2026-12-22_slowquery-phase1-l1-l2-report.md

## 状态只存一处（设计稿 §5.4）

``Batch`` 表**不设** ``status`` / ``total`` / ``success`` / ``failed`` 列 ——
批次终态与计数**全部由条目实时派生**。理由：状态存两处必然打架
（gh-ost 那边已踩过"进度快照与终态不一致"的坑）。

只有 ``Item.status`` 落库 —— 那是真实的执行状态，不是派生值。

## Phase 2 新增 ``explain_plan``

L3 在线 EXPLAIN 的产出**落库**（JSONField）—— 报告 markdown 是给人看的，
执行计划行 + 解读要能**结构化查询**（Phase 4 导出直接用它，不必再回解析 markdown）。
字段是 ``default=dict``，L3 没跑时就是空 dict ⇒ **不区分"没跑"与"跑出空"**，
真正的状态在 ``online_status``（引擎返回值）与 ``report_md`` 里。
"""

from django.db import models


class SlowQueryAnalysisBatch(models.Model):
    """慢查分析批次。

    批次终态（running / success / partial / failed）与计数**不落库**，
    由 :meth:`SlowQueryAnalysisItem.derive_batch_status` 派生。
    """

    instance_name = models.CharField("被分析实例", max_length=100)
    db_name = models.CharField("数据库", max_length=100, blank=True, default="")
    start_time = models.DateTimeField("慢日志时间窗开始", null=True, blank=True)
    end_time = models.DateTimeField("慢日志时间窗结束", null=True, blank=True)
    engine_level = models.CharField("引擎档位", max_length=20, default="static")
    trigger_type = models.CharField(
        "触发方式", max_length=10, default="single", choices=(("single", "单条"), ("batch", "批量"))
    )
    created_by = models.CharField("触发人", max_length=100, blank=True, default="")
    created_by_display = models.CharField("触发人显示名", max_length=100, blank=True, default="")
    create_time = models.DateTimeField("创建时间", auto_now_add=True)
    finish_time = models.DateTimeField("完成时间", null=True, blank=True)
    error_message = models.TextField("批次级失败原因", blank=True, default="")

    ## CUSTOM-MODIFIED: 2026-12-24 Phase 4 —— 导出留痕 @ mavis
    ## 关联设计: docs/designs/2026-12-22_slowquery-analysis-export-design.md §7.3
    ## 关联变更: docs/changelogs/2026-12-24_slowquery-phase4-export.md
    ##
    ## 每次导出**追加**一条（时间 / 导出人 / 格式 / 是否脱敏 / 导出条数 / 文件名）。
    ## ★ 留痕**不含 SQL 原文** —— 只有文件名与计数，属"不带业务数据"的结构化元数据。
    export_log = models.JSONField("导出留痕", default=list, blank=True)

    class Meta:
        db_table = "slowquery_analysis_batch"
        verbose_name = "慢查分析批次"
        verbose_name_plural = "慢查分析批次"
        ordering = ("-create_time",)

    def __str__(self):
        return "%s / %s / %s" % (self.instance_name, self.db_name or "all", self.engine_level)

    # ---------------------------------------------------------------- 派生状态
    def derive_status(self):
        """批次终态（派生，不落库）。

        全部条目 success → success；有 failed → partial；全部 failed → failed；
        存在 pending/running → running。
        """
        counts = self.item_status_counts()
        total = counts.get("total", 0)
        if total == 0:
            return "running"
        if counts.get("pending", 0) or counts.get("running", 0):
            return "running"
        if counts.get("failed", 0) and counts.get("success", 0):
            return "partial"
        if counts.get("failed", 0):
            return "failed"
        return "success"

    def item_status_counts(self):
        """条目状态计数（派生，不落库）"""
        rows = self.items.values_list("status", flat=True)
        counts = {"total": 0, "pending": 0, "running": 0, "success": 0, "failed": 0, "skipped": 0}
        for status in rows:
            counts["total"] += 1
            if status in counts:
                counts[status] += 1
        return counts


class SlowQueryAnalysisItem(models.Model):
    """单条 SQL 的分析结果。"""

    batch = models.ForeignKey(
        SlowQueryAnalysisBatch,
        on_delete=models.CASCADE,
        related_name="items",
        verbose_name="批次",
    )
    checksum = models.CharField("慢日志指纹 checksum", max_length=32)
    instance_name = models.CharField("实例", max_length=100)
    db_name = models.CharField("数据库", max_length=100, blank=True, default="")
    sql_fingerprint = models.TextField("归一化 SQL", blank=True, default="")
    sql_sample = models.TextField("原始样例", blank=True, default="")
    metrics = models.JSONField("慢日志指标快照", default=dict, blank=True)
    level = models.CharField("最高等级", max_length=2, blank=True, default="")
    analysis_scope = models.CharField("分析范围", max_length=20, blank=True, default="")
    suggestions = models.JSONField("结构化建议", default=list, blank=True)
    report_md = models.TextField("Markdown 报告", blank=True, default="")
    explain_plan = models.JSONField(
        "执行计划快照",
        default=dict,
        blank=True,
        help_text="L3 在线 EXPLAIN 的结果：原始行 + soar 解读 + 状态 + 降级原因",
    )
    engine_used = models.CharField("实际生效引擎", max_length=20, blank=True, default="")
    status = models.CharField(
        "状态",
        max_length=20,
        default="pending",
        choices=(
            ("pending", "待处理"),
            ("running", "分析中"),
            ("success", "成功"),
            ("failed", "失败"),
            ("skipped", "跳过"),
        ),
    )
    error_message = models.TextField("失败原因", blank=True, default="")
    duration_ms = models.IntegerField("单条耗时(ms)", default=0)
    heartbeat_at = models.DateTimeField("心跳时间", null=True, blank=True)
    create_time = models.DateTimeField("创建时间", auto_now_add=True)
    update_time = models.DateTimeField("更新时间", auto_now=True)

    class Meta:
        db_table = "slowquery_analysis_item"
        verbose_name = "慢查分析结果"
        verbose_name_plural = "慢查分析结果"
        ordering = ("id",)
        unique_together = ("instance_name", "checksum", "batch")
        indexes = [models.Index(fields=["instance_name", "checksum"])]

    def __str__(self):
        return "%s / %s" % (self.instance_name, self.checksum)

    def top_level(self):
        """本条 SQL 的最高等级（实测类优先）"""
        rank = {"P0": 0, "P1": 1, "P2": 2}
        best = ""
        for item in self.suggestions or []:
            level = item.get("severity")
            if level not in rank:
                continue
            if not best or rank[level] < rank[best]:
                best = level
        return best


class SlowQueryCollectTask(models.Model):
    """慢查日志**采集**任务（手动触发 DB 侧的封口 + 分析）。

    ## CUSTOM-MODIFIED: 2026-12-30 新增 @ mavis
    ## 关联设计: docs/designs/2026-12-30_slowquery-collect-now-design.md §5
    ## 关联变更: docs/changelogs/2026-12-30_slowquery-collect-now.md

    与 :class:`SlowQueryAnalysisBatch` 是**两件事**：

    * 本表 = 「把慢日志**采集**进 Archery」（跑 DB 主机的 pt-query-digest 管道）；
    * Batch = 「对已入库的慢日志**出分析报告**」。

    两段原始输出都留档 —— 采集脚本自带三重对账（事件数 / 指纹落库数 / pipeline 错误），
    出问题时原始输出是唯一的现场。
    """

    status = models.CharField(
        "状态",
        max_length=20,
        default="running",
        choices=(
            ("running", "执行中"),
            ("success", "成功"),
            ("failed", "失败"),
        ),
    )
    host = models.CharField("执行目标主机", max_length=100, blank=True, default="")
    cut_output = models.TextField("封口脚本输出", blank=True, default="")
    analyze_output = models.TextField("分析脚本输出", blank=True, default="")
    files_analyzed = models.IntegerField("本次分析的归档数", default=0)
    fingerprints = models.IntegerField("本次入库的指纹数", default=0)
    events = models.IntegerField("本次解析的事件数", default=0)
    skipped = models.IntegerField("已处理跳过的归档数", default=0)
    failed_files = models.IntegerField("失败的归档数", default=0)
    degraded = models.IntegerField("降级（截断）写入的归档数", default=0)
    created_by = models.CharField("触发人", max_length=100, blank=True, default="")
    created_by_display = models.CharField("触发人显示名", max_length=100, blank=True, default="")
    create_time = models.DateTimeField("创建时间", auto_now_add=True)
    finish_time = models.DateTimeField("完成时间", null=True, blank=True)
    error_message = models.TextField("失败原因", blank=True, default="")

    class Meta:
        db_table = "slowquery_collect_task"
        verbose_name = "慢查采集任务"
        verbose_name_plural = "慢查采集任务"
        ordering = ("-create_time",)

    def __str__(self):
        return "%s / %s" % (self.host or "-", self.status)
