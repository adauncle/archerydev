"""重置指定用户的密码。

密码**不写死在文件里**, 从环境变量 NEWPW 读 —— 避免密码进 git 跟踪文件。

用法 (远端):
    NEWPW='实际密码' PWUSER='archery' python manage.py shell < scripts/_reset_user_pw.py

只读校验 + 单次写库, 不触发任何其它副作用。
"""
import os

from django.contrib.auth import get_user_model

NEWPW = os.environ.get("NEWPW")
PWUSER = os.environ.get("PWUSER", "archery")

if not NEWPW:
    raise SystemExit("环境变量 NEWPW 未设置, 拒绝执行")

U = get_user_model()
u = U.objects.filter(username=PWUSER).first()
if not u:
    raise SystemExit("用户不存在: %s" % PWUSER)

same_before = u.check_password(NEWPW)
was_active = u.is_active
was_super = u.is_superuser

u.set_password(NEWPW)
u.save(update_fields=["password"])

u.refresh_from_db()
ok = u.check_password(NEWPW)

print("=" * 60)
print("用户      : %s" % u.username)
print("is_active : %s (重置前 %s)" % (u.is_active, was_active))
print("superuser : %s" % was_super)
print("重置前密码已相同 : %s" % same_before)
print("重置后校验通过   : %s" % ok)
print("hash 前缀          : %s" % u.password[:12])
print("=" * 60)

if not ok:
    raise SystemExit("校验失败, 密码未生效")
