"""Phase 1-E UI 冒烟: 库对配置页 / 详情页 渲染验证 (新增 Doris 字段)。

用法 (134 dev):
    cd /opt/archery/prod && cat /tmp/_doris_p1e_ui.py | PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell
"""
import os
import sys

sys.path.insert(0, os.getcwd())
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "archery.settings")
import django

django.setup()

from django.test import Client
from django.db import transaction
from django.contrib.auth import get_user_model
from django.conf import settings
from sql.models import Instance
from sql.extensions.ddl_sync.models import DdlSyncPair

# Django test client 默认用 testserver 主机名, 生产 ALLOWED_HOSTS 不含它 -> 400
if "testserver" not in settings.ALLOWED_HOSTS:
    settings.ALLOWED_HOSTS = list(settings.ALLOWED_HOSTS) + ["testserver"]

Users = get_user_model()
FAILS = []


def check(name, ok, msg):
    print("  [%s] %-28s %s" % ("PASS" if ok else "FAIL", name, msg))
    if not ok:
        FAILS.append(name)


c = Client()
su = Users.objects.filter(is_superuser=True).first()
if not su:
    print("没有 superuser, 无法做 UI 冒烟")
    sys.exit(0)
c.force_login(su)

print("[UI-1] 库对新建页 (pair_create)")
r = c.get("/ddl_sync/pair/create/")
body = r.content.decode("utf-8", "replace")
check("pair_create-200", r.status_code == 200, "HTTP %s" % r.status_code)
check("pair_create-prefix", "target_table_prefix" in body, "页面含 target_table_prefix 字段")
check("pair_create-suffix", "target_table_suffixes" in body, "页面含 target_table_suffixes 字段")
check("pair_create-label", "Doris 库简称" in body, "页面含「Doris 库简称」标签")

print()
print("[UI-2] 库对详情页 (pair_detail) —— MySQL 目标 (当前真实配置)")
pair = DdlSyncPair.objects.get(pk=1)
r = c.get("/ddl_sync/pair/%s/" % pair.id)
body = r.content.decode("utf-8", "replace")
check("pair_detail-200", r.status_code == 200, "HTTP %s" % r.status_code)
check("pair_detail-mysql-hide", "Doris 表名映射" not in body,
      "MySQL 目标库不显示「Doris 表名映射」行")

print()
print("[UI-3] 库对详情页 —— Doris 目标 (事务内临时切换, 结束回滚)")
try:
    with transaction.atomic():
        sid = transaction.savepoint()
        pair.target_instance = Instance.objects.get(pk=13)
        pair.target_db = "ods"
        pair.target_table_prefix = "accard"
        pair.target_table_suffixes = "df,di"
        pair.save(update_fields=[
            "target_instance", "target_db", "target_table_prefix",
            "target_table_suffixes", "updated_at",
        ])
        r = c.get("/ddl_sync/pair/%s/" % pair.id)
        body = r.content.decode("utf-8", "replace")
        check("pair_detail-doris-200", r.status_code == 200, "HTTP %s" % r.status_code)
        check("pair_detail-doris-row", "Doris 表名映射" in body,
              "Doris 目标库显示「Doris 表名映射」行")
        check("pair_detail-doris-prefix", "accard" in body, "页面显示库简称 accard")
        check("pair_detail-doris-suffix", "df,di" in body, "页面显示后缀候选 df,di")
        transaction.savepoint_rollback(sid)
        print("     [OK] 事务回滚, 库对配置未被改动")
except Exception as exc:
    print("     EXCEPTION:", exc)
    import traceback
    traceback.print_exc()
    FAILS.append("ui3-exception")

print()
print("[UI-4] 库对编辑页 (pair_edit)")
r = c.get("/ddl_sync/pair/%s/edit/" % pair.id)
body = r.content.decode("utf-8", "replace")
check("pair_edit-200", r.status_code == 200, "HTTP %s" % r.status_code)
check("pair_edit-prefix", "target_table_prefix" in body, "编辑页含 target_table_prefix 字段")

print()
print("[UI-5] 终态确认")
pair.refresh_from_db()
check("pair-restored", pair.target_instance_id != 13 and pair.target_table_prefix == "",
      "库对 id=1 已恢复 (target_inst=%s prefix=%r)" % (
          pair.target_instance_id, pair.target_table_prefix))

print()
print("UI 冒烟: %s (%d 项失败)" % ("全部通过" if not FAILS else "有失败", len(FAILS)))
sys.exit(1 if FAILS else 0)
