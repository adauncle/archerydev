# -*- coding: utf-8 -*-
"""上线批次 —— **测试专用** URLConf。

## CUSTOM-MODIFIED: 2026-12-25 新增 @ mavis
## 关联变更: docs/changelogs/2026-12-25_workflow-exec-order-phase1.md

为什么需要它:
    ``archery/urls.py`` 里 release_batch 的 include 由 ``CUSTOM_RELEASE_BATCH_ENABLED``
    控制（默认 off ⇒ 110 prod 保持现状）。而 **urlpatterns 是在导入时建好的** ——
    单测里改设置来不及生效（settings 早已导入），路由表也不会重建。

    ⇒ 单测用这个 URLConf: 复用真实的 ``archery.urls``（admin / sql / ddl_sync 等全在）,
      再把 release_batch 的路由**无条件**挂上去。

真实路由（``archery/urls.py`` 里那段 include）由 **134 dev 端到端真跑**验证 ——
单测验证不了"导入期建表"这件事。
"""

from django.urls import include, path

from archery import urls as real_urls

urlpatterns = list(real_urls.urlpatterns) + [
    path(
        "release_batch/",
        include(
            ("sql.extensions.release_batch.urls", "release_batch"),
            namespace="release_batch",
        ),
    ),
]
