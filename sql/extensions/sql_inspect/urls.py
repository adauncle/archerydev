"""数据库巡检 URL 路由。

## CUSTOM-MODIFIED: RaccoonX 接入 Archery Phase 1 (路 2) @ 2026-10-29 @ mavis
## 关联设计: docs/designs/2026-10-28_raccoonx-integration-design-v2.md §3.9
## 关联 changelog: docs/changelogs/2026-10-29_raccoonx-phase1-implementation.md

Phase 1 页面:
- /task_list/                      — task_list
- /detail/<int:task_id>/           — task_detail

AJAX 端点:
- /api/start/                              — api_start       (POST, add perm)
- /api/task_status/<int:task_id>/         — api_task_status (GET, view perm)
- /api/copy_sql/<int:task_id>/<int:fid>/  — api_copy_sql    (GET, view perm)
- /api/copy_advice_sql/<int:task_id>/<int:aid>/ — api_copy_advice_sql
- /api/cancel/<int:task_id>/              — api_cancel      (POST, change perm)
- /api/rerun/<int:task_id>/               — api_rerun       (POST, add perm)
"""

from django.urls import path

from . import views

app_name = "sql_inspect"

urlpatterns = [
    # Phase 1 页面
    path("task_list/", views.task_list, name="task_list"),
    path("detail/<int:task_id>/", views.task_detail, name="task_detail"),

    # AJAX 端点
    path("api/start/", views.api_start, name="api_start"),
    path("api/task_status/<int:task_id>/", views.api_task_status, name="api_task_status"),
    path("api/copy_sql/<int:task_id>/<int:finding_id>/",
         views.api_copy_sql, name="api_copy_sql"),
    path("api/copy_advice_sql/<int:task_id>/<int:advice_id>/",
         views.api_copy_advice_sql, name="api_copy_advice_sql"),
    path("api/cancel/<int:task_id>/", views.api_cancel, name="api_cancel"),
    path("api/rerun/<int:task_id>/", views.api_rerun, name="api_rerun"),
]
