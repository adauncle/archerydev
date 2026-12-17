# -*- coding: utf-8 -*-
"""134 dev: 删掉 E2E 用的临时 superuser (用完即删, 不留残留)。"""
from sql.models import Users

USER = "e2e_ui_probe_user"
n = Users.objects.filter(username=USER).delete()
print("deleted=%s" % (n,))
print("E2E_CLEANUP_OK")
