"""重置密码后的端到端验证: 走 Archery 真实的 AJAX 登录接口 + 确认巡检菜单可见。

关键: Archery 的登录**不是**标准 Django LoginView POST, 而是 AJAX 调 /authenticate/,
由 common/auth.py::authenticate_entry 里 login(request, user) 建立 session。

只读验证(仅在被锁时清零失败计数), 不改业务数据。
"""
import json
import os

from django.test import Client
from django.utils import timezone

from sql.models import Users

PW = os.environ["NEWPW"]
USER = os.environ.get("PWUSER", "archery")

u = Users.objects.filter(username=USER).first()
print("=" * 64)
print("账号状态检查")
print("=" * 64)
print("  failed_login_count    = %s" % u.failed_login_count)
print("  last_login_failed_at  = %s" % u.last_login_failed_at)
print("  last_login            = %s" % u.last_login)
print("  is_active             = %s" % u.is_active)
print("  is_superuser          = %s" % u.is_superuser)

# 锁判定: 失败次数达阈值 且 距上次失败未超锁定时长 → 被锁, 清零解锁
sys_cfg_val = None
try:
    from common.utils.config import SysConfig

    sys_cfg_val = SysConfig().get("lock_cnt_threshold", 5)
except Exception as e:  # pragma: no cover
    print("  (读锁阈值失败: %s)" % e)
lock_count = int(sys_cfg_val or 5)
if u.failed_login_count and u.failed_login_count >= lock_count:
    print("  → 失败次数达阈值, 已清零解锁 (原来 %s 次)" % u.failed_login_count)
    u.failed_login_count = 0
    u.last_login_failed_at = None
    u.save(update_fields=["failed_login_count", "last_login_failed_at"])

c = Client(HTTP_HOST="172.20.2.134")

r = c.post("/authenticate/", {"username": USER, "password": PW})
try:
    payload = json.loads(r.content.decode("utf-8"))
except Exception:
    payload = {"raw": r.content[:200].decode("utf-8", "replace")}

print()
print("=" * 64)
print("POST /authenticate/")
print("=" * 64)
print("  HTTP status = %s" % r.status_code)
print("  返回        = %s" % payload)
print("  session keys= %s" % list(c.session.keys()))
print("  已认证用户  = %s" % (c.session.get("_auth_user_id") or "无"))

if payload.get("status") != 0:
    raise SystemExit("登录未成功, 后续验证终止")

r2 = c.get("/sql_inspect/task_list/", follow=True)
html = r2.content.decode("utf-8", "replace")
print()
print("=" * 64)
print("GET /sql_inspect/task_list/  → status=%s  长度=%d" % (
    r2.status_code, len(html)))
print("=" * 64)
for kw, label in [
    ("一键巡检", "「一键巡检」按钮"),
    ("巡检任务", "页面标题"),
    ("健康分", "表头列"),
    ("重跑", "重跑按钮"),
    ("sqlins-badge", "状态徽章"),
]:
    print("  含 %-14s : %s" % (label, kw in html))

r3 = c.get("/")
h3 = r3.content.decode("utf-8", "replace")
print()
print("GET /  → status=%s  侧边栏含「数据库巡检」: %s" % (
    r3.status_code, "数据库巡检" in h3))
print("侧边栏含「巡检任务」: %s" % ("巡检任务" in h3))
