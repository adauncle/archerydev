# -*- coding: utf-8 -*-
"""上线批次 —— URLConf。

## CUSTOM-MODIFIED: 2026-12-25 新增 @ mavis
## 关联设计: docs/designs/2026-12-18_workflow-exec-order-design.md §6
## 关联变更: docs/changelogs/2026-12-25_workflow-exec-order-phase1.md

在 ``archery/urls.py`` 中按需 include：

    if getattr(settings, "CUSTOM_RELEASE_BATCH_ENABLED", False):
        urlpatterns += [
            path("release_batch/", include(("sql.extensions.release_batch.urls", "release_batch"), namespace="release_batch")),
        ]

最终 URL：

    GET  /release_batch/list/                批次列表（只读）
    GET  /release_batch/detail/<batch_id>/    批次看板（只读）
    POST /release_batch/create/              新建批次

Phase 2 会再加：加成员 / 移除成员 / 调序 / 插队 / 中止批次。
"""

from django.urls import path

from . import views

app_name = "release_batch"

urlpatterns = [
    path("list/", views.list_view, name="list"),
    path("detail/<int:batch_id>/", views.detail_view, name="detail"),
    path("create/", views.create_batch, name="create"),
]
