# -*- coding: utf-8 -*-
"""上线批次（ReleaseBatch）—— admin 注册。

## CUSTOM-MODIFIED: 2026-12-25 新增 @ mavis
## 关联变更: docs/changelogs/2026-12-25_workflow-exec-order-phase0.md
"""

from django.contrib import admin

from .models import ReleaseBatch, ReleaseBatchItem, ReleaseBatchLog


@admin.register(ReleaseBatch)
class ReleaseBatchAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "name",
        "group_id",
        "policy",
        "is_aborted",
        "create_time",
        "created_by_display",
    )
    list_filter = ("policy", "is_aborted", "group_id")
    search_fields = ("name", "demand_url", "remark", "created_by_display")
    ordering = ("-create_time",)


@admin.register(ReleaseBatchItem)
class ReleaseBatchItemAdmin(admin.ModelAdmin):
    list_display = ("id", "batch", "seq", "workflow", "bypass", "create_time")
    list_filter = ("bypass", "batch")
    search_fields = ("note", "bypass_reason")
    ordering = ("batch_id", "seq", "id")


@admin.register(ReleaseBatchLog)
class ReleaseBatchLogAdmin(admin.ModelAdmin):
    ## CUSTOM-MODIFIED: 2026-12-29 加 batch_name（批次删后留痕靠它认出批次） @ mavis
    ## 关联: docs/changelogs/2026-12-29_release-batch-delete.md §2.3
    list_display = (
        "id",
        "batch_name",
        "batch",
        "operation_type",
        "before_seq",
        "after_seq",
        "operator_display",
        "create_time",
    )
    list_filter = ("operation_type", "batch")
    search_fields = ("operation_info", "operator_display", "batch_name")
    ordering = ("-create_time",)
