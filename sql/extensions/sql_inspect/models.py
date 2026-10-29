"""RaccoonX 数据库巡检 —— 数据模型。

## CUSTOM-MODIFIED: RaccoonX 接入 Archery Phase 1 (路 2) @ 2026-10-29 @ mavis
## 关联设计: docs/designs/2026-10-28_raccoonx-integration-design-v2.md §3.3
##           + §「Phase 1 路线修订（路 2）」§B
## 关联 changelog: docs/changelogs/2026-10-29_raccoonx-phase1-implementation.md

4 张表:
- ext_inspect_task          巡检任务 (一次巡检 = 一条记录)
- ext_inspect_finding       巡检问题条目 (RaccoonX 出, Archery 归一化)
- ext_inspect_index_advice  ★ 索引建议 (Archery 侧自算, 路 2 核心产物)
- ext_inspect_schedule      定时巡检配置 (Phase 2)

## ⚠️ 明细表一律不加唯一约束 (DBA-bug 51 教训)
同一张表同一个字段可能被多条不同 SQL 命中 → 多条 finding / 多条 advice 是**合法场景**。
DBA-bug 51 的教训是「docstring 里的唯一约束防重可能是空头支票」——
这里反过来: **不该加的别加**, 加了会让第二个 create 抛 IntegrityError 把整个事务回滚。
"""

from django.conf import settings
from django.db import models


## 四档级别。RaccoonX 的 col2 字段中英文混用 (基线类 HIGH/LOW, 规则类 高风险/中风险),
## 归一化在 services/issue_normalizer.py 的 LEVEL_MAP 里做, 两套都要映射。
LEVEL_CHOICES = (
    ("high", "高风险"),
    ("medium", "中风险"),
    ("low", "低风险"),
    ("info", "提示"),
)


class InspectTask(models.Model):
    """巡检任务 (一次巡检 = 一条记录)。"""

    STATUS_CHOICES = (
        ("queued", "排期中"),
        ("running", "巡检中"),
        ("success", "已完成"),
        ("failed", "失败"),
        ("cancelled", "已取消"),
    )

    id = models.AutoField(primary_key=True)
    instance = models.ForeignKey(
        "sql.Instance", on_delete=models.CASCADE, verbose_name="实例",
    )
    ## CUSTOM-MODIFIED: 路 2 @ 2026-10-29 @ mavis
    ## MySQL 是**实例级**巡检 (Phase 0 实测: payload 的 database 字段对 mysql 无效),
    ## 所以 db_name 只作为"发起时的备注", 不作为巡检参数, 允许为空。
    db_name = models.CharField("数据库", max_length=64, default="", blank=True)

    # ===== RaccoonX 端 =====
    raccoonx_task_id = models.CharField(
        "RaccoonX 任务ID", max_length=64, default="", blank=True,
    )
    ## CUSTOM-MODIFIED: 路 2 新增 inspector_token @ 2026-10-29 @ mavis
    ## 关联: docs/changelogs/2026-10-29_raccoonx-phase1-implementation.md §3
    ## 触发巡检时传 inspector="archery-<task_id>", RaccoonX 会把它拼进报告文件名,
    ## 之后在 GET /api/reports 里按这个 token 精确命中报告 → 取 auto_analyze。
    inspector_token = models.CharField(
        "巡检标识", max_length=64, default="", blank=True,
        help_text="archery-<task_id>, 用于在 /api/reports 里精确匹配报告",
    )
    report_url = models.CharField(
        "报告链接", max_length=512, default="", blank=True,
    )

    # ===== 结果 =====
    status = models.CharField(
        "状态", max_length=16, choices=STATUS_CHOICES, default="queued",
    )
    health_score = models.IntegerField("健康分", null=True, blank=True)
    risk_high = models.IntegerField("高风险数", default=0)
    risk_medium = models.IntegerField("中风险数", default=0)
    risk_low = models.IntegerField("低风险数", default=0)
    risk_info = models.IntegerField("提示数", default=0)
    duration_seconds = models.IntegerField("耗时(秒)", null=True, blank=True)
    error_message = models.TextField("失败原因", default="", blank=True)
    ## 原始返回整存: 上游契约变更时可离线重解析, 不用重跑巡检 (重跑要几分钟)
    raw_result = models.JSONField("原始结果", default=dict, blank=True)
    ## CUSTOM-MODIFIED: 路 2 新增 index_skips @ 2026-10-29 @ mavis
    ## 关联: docs/changelogs/2026-10-29_raccoonx-phase1-implementation.md §7.1
    ## 设计偏差: 设计要求"排除原因落库, 详情页可追溯", 但被排除的 SQL **不会**产生
    ## index_advice 行 → 排除原因无处可存。故在 task 上挂 JSON 存"已跳过的候选 + 原因"。
    index_skips = models.JSONField(
        "已跳过的索引候选", default=list, blank=True,
        help_text="[{sql, reason, schema, table}] — 被假阳性过滤/列解析失败而未出建议的候选",
    )

    # ===== 元数据 =====
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        related_name="inspect_tasks", verbose_name="创建人",
    )
    ## CUSTOM-MODIFIED: Phase 1.5 新增 source @ 2026-10-29 @ mavis
    ## 关联: docs/changelogs/2026-10-29_sql-inspect-phase15-capability-gap-fill.md
    ## 区分任务来源, 便于列表页展示与"批量/定时"排查。
    ##   manual  = DBA 在页面上点「一键巡检」
    ##   batch   = 按资源组批量体检 (B2)
    ##   schedule= 定时巡检自动触发 (B1)
    source = models.CharField(
        "来源", max_length=16, default="manual",
        choices=(
            ("manual", "手动"),
            ("batch", "批量"),
            ("schedule", "定时"),
        ),
    )
    created_at = models.DateTimeField("创建时间", auto_now_add=True)
    finished_at = models.DateTimeField("完成时间", null=True, blank=True)

    class Meta:
        db_table = "ext_inspect_task"
        verbose_name = "巡检任务"
        verbose_name_plural = verbose_name
        indexes = [
            models.Index(fields=["instance", "db_name", "-created_at"],
                         name="idx_inspect_task_inst"),
            models.Index(fields=["status", "-created_at"],
                         name="idx_inspect_task_status"),
            models.Index(fields=["-created_at"], name="idx_inspect_task_created"),
        ]

    def __str__(self):
        return f"巡检#{self.id} {self.instance.instance_name} [{self.status}]"

    @property
    def is_terminal(self) -> bool:
        """是否终态。"""
        return self.status in ("success", "failed", "cancelled")


