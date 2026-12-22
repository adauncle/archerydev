"""慢查日志分析 —— URLConf。

## CUSTOM-MODIFIED: 2026-12-22 新增 @ mavis
## 关联设计: docs/designs/2026-12-22_slowquery-analysis-export-design.md §5.1
## 关联变更: docs/changelogs/2026-12-22_slowquery-phase1-l1-l2-report.md

在 ``archery/urls.py`` 中按需 include：

    if getattr(settings, "CUSTOM_SLOWQUERY_ANALYZER_ENABLED", False):
        urlpatterns += [
            path("slowquery/analysis/", include(("sql.extensions.slowquery_analyzer.urls", "slowquery_analyzer"))),
        ]

最终 URL：
    POST /slowquery/analysis/start_single/    单条触发分析（需 sql.slowquery_analyze）
    GET  /slowquery/analysis/item/<id>/        取单条完整报告（需 sql.menu_slowquery）

Phase 3 会补：start（批量）/ start_topn / batches / batch / retry / batch_status / export。
"""

from django.urls import path

from . import views

app_name = "slowquery_analyzer"

urlpatterns = [
    path("start_single/", views.start_single, name="start_single"),
    path("item/<int:item_id>/", views.item, name="item"),
]
