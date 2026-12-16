"""gh-ost 集成 — URLConf。

## CUSTOM-MODIFIED: v0.4.5-alpha 加 rebuild 路由 @ 2026-08-06 @ mavis
关联设计: docs/designs/2026-08-05_gh-ost-product-design.html v0.4.5 §5

在 ``archery/urls.py`` 中按需 include：

    if getattr(settings, "CUSTOM_GH_OST_ENABLED", False):
        urlpatterns += [
            path("gh_ost/", include(("sql.extensions.ddl_gh_ost.urls", "ddl_gh_ost"))),
        ]

最终 URL：
    POST /gh_ost/precheck/<id>/         跑预检（需登录）
    POST /gh_ost/enable/<id>/           启用 gh-ost + 写 task
    POST /gh_ost/start/<id>/            启动（alpha 标 running）
    POST /gh_ost/cancel/<id>/           取消
    GET  /gh_ost/status/<id>/           进度查询
    GET  /gh_ost/progress/<id>/         进度面板页（Django template）

v0.4.5-alpha 新增（碎片回收）：
    GET  /gh_ost/rebuild/list/                       列可重建表（DBA 选表用）
    POST /gh_ost/rebuild/start/                      触发 rebuild task
    GET  /gh_ost/rebuild/status/<task_id>/           rebuild 进度查询
    GET  /gh_ost/rebuild/progress/<task_id>/         rebuild 进度面板（Django template）
"""

from django.urls import path

from . import views

app_name = "ddl_gh_ost"

urlpatterns = [
    path("precheck/<int:workflow_id>/", views.precheck, name="precheck"),
    path("enable/<int:workflow_id>/", views.enable, name="enable"),
    path("start/<int:workflow_id>/", views.start, name="start"),
    path("cancel/<int:workflow_id>/", views.cancel, name="cancel"),
    path("retry/<int:workflow_id>/", views.retry, name="retry"),
    path("rollback/<int:workflow_id>/", views.rollback, name="rollback"),
    path("status/<int:workflow_id>/", views.status, name="status"),
    path("progress/<int:workflow_id>/", views.progress_page, name="progress"),
    # v0.4.5-alpha rebuild 端点
    path("rebuild/list/", views.rebuild_list, name="rebuild_list"),
    path("rebuild/start/", views.rebuild_start, name="rebuild_start"),
    path("rebuild/status/<int:task_id>/", views.rebuild_status, name="rebuild_status"),
    path("rebuild/progress/<int:task_id>/", views.rebuild_progress_page, name="rebuild_progress"),
    ## CUSTOM-MODIFIED: 2026-12-15 加进度页占位页 + 轮询端点 @ mavis
    ## 关联: docs/changelogs/2026-12-15_gh-ost-rebuild-progress-new-tab.md
    ## 业务: 选表页点「开始回收」时 task_id 还没拿到, 先开这个同源占位页 (新标签页),
    ##   占位页自己轮询到新 task 后再跳到真进度页 —— 不依赖 window.open 的返回值,
    ##   在 Electron 内置浏览器这种 window.open 返回 null 的宿主里也能跑通。
    path("rebuild/progress/pending/", views.rebuild_progress_pending, name="rebuild_progress_pending"),
    path("rebuild/pending_status/", views.rebuild_pending_status, name="rebuild_pending_status"),
    ## CUSTOM-MODIFIED: 2026-12-16 批次进度页 + 批量状态端点 @ mavis
    ## 关联: docs/changelogs/2026-12-16_gh-ost-rebuild-batch-progress.md
    ## 业务: 一次勾 N 张表时, 新标签页原来只跟踪**一个** task (批次里最早创建的那个,
    ##   往往是小表几秒就完成) -> 页面上写「100% 成功」, 而其它 task 还在跑
    ##   (生产: 10 张表, #104 221 行已成功, #112 954 万行还在 copying 85%)。
    ##   批次页把整批列出来 + 汇总; batch_status 一次返回 N 个 task 的状态。
    path("rebuild/progress/batch/", views.rebuild_progress_batch, name="rebuild_progress_batch"),
    path("rebuild/batch_status/", views.rebuild_batch_status, name="rebuild_batch_status"),
    # gh-ost 任务管理列表页 (DBA 运维入口) @ 2026-08-12
    path("admin_list/", views.admin_list, name="admin_list"),
    # v0.3.x 字段 diff 检测 @ 2026-08-12
    path("column_diff/", views.column_diff, name="column_diff"),
    # v0.4.5 选表页面 (DBA 主动重建入口) @ 2026-08-25
    path("rebuild/select/", views.rebuild_select_page, name="rebuild_select"),
    ## CUSTOM-MODIFIED: DBA-bug-9.5 加 check_non_alter 端点 @ 2026-09-16 @ mavis
    ## 关联: docs/changelogs/2026-09-16_dba-bug-9-ghost-multi-statement.md
    ## 业务: 前端 SQL 检测时调用, 含 CREATE/INSERT/UPDATE/DELETE → 显示"gh-ost 模式不支持,请拆分"
    path("check_non_alter/", views.check_non_alter, name="check_non_alter"),
]