class InspectFinding(models.Model):
    """巡检风险条目 (一条 finding = 一个可复制的问题)。

    ## CUSTOM-MODIFIED: 路 2 字段映射重写 @ 2026-10-29 @ mavis
    ## 关联: docs/changelogs/2026-10-29_raccoonx-phase1-implementation.md §4
    ## 实测真值 (v2 原假设全错):
        title        ← col1
        level        ← col2  (中英文混用, 归一成四档)
        description  ← col3
        suggested_sql← fix_sql
        extra        ← col4 (建议) + col5 (负责人)
        category     ← Archery 侧自归类 (RaccoonX 不给)
    """

    id = models.AutoField(primary_key=True)
    task = models.ForeignKey(
        InspectTask, on_delete=models.CASCADE,
        related_name="findings", verbose_name="巡检任务",
    )
    level = models.CharField(
        "级别", max_length=8, choices=LEVEL_CHOICES, default="low",
    )
    category = models.CharField("类别", max_length=64, default="", blank=True)
    title = models.CharField("标题", max_length=256, default="", blank=True)
    description = models.TextField("详情", default="", blank=True)
    ## 建议 SQL: 决策 C 后这是**唯一落地通道**, 字段必须能装下完整 DDL
    suggested_sql = models.TextField("建议 SQL", default="", blank=True)
    ## 受影响对象: 如 "hly_accesscard.accesscard_black_detail.create_time"
    affected_object = models.CharField(
        "受影响对象", max_length=256, default="", blank=True,
    )
    affected_rows = models.BigIntegerField("影响行数", null=True, blank=True)
    extra = models.JSONField("原始字段", default=dict, blank=True)

    class Meta:
        db_table = "ext_inspect_finding"
        verbose_name = "巡检风险条目"
        verbose_name_plural = verbose_name
        indexes = [
            models.Index(fields=["task", "level"], name="idx_inspect_finding_task"),
            models.Index(fields=["category"], name="idx_inspect_finding_cat"),
        ]

    def __str__(self):
        return f"#{self.id} [{self.level}] {self.title[:40]}"


