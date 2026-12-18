# -*- coding: utf-8 -*-
"""110 prod 发布后验证 (只读)。

检查第 2 层 (回收后自动 ANALYZE) 在 prod 上真的生效:
  1. 新函数可导入且可调用
  2. 开关 CUSTOM_GH_OST_REBUILD_ANALYZE_AFTER = True
  3. poller 终态收尾里确实调了 refresh_stats_after_rebuild
  4. rebuild_list 视图真实路径 HTTP 200 (第 1 层 stats_expiry 仍生效)
  5. 视图连接上目标库后 stats_expiry 已被置 0 (抓真实 SQL 看)

只读: 只 SELECT + import 检查, 不触发任何回收任务。
"""
import inspect
import json
import os

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "archery.settings")
django.setup()

import pymysql

import sql.extensions.ddl_gh_ost.views as v
from sql.extensions.ddl_gh_ost.services import poller as poller_mod
from sql.extensions.ddl_gh_ost.services.rebuild import refresh_stats_after_rebuild
from sql.models import Users

fails = []


def ok(cond, msg):
    print(("  ✔ " if cond else "  ❌ ") + msg)
    if not cond:
        fails.append(msg)


print("=" * 78)
print("1. 新函数与开关")
print("=" * 78)
ok(callable(refresh_stats_after_rebuild), "refresh_stats_after_rebuild 可导入且可调用")
print("  · 函数签名: %s" % (inspect.signature(refresh_stats_after_rebuild),))
from django.conf import settings
flag = getattr(settings, "CUSTOM_GH_OST_REBUILD_ANALYZE_AFTER", None)
ok(flag is True, "开关 CUSTOM_GH_OST_REBUILD_ANALYZE_AFTER = %r" % flag)

print()
print("=" * 78)
print("2. poller 终态收尾确实调用了它")
print("=" * 78)
src = inspect.getsource(poller_mod._finalize_task)
ok("refresh_stats_after_rebuild" in src, "_finalize_task 里调用了 refresh_stats_after_rebuild")
ok('task_type == "rebuild" and new_status == "success"' in src,
   "调用条件限定在 rebuild + success")
ok("try_advance_queue" in src, "队列推进仍在本函数里 (顺序没被打乱)")

print()
print("=" * 78)
print("3. 视图真实路径 (instance 5)")
print("=" * 78)
captured = []
_orig = pymysql.cursors.Cursor.execute


def _spy(self, q, a=None):
    captured.append(str(q))
    return _orig(self, q, a)


su = Users.objects.filter(is_superuser=True, is_active=True).order_by("id").first()
from django.test import RequestFactory
rf = RequestFactory()
view = v.rebuild_list.__wrapped__.__wrapped__
req = rf.get("/gh_ost/rebuild/list/", {"instance_id": "5", "sort_by": "data_free",
                                       "sort_dir": "desc"})
req.user = su
pymysql.cursors.Cursor.execute = _spy
try:
    resp = view(req)
finally:
    pymysql.cursors.Cursor.execute = _orig
body = json.loads(resp.content.decode("utf-8"))
ok(resp.status_code == 200 and body.get("ok") is True,
   "HTTP %s ok=%s (%d 张)" % (resp.status_code, body.get("ok"), len(body.get("tables") or [])))
ok(any("information_schema_stats_expiry = 0" in q for q in captured),
   "视图连接后把 stats_expiry 置 0 (第 1 层仍在)")
ok(body.get("sort_by") == "data_free" and body.get("sort_dir") == "desc",
   "排序参数回显正常")

print()
print("  · 前 5 张 (碎片率取自实时口径):")
for t in (body.get("tables") or [])[:5]:
    print("    %-42s free=%-10s size=%-10s 碎片率=%s%%" % (
        "%s.%s" % (t.get("db"), t.get("table")), t.get("data_free_mb"),
        t.get("size_mb"), t.get("data_free_pct")))

print()
print("=" * 78)
if fails:
    print("❌ %d 项不通过:" % len(fails))
    for f in fails:
        print("   - %s" % f)
    raise SystemExit(1)
print("✔ 110 prod 发布后验证全部通过")
