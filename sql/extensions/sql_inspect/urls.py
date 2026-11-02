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

Phase 1.5 端点:
- /schedule/                              — schedule_list   (定时巡检配置页)
- /api/schedule_save/                     — api_schedule_save   (POST, add perm)
- /api/schedule_delete/                   — api_schedule_delete (POST, add perm)
- /api/schedule_toggle/                   — api_schedule_toggle (POST, add perm)
- /api/batch_start/                       — api_batch_start     (POST, add perm)
- /api/download_report/<int:task_id>/     — api_download_report (GET, view perm)

Phase 2 端点:
- /trend/                                  — trend            (趋势分析页, view perm)
- /baseline/                               — baseline_list    (基线配置页, view perm)
- /query_config/                           — query_config     (巡检项配置页, view perm)
- /api/collect_metrics/                    — api_collect_metrics (POST, add perm)
- /api/baseline_update/                    — api_baseline_update (POST, add perm + DBA)
- /api/query_chapters/                     — api_query_chapters  (GET, view perm)
- /api/query_items/                        — api_query_items     (GET, view perm)
- /api/query_toggle/                       — api_query_toggle    (POST, add perm + DBA)
"""

from django.urls import path

from . import views

app_name = "sql_inspect"

urlpatterns = [
    # Phase 1 页面
    path("task_list/", views.task_list, name="task_list"),
    path("detail/<int:task_id>/", views.task_detail, name="task_detail"),

    # Phase 1.5 页面
    path("schedule/", views.schedule_list, name="schedule_list"),

    # AJAX 端点
    path("api/start/", views.api_start, name="api_start"),
    path("api/task_status/<int:task_id>/", views.api_task_status, name="api_task_status"),
    path("api/copy_sql/<int:task_id>/<int:finding_id>/",
         views.api_copy_sql, name="api_copy_sql"),
    path("api/copy_advice_sql/<int:task_id>/<int:advice_id>/",
         views.api_copy_advice_sql, name="api_copy_advice_sql"),
    path("api/cancel/<int:task_id>/", views.api_cancel, name="api_cancel"),
    path("api/rerun/<int:task_id>/", views.api_rerun, name="api_rerun"),

    # Phase 1.5 AJAX 端点
    path("api/schedule_save/", views.api_schedule_save, name="api_schedule_save"),
    path("api/schedule_delete/", views.api_schedule_delete, name="api_schedule_delete"),
    path("api/schedule_toggle/", views.api_schedule_toggle, name="api_schedule_toggle"),
    path("api/batch_start/", views.api_batch_start, name="api_batch_start"),
    path("api/download_report/<int:task_id>/",
         views.api_download_report, name="api_download_report"),

    # Phase 2 页面
    path("trend/", views.trend, name="trend"),
    path("baseline/", views.baseline_list, name="baseline_list"),
    path("query_config/", views.query_config, name="query_config"),

    # Phase 2 AJAX 端点
    path("api/collect_metrics/", views.api_collect_metrics, name="api_collect_metrics"),
    path("api/baseline_update/", views.api_baseline_update, name="api_baseline_update"),
    path("api/baseline_import/", views.api_baseline_import, name="api_baseline_import"),
    path("api/query_chapters/", views.api_query_chapters, name="api_query_chapters"),
    path("api/query_items/", views.api_query_items, name="api_query_items"),
    path("api/query_toggle/", views.api_query_toggle, name="api_query_toggle"),
]
