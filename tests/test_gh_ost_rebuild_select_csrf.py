# -*- coding: utf-8 -*-
"""碎片回收选表页: 自己种 csrftoken cookie（不靠用户碰巧访问过别的页面）

关联: docs/changelogs/2026-12-16_gh-ost-rebuild-select-csrf-cookie.md

背景:
    选表页的 JS 用 `getCookie('csrftoken')` 当 X-CSRFToken 提交 rebuild/start/,
    但选表页自己**从不种** csrftoken cookie (base.html / rebuild_select.html
    都没有 {% csrf_token %}, 响应头里也没有 Set-Cookie: csrftoken)。

    线上平时能用, 是因为用户基本都从登录页 / SQL 审核页进过站点 —— 那几个页面
    渲染了 {% csrf_token %} -> Django 顺手种下 cookie。

    但「新会话 / 清过 cookie / 直接收藏本页 URL」的用户:
        GET  /gh_ost/rebuild/select/   -> 200
        POST /gh_ost/rebuild/start/    -> 403 "CSRF cookie not set"
    前端只会显示「网络错误: Unexpected token '<'」—— 完全看不出是 CSRF 问题。

修法:
    视图 rebuild_select_page 加 @ensure_csrf_cookie -> 本页自己种 cookie。

覆盖:
    A. GET 选表页 -> 响应带 csrftoken cookie
    B. 用这个 cookie 当 X-CSRFToken 提交 rebuild/start/ -> 不再是 CSRF 403
    C. 没有 cookie 时确实会 403 (证明 A 里的 cookie 是真起作用的)
"""
import pytest

pytestmark = pytest.mark.django_db


def _superuser_client(enforce_csrf_checks=False):
    from django.test import Client
    from sql.models import Users

    su = Users.objects.create_superuser(
        username="rebuild_csrf_admin", password="rebuild_csrf_pwd",
        email="rebuild_csrf@test.local",
    )
    c = Client(enforce_csrf_checks=enforce_csrf_checks)
    c.force_login(su)
    return c


def test_select_page_sets_csrf_cookie():
    """★ GET 选表页 -> 响应里带 csrftoken cookie。"""
    c = _superuser_client()
    resp = c.get("/gh_ost/rebuild/select/")
    assert resp.status_code == 200
    assert "csrftoken" in resp.cookies, (
        "选表页必须自己种 csrftoken, 不能靠用户碰巧访问过别的带 csrf_token 的页面"
    )
    assert resp.cookies["csrftoken"].value


def test_select_page_csrf_cookie_is_accepted_by_start_endpoint():
    """★ 用选表页给的 csrftoken 提交 rebuild/start/ -> 不再是 CSRF 403。"""
    c = _superuser_client(enforce_csrf_checks=True)
    resp = c.get("/gh_ost/rebuild/select/")
    assert "csrftoken" in resp.cookies
    token = resp.cookies["csrftoken"].value

    # 参数是故意瞎填的 —— 这里只关心**不是** 403 (CSRF 拦下来了)
    r2 = c.post(
        "/gh_ost/rebuild/start/",
        data={"instance_id": 999999, "db": "no_such_db", "table": "no_such_table"},
        HTTP_X_CSRFTOKEN=token,
    )
    assert r2.status_code != 403, (
        "带选表页给的 csrftoken 仍被 CSRF 拦下: %s" % r2.status_code
    )


def test_start_endpoint_without_csrf_cookie_is_rejected():
    """★ 反向对照: 没有 csrftoken cookie 时确实会被 CSRF 拦 (403)。

    这条证明上一条的 cookie 是真起作用的, 不是「反正不拦」的假阳性。
    """
    c = _superuser_client(enforce_csrf_checks=True)
    r = c.post(
        "/gh_ost/rebuild/start/",
        data={"instance_id": 999999, "db": "no_such_db", "table": "no_such_table"},
    )
    assert r.status_code == 403, (
        "没有 csrftoken 时应该被 CSRF 拦下, 实际 %s" % r.status_code
    )
