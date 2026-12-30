"""慢查日志分析 —— URLConf。

## CUSTOM-MODIFIED: 2026-12-22 新增 @ mavis
## 关联设计: docs/designs/2026-12-22_slowquery-analysis-export-design.md §5.1
## 关联变更: docs/changelogs/2026-12-22_slowquery-phase1-l1-l2-report.md
## 关联变更: docs/changelogs/2026-12-23_slowquery-phase3-batch-topn-progress.md

在 ``archery/urls.py`` 中按需 include：

    if getattr(settings, "CUSTOM_SLOWQUERY_ANALYZER_ENABLED", False):
        urlpatterns += [
            path("slowquery/analysis/", include(("sql.extensions.slowquery_analyzer.urls", "slowquery_analyzer"))),
        ]

最终 URL：

    POST /slowquery/analysis/start/              批量触发（需 sql.slowquery_analyze）
    POST /slowquery/analysis/start_topn/         TOP N 触发（需 sql.slowquery_analyze）
    POST /slowquery/analysis/start_single/       单条触发（需 sql.slowquery_analyze）
    GET  /slowquery/analysis/batch_status/<id>/  进度轮询（需 sql.menu_slowquery）
    GET  /slowquery/analysis/batches/            批次列表（需 sql.menu_slowquery）
    GET  /slowquery/analysis/batch/<id>/         批次详情（需 sql.menu_slowquery）
    GET  /slowquery/analysis/progress/<id>/      进度页（需 sql.menu_slowquery）
    POST /slowquery/analysis/retry/<item_id>/    单条重试（需 sql.slowquery_analyze）
    GET  /slowquery/analysis/item/<id>/          取单条完整报告（需 sql.menu_slowquery）
    GET  /slowquery/analysis/export/<batch_id>/<fmt>/  导出整改单（需 sql.slowquery_export）

Phase 4 已补：export。
"""

from django.urls import path

from . import views

app_name = "slowquery_analyzer"

urlpatterns = [
    path("start/", views.start, name="start"),
    path("start_topn/", views.start_topn, name="start_topn"),
    path("start_single/", views.start_single, name="start_single"),
    path("batch_status/<int:batch_id>/", views.batch_status, name="batch_status"),
    path("batches/", views.batches, name="batches"),
    path("batch/<int:batch_id>/", views.batch_detail, name="batch_detail"),
    path("progress/<int:batch_id>/", views.progress_page, name="progress"),
    path("retry/<int:item_id>/", views.retry, name="retry"),
    path("item/<int:item_id>/", views.item, name="item"),
    # ★ CUSTOM-MODIFIED: 2026-12-24 Phase 4 导出 @ mavis
    # 关联变更: docs/changelogs/2026-12-24_slowquery-phase4-export.md
    path("export/<int:batch_id>/<str:fmt>/", views.export, name="export"),
    # ★ CUSTOM-MODIFIED: 2026-12-30 慢日志采集手动触发 @ mavis
    # 关联设计: docs/designs/2026-12-30_slowquery-collect-now-design.md §5
    # 关联变更: docs/changelogs/2026-12-30_slowquery-collect-now.md
    path("collect/preview/", views.collect_preview, name="collect_preview"),
    path("collect/start/", views.collect_start, name="collect_start"),
    path("collect/status/<int:task_id>/", views.collect_status, name="collect_status"),
    path("collect/tasks/", views.collect_tasks, name="collect_tasks"),
]
