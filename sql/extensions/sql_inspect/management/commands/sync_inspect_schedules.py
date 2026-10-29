"""把 InspectSchedule 全量同步到 django-q2 调度器。

## CUSTOM-MODIFIED: RaccoonX 接入 Archery Phase 1.5 (B1) @ 2026-10-29 @ mavis
## 关联 changelog: docs/changelogs/2026-10-29_sql-inspect-phase15-capability-gap-fill.md

用法:
    python manage.py sync_inspect_schedules

**什么时候要跑**:
- 部署新版本后 (django-q2 的 Schedule 存在数据库里, 代码升级不会自动重建)
- 批量改了定时配置后 (正常路径是页面保存时自动同步, 这个命令是兜底 + 体检)

**幂等**: 每次都是"先删后建", 跑两遍结果一样。
"""

from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "把定时巡检配置同步到 django-q2 调度器 (幂等)"

    def handle(self, *args, **options):
        from sql.extensions.sql_inspect.services.scheduler import sync_all_schedules

        stat = sync_all_schedules()
        self.stdout.write("=" * 60)
        self.stdout.write("定时巡检同步完成")
        self.stdout.write("  成功: %s" % stat["ok"])
        self.stdout.write("  失败: %s" % stat["fail"])
        self.stdout.write("  跳过(已停用): %s" % stat["skipped"])
        self.stdout.write("=" * 60)
        if stat["fail"]:
            self.stderr.write("有 %s 条同步失败, 请查 qcluster 日志" % stat["fail"])
