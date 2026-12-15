# -*- coding: utf-8 -*-
"""134 dev 只读探查: 碎片回收 (rebuild) 功能的可跑性。

用法: python scripts/_probe_run.py 134 scripts/_probe_rebuild_ready_134.py 300
"""
import os
import shutil

from django.conf import settings
from sql.models import Instance
from sql.extensions.ddl_gh_ost.services import db as gh_db

print("### CUSTOM_GH_OST_ENABLED = %s" % getattr(settings, "CUSTOM_GH_OST_ENABLED", None))
print("### CUSTOM_GH_OST_REBUILD_ENABLED = %s" % getattr(
    settings, "CUSTOM_GH_OST_REBUILD_ENABLED", None))
print("### gh-ost 二进制: %s" % shutil.which("gh-ost"))
for cand in ("/usr/local/bin/gh-ost", "/usr/bin/gh-ost", "/opt/gh-ost/gh-ost"):
    print("###   %s -> %s" % (cand, os.path.exists(cand)))

print("### ==== 实例 ====")
for i in Instance.objects.filter(db_type="mysql").order_by("id")[:8]:
    print("###   id=%s %s %s:%s db=%r" % (
        i.id, i.instance_name, i.host, i.port, i.db_name))

print("### ==== rebuild/list 端点 (只读, 拉碎片表) ====")
from sql.extensions.ddl_gh_ost import views as gh_views  # noqa: E402
from django.test import RequestFactory  # noqa: E402

try:
    from django.contrib.auth.models import User  # noqa: E402
except Exception:
    User = None

inst = Instance.objects.filter(id=1).first()
if inst:
    try:
        tables = gh_views._collect_fragment_tables(inst)
        print("###   instance 1 可回收表数: %s" % len(tables))
        for t in tables[:5]:
            print("###     %s" % (t,))
    except Exception as exc:
        print("###   拉取失败: %s" % exc)

print("### ==== gh-ost 服务可用性 ====")
try:
    print("###   gh_ost_home = %s" % getattr(gh_db, "GHOST_HOME", "?"))
except Exception as exc:
    print("###   %s" % exc)
