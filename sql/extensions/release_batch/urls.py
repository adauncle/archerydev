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

    GET  /release_batch/list/                    批次列表（只读）
    GET  /release_batch/detail/<batch_id>/        批次看板
    POST /release_batch/create/                  新建批次
    POST /release_batch/create_with_items/       新建批次并加入工单（Phase 5）
    POST /release_batch/<batch_id>/member/add/   加入工单
    POST /release_batch/<batch_id>/member/add_batch/  批量加入工单（Phase 5）
    POST /release_batch/<batch_id>/member/remove/ 移除工单
    POST /release_batch/<batch_id>/reorder/      调整顺序
    POST /release_batch/<batch_id>/bypass/       插队豁免 / 撤销插队
    POST /release_batch/<batch_id>/abort/        中止批次
    POST /release_batch/<batch_id>/policy/       变更卡点强度
    POST /release_batch/<batch_id>/delete/       删除批次（Phase 7）
"""

from django.urls import path

from . import views

app_name = "release_batch"

urlpatterns = [
    path("list/", views.list_view, name="list"),
    path("detail/<int:batch_id>/", views.detail_view, name="detail"),
    path("create/", views.create_batch, name="create"),
    ## CUSTOM-MODIFIED: 2026-12-28 Phase 2 写端点 @ mavis
    ## 关联: docs/changelogs/2026-12-28_workflow-exec-order-phase2.md §2.3
    path("<int:batch_id>/member/add/", views.add_member, name="member_add"),
    ## CUSTOM-MODIFIED: 2026-12-28 Phase 5 批量加入 @ mavis
    ## 关联: docs/changelogs/2026-12-28_workflow-exec-order-phase5.md §5
    path(
        "<int:batch_id>/member/add_batch/",
        views.add_members,
        name="member_add_batch",
    ),
    path("create_with_items/", views.create_with_items, name="create_with_items"),
    path(
        "<int:batch_id>/member/remove/",
        views.remove_member,
        name="member_remove",
    ),
    path("<int:batch_id>/reorder/", views.reorder, name="reorder"),
    path("<int:batch_id>/bypass/", views.bypass, name="bypass"),
    path("<int:batch_id>/abort/", views.abort, name="abort"),
    path("<int:batch_id>/policy/", views.policy, name="policy"),
    ## CUSTOM-MODIFIED: 2026-12-29 Phase 7 删除批次 @ mavis
    ## 关联: docs/changelogs/2026-12-29_release-batch-delete.md §3
    path("<int:batch_id>/delete/", views.delete, name="delete"),
]
