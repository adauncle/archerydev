# -*- coding: utf-8 -*-
"""给碎片回收加「进度页占位页 + 轮询端点」(新标签页打开进度页用)。

## CUSTOM-MODIFIED: 2026-12-15 @ mavis
## 关联: docs/changelogs/2026-12-15_gh-ost-rebuild-progress-new-tab.md

⚠ views.py 是 CRLF 文件 —— 必须**二进制读写**, 文本模式会把 CRLF 变成 LF。
"""
import io
import sys

PATH = "sql/extensions/ddl_gh_ost/views.py"

with io.open(PATH, "rb") as f:
    TEXT = f.read().decode("utf-8")


def crlf(s):
    return s.replace("\n", "\r\n")


PAIRS = []


def rep(old, new):
    PAIRS.append((crlf(old), crlf(new)))


# ---------------------------------------------------------------- 1. 导入
rep(
    """import json
import logging
import re
from typing import List, Optional""",
    """import json
import logging
import re
from datetime import timedelta
from typing import List, Optional""",
)

rep(
    """from django.utils import timezone
from django.views.decorators.clickjacking import xframe_options_exempt""",
    """from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.clickjacking import xframe_options_exempt""",
)

# ---------------------------------------------------------------- 2. 两个新视图
rep(
    '''    task = get_object_or_404(DdlGhostTask, pk=task_id, task_type="rebuild")
    return render(request, "ddl_gh_ost/progress_rebuild.html", {
        "task": task,
    })''',
    '''    task = get_object_or_404(DdlGhostTask, pk=task_id, task_type="rebuild")
    return render(request, "ddl_gh_ost/progress_rebuild.html", {
        "task": task,
    })


# ===========================================================================
# CUSTOM-MODIFIED: 碎片回收进度页的「占位页」+ 轮询端点 @ 2026-12-15 @ mavis
# 关联: docs/changelogs/2026-12-15_gh-ost-rebuild-progress-new-tab.md
#
# 为什么需要这两个端点:
#   选表页点「开始回收」时 task_id 还没拿到, 但 window.open 必须在**用户手势的
#   同步上下文**里调 (异步回调里调会被弹窗拦截器吞掉) -> 只能先开一个占位页。
#   而部分宿主 (Electron 内置浏览器) 的 window.open **返回 null**: 标签页被宿主
#   自己开出来了, 但页面拿不到那个窗口的句柄, 事后改它的 location 改不动
#   (134 dev 浏览器实测: 新标签页停在占位页, 进度页没跳过去)。
#   => 让占位页**自己**轮询找到刚建的 task, 再自己跳到进度页 —— 与宿主无关。
# ===========================================================================


@login_required
@require_GET
def rebuild_progress_pending(request: HttpRequest) -> HttpResponse:
    """碎片回收进度页的**占位页** —— 新标签页先开这个, 找到新 task 后自动跳进度页。

    ## CUSTOM-MODIFIED: 2026-12-15 @ mavis
    ## 关联: docs/changelogs/2026-12-15_gh-ost-rebuild-progress-new-tab.md
    ##
    ## 权限: 需 ``ddl_gh_ost.view_ddlghosttask_rebuild`` (跟 rebuild_select_page 一致)
    """
    if not request.user.has_perm("ddl_gh_ost.view_ddlghosttask_rebuild"):
        raise PermissionDenied(
            "您没有查看 gh-ost 任务进度的权限, 请联系 DBA 在 admin 后台 "
            "/admin/auth/group/ 权限组中分配 'Can view gh-ost 碎片回收'。"
        )
    # 回看 10s: 占位页的渲染可能比 task 创建晚 (浏览器加载延迟), 留足余量,
    # 同时避免把「上一次触发」的旧 task 当成本次。
    since = timezone.now() - timedelta(seconds=10)
    return render(request, "ddl_gh_ost/progress_rebuild_pending.html", {
        "since": since.isoformat(),
    })


@login_required
@require_GET
def rebuild_pending_status(request: HttpRequest) -> JsonResponse:
    """占位页轮询端点 —— 找「刚建的」碎片回收 task。

    ## CUSTOM-MODIFIED: 2026-12-15 @ mavis
    ## 关联: docs/changelogs/2026-12-14_ddl-sync-doris-modify-comment-only.md
    ##
    ## 入参:
    ##     GET /gh_ost/rebuild/pending_status/?since=<ISO8601>
    ##
    ## 返回:
    ##     {"ok": true, "pending": true}                     还没建出 task
    ##     {"ok": true, "pending": false, "task_id": N, ...} 找到了 -> 前端跳转
    """
    if not request.user.has_perm("ddl_gh_ost.view_ddlghosttask_rebuild"):
        return JsonResponse(
            {
                "ok": False,
                "error": (
                    "您没有查看 gh-ost 任务进度的权限, 请联系 DBA 在 admin 后台 "
                    "/admin/auth/group/ 权限组中分配 'Can view gh-ost 碎片回收'。"
                ),
            },
            status=403,
        )
    raw = (request.GET.get("since") or "").strip()
    since = parse_datetime(raw) if raw else None
    if since is None:
        since = timezone.now() - timedelta(seconds=10)
    elif timezone.is_naive(since):
        since = timezone.make_aware(since, timezone.get_current_timezone())

    qs = DdlGhostTask.objects.filter(task_type="rebuild", created_at__gte=since)
    # 优先本人提交的; 本人没有就退回全量 (兼容 created_by 为空的老数据)
    task = (
        qs.filter(created_by=request.user.username).order_by("-id").first()
        or qs.order_by("-id").first()
    )
    if task is None:
        return JsonResponse({"ok": True, "pending": True})
    return JsonResponse({
        "ok": True,
        "pending": False,
        "task_id": task.id,
        "status": task.status,
        "target_table": task.target_table,
    })''',
)

# ---------------------------------------------------------------- 应用
for old, new in PAIRS:
    n = TEXT.count(old)
    if n != 1:
        print("!!! 匹配数不对 (%d): %s" % (n, old.splitlines()[0][:90]))
        sys.exit(1)
    TEXT = TEXT.replace(old, new)

with io.open(PATH, "wb") as f:
    f.write(TEXT.encode("utf-8"))

raw = TEXT.encode("utf-8")
print("OK 写入 %d bytes; CRLF=%d, 裸LF=%d, 替换符=%d" % (
    len(raw), raw.count(b"\r\n"),
    raw.count(b"\n") - raw.count(b"\r\n"),
    raw.count(b"\xef\xbf\xbd"),
))