class InspectIndexAdvice(models.Model):
    """Archery 侧自算的缺索引建议 (路 2 核心产物)。

    ## CUSTOM-MODIFIED: 路 2 新增表 @ 2026-10-29 @ mavis
    ## 关联设计: docs/designs/2026-10-28_raccoonx-integration-design-v2.md
    ##           §「Phase 1 路线修订（路 2）」§B
    ## 关联 changelog: docs/changelogs/2026-10-29_raccoonx-phase1-implementation.md

    ## ⚠️ 不加唯一约束 (DBA-bug 51 教训)
    同一张表的同一个字段, 可能被多条不同 SQL 命中 → 多条建议合法。
    """

    id = models.AutoField(primary_key=True)
    task = models.ForeignKey(
        InspectTask, on_delete=models.CASCADE,
        related_name="index_advices", verbose_name="巡检任务",
    )
    level = models.CharField(
        "级别", max_length=8, choices=LEVEL_CHOICES, default="medium",
    )
    ## 受影响对象: "db.table.column"
    affected_object = models.CharField("受影响对象", max_length=256)
    affected_table = models.CharField("表", max_length=128, db_index=True)
    affected_column = models.CharField("字段", max_length=128, db_index=True)
    affected_schema = models.CharField("库", max_length=128, default="", blank=True)
    ## 建议 DDL —— 决策 C 后的唯一落地通道
    suggested_sql = models.TextField("建议建索引 DDL")
    ## 证据: 命中的 SQL 摘要 / 扫描行数 / 返回行数 / 过滤率
    evidence_sql = models.TextField("命中 SQL", default="", blank=True)
    rows_examined = models.BigIntegerField("扫描行数", null=True, blank=True)
    rows_sent = models.BigIntegerField("返回行数", null=True, blank=True)
    filter_ratio = models.FloatField("过滤率", null=True, blank=True)
    exec_count = models.BigIntegerField("执行次数", null=True, blank=True)
    ## 现有索引情况 (说明为什么缺)
    existing_indexes = models.JSONField("现有索引", default=list, blank=True)
    extra = models.JSONField("原始字段", default=dict, blank=True)
    created_at = models.DateTimeField("创建时间", auto_now_add=True)

    class Meta:
        db_table = "ext_inspect_index_advice"
        verbose_name = "索引建议"
        verbose_name_plural = verbose_name
        indexes = [
            models.Index(fields=["task", "level"], name="idx_inspect_advice_task"),
            models.Index(fields=["affected_table"], name="idx_inspect_advice_tbl"),
        ]

    def __str__(self):
        return f"#{self.id} {self.affected_object}"


class InspectSchedule(models.Model):
    """定时巡检配置 (Phase 2)。"""

    id = models.AutoField(primary_key=True)
    name = models.CharField("名称", max_length=128)
    instances = models.ManyToManyField(
        "sql.Instance", verbose_name="实例", blank=True,
    )
    db_names = models.CharField(
        "数据库(逗号分隔, 空=全部)", max_length=1024, default="", blank=True,
    )
    cron_expression = models.CharField("cron 表达式", max_length=64, default="0 3 * * *")
    notify_high_risk = models.BooleanField("高风险通知", default=True)
    notify_daily_report = models.BooleanField("日报通知", default=True)
    enabled = models.BooleanField("启用", default=True)
    last_run_at = models.DateTimeField("最近执行", null=True, blank=True)
    last_run_task = models.ForeignKey(
        InspectTask, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="scheduled_runs", verbose_name="最近任务",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        related_name="inspect_schedules", verbose_name="创建人",
    )
    created_at = models.DateTimeField("创建时间", auto_now_add=True)

    ## CUSTOM-MODIFIED: Phase 1.5 新增 q_schedule_name @ 2026-10-29 @ mavis
    ## 关联: docs/changelogs/2026-10-29_sql-inspect-phase15-capability-gap-fill.md
    ## 对应的 django-q2 Schedule.name (约定 "sql_inspect_<本表 id>")。
    ## 存下来是为了改配置时能**先删后建** (django-q2 的 Schedule 没法原地改 cron),
    ## 以及排查"配置改了但没生效"时能直接对着看。
    q_schedule_name = models.CharField(
        "django-q2 任务名", max_length=128, default="", blank=True,
    )

    class Meta:
        db_table = "ext_inspect_schedule"
        verbose_name = "定时巡检"
        verbose_name_plural = verbose_name

    def __str__(self):
        return f"定时巡检#{self.id} {self.name}"


