"""数据库巡检 —— admin 后台。

## CUSTOM-MODIFIED: RaccoonX 接入 Archery Phase 1 (路 2) @ 2026-10-29 @ mavis
## 关联设计: docs/designs/2026-10-28_raccoonx-integration-design-v2.md §3.10
## 关联 changelog: docs/changelogs/2026-10-29_raccoonx-phase1-implementation.md

4 个 perm 全靠 Django admin 自动注册 (0 业务代码):
    view_inspecttask / add_inspecttask / change_inspecttask / delete_inspecttask
"""

from django.contrib import admin
from django.utils.html import format_html

from .models import (
    InspectFinding,
    InspectIndexAdvice,
    InspectSchedule,
    InspectTask,
)

STATUS_COLORS = {
    "queued": "#E6A23C",
    "running": "#409EFF",
    "success": "#67C23A",
    "failed": "#F56C6C",
    "cancelled": "#909399",
}

LEVEL_COLORS = {
    "high": "#F56C6C",
    "medium": "#E6A23C",
    "low": "#909399",
    "info": "#409EFF",
}


def _badge(text, color):
    return format_html(
        '<span style="background:{};color:#fff;padding:2px 8px;'
        'border-radius:4px;font-size:12px;">{}</span>',
        color, text,
    )


@admin.register(InspectTask)
class InspectTaskAdmin(admin.ModelAdmin):
    list_display = ("id", "instance", "db_name", "status_badge", "health_score",
                    "risk_summary", "created_by", "created_at", "finished_at")
    list_filter = ("status", "instance", "created_at")
    search_fields = ("id", "db_name", "raccoonx_task_id", "inspector_token",
                     "created_by__display")
    raw_id_fields = ("instance", "created_by")
    readonly_fields = ("raccoonx_task_id", "inspector_token", "status",
                       "health_score", "risk_high", "risk_medium", "risk_low",
                       "risk_info", "duration_seconds", "raw_result",
                       "index_skips", "error_message", "created_at", "finished_at")
    date_hierarchy = "created_at"
    ordering = ("-id",)

    def status_badge(self, obj):
        color = STATUS_COLORS.get(obj.status, "#909399")
        return _badge(obj.get_status_display(), color)
    status_badge.short_description = "状态"

    def risk_summary(self, obj):
        parts = []
        if obj.risk_high:
            parts.append("%d高" % obj.risk_high)
        if obj.risk_medium:
            parts.append("%d中" % obj.risk_medium)
        if obj.risk_low:
            parts.append("%d低" % obj.risk_low)
        return "/".join(parts) if parts else "-"
    risk_summary.short_description = "风险"


@admin.register(InspectFinding)
class InspectFindingAdmin(admin.ModelAdmin):
    list_display = ("id", "task", "level_badge", "category", "title",
                    "affected_object")
    list_filter = ("level", "category")
    search_fields = ("title", "description", "affected_object", "suggested_sql")
    raw_id_fields = ("task",)

    def level_badge(self, obj):
        color = LEVEL_COLORS.get(obj.level, "#909399")
        return _badge(obj.get_level_display(), color)
    level_badge.short_description = "级别"


@admin.register(InspectIndexAdvice)
class InspectIndexAdviceAdmin(admin.ModelAdmin):
    list_display = ("id", "task", "level", "affected_object", "rows_examined",
                    "exec_count", "created_at")
    list_filter = ("level", "affected_table")
    search_fields = ("affected_object", "suggested_sql", "evidence_sql")
    raw_id_fields = ("task",)


@admin.register(InspectSchedule)
class InspectScheduleAdmin(admin.ModelAdmin):
    list_display = ("id", "name", "cron_expression", "enabled", "last_run_at",
                    "created_by")
    list_filter = ("enabled",)
    filter_horizontal = ("instances",)
    raw_id_fields = ("created_by", "last_run_task")
