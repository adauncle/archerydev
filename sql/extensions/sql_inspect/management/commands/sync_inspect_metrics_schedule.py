"""把定时指标采集同步到 django-q2 调度器。

## CUSTOM-MODIFIED: RaccoonX 接入 Archery Phase 2 @ 2026-10-29 @ mavis
## 关联 changelog: docs/changelogs/2026-10-29_sql-inspect-phase2-metric-trend-baseline.md

用法:
    python manage.py sync_inspect_metrics_schedule            # 启用
    python manage.py sync_inspect_metrics_schedule --disable   # 停用
    python manage.py sync_inspect_metrics_schedule --status    # 只看状态

**什么时候要跑**:
- 部署 Phase 2 后 (django-q2 的 Schedule 存在数据库里, 代码升级不会自动重建)
- 改了采集频率 (环境变量 CUSTOM_SQL_INSPECT_METRICS_CRON) 后

**幂等**: 每次都是"先删后建", 跑两遍结果一样。
"""

from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "同步定时指标采集到 django-q2 调度器 (幂等)"

    def add_arguments(self, parser):
        parser.add_argument(
            "--disable", action="store_true",
            help="停用定时指标采集 (删掉对应的 django-q2 Schedule)",
        )
        parser.add_argument(
            "--status", action="store_true",
            help="只显示当前状态, 不做任何改动",
        )

    def handle(self, *args, **options):
        from sql.extensions.sql_inspect.services.scheduler import (
            describe_metrics_schedule, sync_metrics_schedule,
        )

        if options.get("status"):
            info = describe_metrics_schedule()
            self.stdout.write("=" * 60)
            self.stdout.write("定时指标采集状态")
            self.stdout.write("  已注册: %s" % info["registered"])
            self.stdout.write("  cron   : %s" % info["cron"])
            self.stdout.write("  下次执行: %s" % info["next_run"])
            self.stdout.write("=" * 60)
            return

        ok = sync_metrics_schedule(enabled=not options.get("disable"))
        info = describe_metrics_schedule()
        self.stdout.write("=" * 60)
        self.stdout.write("定时指标采集同步%s" % ("成功" if ok else "失败"))
        self.stdout.write("  已注册: %s" % info["registered"])
        self.stdout.write("  cron   : %s" % info["cron"])
        self.stdout.write("  下次执行: %s" % info["next_run"])
        self.stdout.write("=" * 60)
        if not ok:
            self.stderr.write("同步失败, 请查 qcluster 日志")
