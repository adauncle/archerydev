"""110 prod —— 生成一个真实会话 cookie 落盘, 供真实 HTTP 验证用 (用完 shred)。

跑法:
    cd /dbdata/archery_v114_c9236a0 && cat /tmp/_doris_p2_e5_sess.py \
        | PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell
"""
import os

from django.conf import settings
from django.test import Client

from sql.models import Users

su = Users.objects.filter(is_superuser=True).first()
c = Client()
c.force_login(su)
key = c.cookies.get(settings.SESSION_COOKIE_NAME)
if not key:
    print("!! 没拿到会话 cookie")
    raise SystemExit(2)
with open("/tmp/_doris_p2_e5_sess.txt", "w") as f:
    f.write("%s=%s" % (settings.SESSION_COOKIE_NAME, key.value))
os.chmod("/tmp/_doris_p2_e5_sess.txt", 0o600)
print("会话 cookie 已落盘 (600), cookie 名 = %s" % settings.SESSION_COOKIE_NAME)