class InspectMetric(models.Model):
    """一次指标采集的快照 (趋势分析的数据源)。

    ## CUSTOM-MODIFIED: Phase 2 新增 @ 2026-10-29 @ mavis
    ## 关联 changelog: docs/changelogs/2026-10-29_sql-inspect-phase2-metric-trend-baseline.md
    ## 关联: docs/plans/2026-10-29-raccoonx-capability-gap-v2.md §3.1
    ##
    ## 为什么要自建这张表 (实测依据, 不是猜的):
    ##   1. RaccoonX 的 `/api/trend` 数据源 `history.db/snapshots` **恒为 0 行** ——
    ##      它的 `save_snapshot()` 只挂在交互式 Web 巡检路径 (`app.py:1700`),
    ##      而我们走 `/api/v1/inspect` → `run.py::run_mysql()` → `generate_report()`,
    ##      **不经过那个调用点** → API 模式触发的巡检一次快照都不写。
    ##   2. Archery 侧 `InspectTask.raw_result` 里**一个指标都没有** ——
    ##      RaccoonX 的 `/api/v1/inspect` 根本不返回 context。
    ##   3. 所以趋势必须**自建数据通道**: 直连目标实例采集指标, 落这张表。
    ##
    ## ⚠️ 字段口径说明 (别把这些当 OS 层指标):
    ##   本表**不含** OS 的 CPU 使用率 / 内存总量 / 磁盘使用率 ——
    ##   实测 `sys.host_summary` 的字段是
    ##   (host, statements, statement_latency, statement_avg_latency, table_scans,
    ##    file_ios, file_io_latency, current_connections, total_connections,
    ##    unique_users, current_memory, total_memory_allocated)
    ##   属于**数据库视角**的资源摘要。UI 上叫「MySQL 资源水位」, 不叫「服务器健康」。
    ##
    ## ⚠️ 明细表一律不加唯一约束 (DBA-bug 51 教训):
    ##   同一实例同一时刻多次采集是**合法场景**(手动采 + 定时采撞一起)。
    """

    id = models.AutoField(primary_key=True)
    instance = models.ForeignKey(
        "sql.Instance", on_delete=models.CASCADE, verbose_name="实例",
    )
    ## 巡检时采集则挂任务; 独立采集(定时指标采集)为空
    task = models.ForeignKey(
        InspectTask, null=True, blank=True, on_delete=models.CASCADE,
        related_name="metrics", verbose_name="来源巡检任务",
    )
    collected_at = models.DateTimeField("采集时间", auto_now_add=True)

    # ===== 连接数 =====
    threads_connected = models.IntegerField("当前连接数", null=True, blank=True)
    threads_running = models.IntegerField("运行中连接数", null=True, blank=True)
    max_used_connections = models.IntegerField("连接峰值", null=True, blank=True)
    max_connections = models.IntegerField("连接上限", null=True, blank=True)
    connection_usage_pct = models.FloatField("连接使用率%", null=True, blank=True)

    # ===== 累计量 =====
    uptime_seconds = models.BigIntegerField("运行时长(秒)", null=True, blank=True)
    questions = models.BigIntegerField("客户端提问数", null=True, blank=True)
    queries = models.BigIntegerField("执行语句数", null=True, blank=True)
    slow_queries = models.BigIntegerField("慢查询数", null=True, blank=True)
    table_locks_waited = models.BigIntegerField("表锁等待次数", null=True, blank=True)
    statements = models.BigIntegerField("语句执行数", null=True, blank=True)

    # ===== 延迟 / IO =====
    statement_avg_latency = models.FloatField("语句平均延迟(秒)", null=True, blank=True)
    table_scans = models.BigIntegerField("表扫描次数", null=True, blank=True)
    file_ios = models.BigIntegerField("文件IO次数", null=True, blank=True)
    file_io_latency = models.FloatField("文件IO延迟(秒)", null=True, blank=True)

    # ===== 内存 =====
    memory_current_bytes = models.BigIntegerField("当前内存占用(字节)", null=True, blank=True)
    memory_total_allocated = models.BigIntegerField("已分配内存(字节)", null=True, blank=True)
    buffer_pool_size = models.BigIntegerField("缓冲池大小(字节)", null=True, blank=True)
    buffer_pool_used_pct = models.FloatField("缓冲池占用率%", null=True, blank=True)

    # ===== 空间 =====
    db_size_mb = models.FloatField("库大小(MB)", null=True, blank=True)
    table_count = models.IntegerField("表数量", null=True, blank=True)

    # ===== 锁 =====
    lock_waits = models.IntegerField("锁等待数", null=True, blank=True)
    innodb_lock_waits = models.IntegerField("InnoDB锁等待数", null=True, blank=True)

    ## 采集失败的项 —— 降级留痕, 让"这个指标为什么是空的"可追溯
    errors = models.JSONField("采集失败项", default=list, blank=True)
    ## 原始快照 (便于将来补字段时离线重算)
    extra = models.JSONField("原始快照", default=dict, blank=True)

    class Meta:
        db_table = "ext_inspect_metric"
        verbose_name = "巡检指标快照"
        verbose_name_plural = verbose_name
        indexes = [
            models.Index(fields=["instance", "-collected_at"],
                         name="idx_inspect_metric_inst"),
            models.Index(fields=["-collected_at"],
                         name="idx_inspect_metric_time"),
        ]

    def __str__(self):
        return f"指标#{self.id} {self.instance.instance_name} @{self.collected_at:%Y-%m-%d %H:%M}"
