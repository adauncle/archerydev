# -*- coding: utf-8 -*-
"""134 dev: 建一个一次性 E2E 账号 (带碎片回收相关权限), 供浏览器真跑 UI 用。

跑完请用 scripts/_e2e_rebuild_cleanup_134.py 删掉 (账号 + 测试表 + task 行)。

用法: python scripts/_probe_run.py 134 scripts/_e2e_rebuild_user_134.py 300
"""
from django.contrib.auth.models import Permission
from sql.models import Users

UNAME = "e2e_rebuild_user"
PWD = "E2eRebuild!2026"

user, created = Users.objects.get_or_create(
    username=UNAME,
    defaults={"display": "E2E 碎片回收", "email": "e2e@example.com", "is_active": True},
)
user.set_password(PWD)
user.is_active = True
user.is_superuser = True          # 方便一次跑通 (DBA 视角)
user.save()
print("### 账号: %s created=%s superuser=%s" % (UNAME, created, user.is_superuser))

want = [
    "view_ddlghosttask",
    "view_ddlghosttask_rebuild",
    "change_ddlghosttask",
]
got = []
for codename in want:
    perm = Permission.objects.filter(codename=codename).first()
    if perm is None:
        print("### !! 权限不存在: %s" % codename)
        continue
    user.user_permissions.add(perm)
    got.append(codename)
user = Users.objects.get(pk=user.pk)   # 刷新权限缓存
print("### 已授直连权限: %s" % got)
print("### 实测 has_perm: %s" % {
    c: user.has_perm("ddl_gh_ost.%s" % c) for c in want
})
print("### 登录信息: %s / %s" % (UNAME, PWD))
