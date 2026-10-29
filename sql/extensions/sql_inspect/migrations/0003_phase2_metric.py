"""Phase 2 · 指标快照表 (趋势分析的数据源)。

## CUSTOM-MODIFIED: RaccoonX 接入 Archery Phase 2 @ 2026-10-29 @ mavis
## 关联 changelog: docs/changelogs/2026-10-29_sql-inspect-phase2-metric-trend-baseline.md
## 关联: docs/plans/2026-10-29-raccoonx-capability-gap-v2.md §3.1

为什么这张表必须自建 (实测依据):
- RaccoonX 的 `/api/trend` 数据源 `history.db/snapshots` **恒为 0 行**
  (它的 save_snapshot 只挂在交互式 Web 巡检路径, API 模式触发的巡检不写快照)
- Archery 侧 `InspectTask.raw_result` 里**一个指标都没有**
  (RaccoonX 的 `/api/v1/inspect` 不返回 context)

⚠️ 不加任何唯一约束 (DBA-bug 51 教训):
   同一实例同一时刻多次采集是合法场景 (手动采 + 定时采撞一起)。
"""

from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("sql_inspect", "0002_phase15_schedule_and_source"),
    ]

    operations = [
        migrations.CreateModel(
            name="InspectMetric",
            fields=[
                ("id", models.AutoField(primary_key=True, serialize=False)),
                ("collected_at", models.DateTimeField(auto_now_add=True, verbose_name="采集时间")),
                ("threads_connected", models.IntegerField(blank=True, null=True, verbose_name="当前连接数")),
                ("threads_running", models.IntegerField(blank=True, null=True, verbose_name="运行中连接数")),
                ("max_used_connections", models.IntegerField(blank=True, null=True, verbose_name="连接峰值")),
                ("max_connections", models.IntegerField(blank=True, null=True, verbose_name="连接上限")),
                ("connection_usage_pct", models.FloatField(blank=True, null=True, verbose_name="连接使用率%")),
                ("uptime_seconds", models.BigIntegerField(blank=True, null=True, verbose_name="运行时长(秒)")),
                ("questions", models.BigIntegerField(blank=True, null=True, verbose_name="客户端提问数")),
                ("queries", models.BigIntegerField(blank=True, null=True, verbose_name="执行语句数")),
                ("slow_queries", models.BigIntegerField(blank=True, null=True, verbose_name="慢查询数")),
                ("table_locks_waited", models.BigIntegerField(blank=True, null=True, verbose_name="表锁等待次数")),
                ("statements", models.BigIntegerField(blank=True, null=True, verbose_name="语句执行数")),
                ("statement_avg_latency", models.FloatField(blank=True, null=True, verbose_name="语句平均延迟(秒)")),
                ("table_scans", models.BigIntegerField(blank=True, null=True, verbose_name="表扫描次数")),
                ("file_ios", models.BigIntegerField(blank=True, null=True, verbose_name="文件IO次数")),
                ("file_io_latency", models.FloatField(blank=True, null=True, verbose_name="文件IO延迟(秒)")),
                ("memory_current_bytes", models.BigIntegerField(blank=True, null=True, verbose_name="当前内存占用(字节)")),
                ("memory_total_allocated", models.BigIntegerField(blank=True, null=True, verbose_name="已分配内存(字节)")),
                ("buffer_pool_size", models.BigIntegerField(blank=True, null=True, verbose_name="缓冲池大小(字节)")),
                ("buffer_pool_used_pct", models.FloatField(blank=True, null=True, verbose_name="缓冲池占用率%")),
                ("db_size_mb", models.FloatField(blank=True, null=True, verbose_name="库大小(MB)")),
                ("table_count", models.IntegerField(blank=True, null=True, verbose_name="表数量")),
                ("lock_waits", models.IntegerField(blank=True, null=True, verbose_name="锁等待数")),
                ("innodb_lock_waits", models.IntegerField(blank=True, null=True, verbose_name="InnoDB锁等待数")),
                ("errors", models.JSONField(blank=True, default=list, verbose_name="采集失败项")),
                ("extra", models.JSONField(blank=True, default=dict, verbose_name="原始快照")),
                (
                    "instance",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        to="sql.instance",
                        verbose_name="实例",
                    ),
                ),
                (
                    "task",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="metrics",
                        to="sql_inspect.inspecttask",
                        verbose_name="来源巡检任务",
                    ),
                ),
            ],
            options={
                "verbose_name": "巡检指标快照",
                "verbose_name_plural": "巡检指标快照",
                "db_table": "ext_inspect_metric",
                "indexes": [
                    models.Index(fields=["instance", "-collected_at"], name="idx_inspect_metric_inst"),
                    models.Index(fields=["-collected_at"], name="idx_inspect_metric_time"),
                ],
            },
        ),
    ]
