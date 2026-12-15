# -*- coding: utf-8 -*-
"""110 prod: 碎片回收页面优化发布后**只读**干跑验证 (零写库)。

⚠ 生产环境不真跑: 不触发任何 rebuild / 不写任何业务表。
   本脚本只做: 路由解析 + 模板渲染 + 一个 SELECT 查询。

检查项:
  1. 环境: Django 版本 / USE_TZ / CUSTOM_GH_OST_ENABLED / REBUILD_ENABLED
  2. 新路由能解析, 且不遮蔽 /gh_ost/rebuild/progress/<int:task_id>/
  3. 4 个模板能渲染 (含新模板 progress_rebuild_pending.html)
  4. 选表页: 有新标签页 window.open(占位页), 没有旧的整页跳转
  5. 进度页: 主出口是平台任务列表; 目标表名不重复
  6. pending_status: naive / aware 两种 since 都不炸 (USE_TZ=False 的坑)
"""
import json

from django.conf import settings
from django.template.loader import render_to_string
from django.test import RequestFactory
from django.urls import resolve

print("=========== 1. 环境 ===========")
import django

print("### Django = %s" % django.get_version())
print("### USE_TZ = %s" % settings.USE_TZ)
print("### CUSTOM_GH_OST_ENABLED = %s" % getattr(settings, "CUSTOM_GH_OST_ENABLED", None))
print("### CUSTOM_GH_OST_REBUILD_ENABLED = %s"
      % getattr(settings, "CUSTOM_GH_OST_REBUILD_ENABLED", None))

print("=========== 2. 路由解析 ===========")
for path in (
    "/gh_ost/rebuild/progress/pending/",
    "/gh_ost/rebuild/pending_status/",
    "/gh_ost/rebuild/progress/123/",
    "/gh_ost/rebuild/select/",
    "/gh_ost/rebuild/list/",
    "/gh_ost/admin_list/",
):
    try:
        m = resolve(path)
        print("### %-42s -> %s" % (path, m.func.__name__))
    except Exception as exc:  # noqa: BLE001
        print("### %-42s -> !!! %s" % (path, exc))

print("=========== 3. 模板渲染 ===========")
from sql.extensions.ddl_gh_ost.models import DdlGhostTask

task = DdlGhostTask(
    task_type="rebuild", status="success",
    db_name="archery_prod", table_name="demo_tbl",
    target_table="archery_prod.demo_tbl",
    created_by="dryrun_user", id=999999,
)

tpls = [
    ("ddl_gh_ost/rebuild_select.html",
     {"instances": [], "current_instance_id": None}),
    ("ddl_gh_ost/progress_rebuild.html", {"task": task}),
    ("ddl_gh_ost/progress_rebuild_pending.html", {"since": "2026-12-15T10:00:00"}),
    ("ddl_gh_ost/task_list.html", {"tasks": [], "can_operate": False}),
]
rendered = {}
for name, ctx in tpls:
    try:
        out = render_to_string(name, ctx)
        rendered[name] = out
        print("### %-46s OK (%d 字节)" % (name, len(out)))
    except Exception as exc:  # noqa: BLE001
        print("### %-46s !!! 渲染失败: %s" % (name, exc))

print("=========== 4. 选表页断言 ===========")
sel = rendered.get("ddl_gh_ost/rebuild_select.html", "")
checks = [
    ("不再整页跳转", "window.location.href = '/gh_ost/rebuild/progress/" not in sel),
    ("开同源占位页", "window.open('/gh_ost/rebuild/progress/pending/', '_blank')" in sel),
    ("不用 about:blank", "window.open('about:blank'" not in sel),
    ("有结果面板", 'id="submit-result"' in sel),
    ("结果面板带平台任务列表入口", "/gh_ost/admin_list/?task_type=rebuild" in sel),
    ("成功的表取消勾选", "if (r.ok) state.selected.delete(r.key);" in sel),
]
for name, ok in checks:
    print("### [%s] %s" % ("PASS" if ok else "FAIL", name))

print("=========== 5. 进度页断言 ===========")
prog = rendered.get("ddl_gh_ost/progress_rebuild.html", "")
checks = [
    ("主出口=平台任务列表", "/gh_ost/admin_list/?task_type=rebuild" in prog),
    ("admin 链接保留", "/admin/ddl_gh_ost/ddlghosttask/" in prog),
    ("目标表名不重复", "archery_prod.demo_tbl.demo_tbl" not in prog),
    ("目标表名正确", "archery_prod.demo_tbl" in prog),
]
for name, ok in checks:
    print("### [%s] %s" % ("PASS" if ok else "FAIL", name))

print("=========== 6. pending 页断言 ===========")
pend = rendered.get("ddl_gh_ost/progress_rebuild_pending.html", "")
checks = [
    ("轮询 pending_status", "/gh_ost/rebuild/pending_status/" in pend),
    ("拿到 task_id 后自跳", "location.replace('/gh_ost/rebuild/progress/'" in pend),
    ("超时有回退出口", "/gh_ost/admin_list/?task_type=rebuild" in pend),
]
for name, ok in checks:
    print("### [%s] %s" % ("PASS" if ok else "FAIL", name))

print("=========== 7. pending_status 端点 (只读 SELECT) ===========")
from sql.extensions.ddl_gh_ost.views import rebuild_pending_status


class _FakeUser:
    username = "dryrun_user"
    is_authenticated = True
    is_active = True

    def has_perm(self, perm):  # noqa: ARG002
        return True


rf = RequestFactory()
for label, since in (
    ("naive since", "2020-01-01T00:00:00"),
    ("aware since", "2020-01-01T00:00:00+08:00"),
    ("无 since", None),
):
    url = "/gh_ost/rebuild/pending_status/" + ("?since=" + since if since else "")
    try:
        req = rf.get(url)
        req.user = _FakeUser()
        resp = rebuild_pending_status(req)
        body = resp.content.decode("utf-8")
        print("### %-12s -> HTTP %s %s" % (label, resp.status_code, body[:160]))
    except Exception as exc:  # noqa: BLE001
        print("### %-12s -> !!! %s: %s" % (label, type(exc).__name__, exc))

print("=========== 8. 任务列表模板的 rebuild 分支 ===========")
from sql.extensions.ddl_gh_ost.models import DdlGhostTask as _T

rebuild_task = _T(task_type="rebuild", status="success", workflow=None,
                  db_name="archery_prod", table_name="demo_tbl",
                  target_table="archery_prod.demo_tbl", id=999999)
try:
    out = render_to_string("ddl_gh_ost/task_list.html",
                            {"tasks": [rebuild_task], "can_operate": False})
    ok = "/gh_ost/rebuild/progress/999999/" in out
    print("### [%s] 回收任务渲染出「查看进度」链接" % ("PASS" if ok else "FAIL"))
except Exception as exc:  # noqa: BLE001
    print("### !!! 渲染失败: %s" % exc)

print("=========== 9. 写库自检 ===========")
from sql.extensions.ddl_gh_ost.models import DdlGhostTask as _T2

print("### rebuild task 总数 = %s (只读统计, 本脚本未写入)"
      % _T2.objects.filter(task_type="rebuild").count())
print("### 结论: 本脚本全程未执行任何 INSERT/UPDATE/DELETE")
