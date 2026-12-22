"""对照实验: 上游 ddl_sync 的同款 perm 守卫是否也把事务搞坏?

如果同样坏 → 是项目既有行为(403 错误页渲染链), 不是本次改动引入的。
"""
import pytest
from django.test import Client
from django.urls import reverse

from sql.models import Users

pytestmark = pytest.mark.django_db


def test_upstream_ddl_sync_403_same_behaviour():
    u = Users.objects.create_user(username="probe_rd", password="pwd",
                                  email="probe@test.local")
    c = Client()
    c.force_login(u)
    try:
        r = c.get(reverse("ddl_sync:pair_list"))
        print("UPSTREAM ddl_sync 403 结果: status=%s" % r.status_code)
    except Exception as exc:
        print("UPSTREAM ddl_sync 403 抛异常: %s: %s"
              % (type(exc).__name__, exc))
        raise
