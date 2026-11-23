# -*- coding: utf-8 -*-
"""110 prod 只读 —— group 22 的成员 (新组要照抄) + Users.resource_group 的关系方向。"""
import subprocess
import sys

HOST = "root@172.20.2.110"
ROOT = "/dbdata/archery_v114_c9236a0"

CODE = r'''
from sql.models import ResourceGroup, Users

g22 = ResourceGroup.objects.get(group_id=22)
print("=== group 22 成员 (Users.resource_group M2M 反向) ===")
us = list(Users.objects.filter(resource_group=g22).order_by("id"))
print("  成员 %d 个:" % len(us))
for u in us:
    print("    id=%-4s username=%-20s display=%-14s is_superuser=%s" % (
        u.id, u.username, u.display, u.is_superuser))

print("")
print("=== 哪个组是 audit_auth_groups=3 指向的组 ===")
for g in ResourceGroup.objects.filter(group_id__in=[1, 2, 3, 4]).order_by("group_id"):
    print("  id=%-4s name=%r" % (g.group_id, g.group_name))

print("")
print("=== 其他组的成员数 (看组是不是都挂人) ===")
for g in ResourceGroup.objects.all().order_by("group_id"):
    n = Users.objects.filter(resource_group=g).count()
    print("  id=%-4s %-32s 成员=%d" % (g.group_id, g.group_name, n))
'''

assert "'" not in CODE, "CODE 里不能出现单引号"

remote = "cd %s && echo '%s' | PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell" % (ROOT, CODE)

r = subprocess.run(
    ["ssh", "-o", "StrictHostKeyChecking=no", HOST, remote],
    capture_output=True, timeout=300,
)
sys.stdout.write(r.stdout.decode("utf-8", errors="replace"))
err = r.stderr.decode("utf-8", errors="replace")
if err.strip():
    sys.stderr.write(err[:3000])
print("__RC__=%d" % r.returncode)
