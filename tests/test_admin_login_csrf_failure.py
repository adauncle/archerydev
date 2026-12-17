# -*- coding: utf-8 -*-
"""Django admin 登录页: 重复提交导致的 403「CSRF token from POST incorrect」

关联: docs/changelogs/2026-12-17_admin-login-csrf-duplicate-submit.md

背景（110 prod 日志实测, 2026-12-17 09:01:59 ~ 09:02:00）:
    09:01:59  POST /admin/login/?next=/admin/sql/users/  302   <- 登录成功
    09:02:00  POST /admin/login/?next=/admin/sql/users/  403   <- 同一表单第二次提交
    09:02:00  GET  /admin/sql/users/                    200   <- 目标页其实已经能打开

根因: django.contrib.auth.login() 内部调 rotate_token(), 登录成功后把全站共享的
    csrftoken cookie 换掉 => 同一个表单再提交一次, 表单里的旧 token 与 cookie 里的
    新 secret 对不上 => Django 判 "CSRF token from POST incorrect"。

修法: 自定义 CSRF_FAILURE_VIEW, 只接管 /admin/login/ 这一条路径:
    分支① 已认证且 is_staff(= 重复提交, 登录其实已成功) => 302 跳回 next
    分支② 其余 /admin/login/ 场景                     => 说明页 + 「重新登录」按钮
    分支③ 其它路径                                    => Django 默认行为, 一字不变

覆盖:
    A. ★ 重复提交: 第一次 302 成功, 第二次（旧 token）改后应 302 跳回 next, 而不是 403
    B. ★ A/B 对照: 同样的重复提交, 用 Django 默认 CSRF_FAILURE_VIEW 时确实是 403
    C. next 是外部地址时不做开放重定向
    D. 真正的 token 过期(非 staff) -> 说明页 + 重新登录入口
    E. 其它路径的 CSRF 失败行为不变(仍是 Django 默认的 403)
"""
import re

import pytest
from django.test import Client, override_settings

pytestmark = pytest.mark.django_db

ADMIN_USER = "admin_csrf_staff"
ADMIN_PWD = "admin_csrf_pwd"
PLAIN_USER = "admin_csrf_plain"
PLAIN_PWD = "plain_pwd"
NEXT_URL = "/admin/sql/users/"


def _make_users():
    """一个 staff 账号 + 一个普通账号。

    生产现场就是这个组合：Archery 会话是普通账号（Django admin 不放行，
    跳它的登录页），但在 admin 登录页里输入的是 staff 账号的凭据。
    """
    from sql.models import Users

    staff = Users.objects.create_user(
        username=ADMIN_USER,
        password=ADMIN_PWD,
        email="admin_csrf@test.local",
        is_staff=True,
        is_superuser=True,
    )
    plain = Users.objects.create_user(
        username=PLAIN_USER,
        password=PLAIN_PWD,
        email="plain_csrf@test.local",
    )
    return staff, plain


def _csrf_token_from(html):
    m = re.search(r'name="csrfmiddlewaretoken" value="([^"]*)"', html)
    assert m, "页面里没找到 csrfmiddlewaretoken"
    return m.group(1)


def _admin_login_page_client(plain_user):
    """已登录(非 staff)的 client + admin 登录页上的 csrf token。"""
    c = Client(enforce_csrf_checks=True)
    c.force_login(plain_user)
    resp = c.get("/admin/login/?next=%s" % NEXT_URL, HTTP_HOST="127.0.0.1")
    assert resp.status_code == 200, (
        "admin 登录页应渲染出来, 实际 %s" % resp.status_code
    )
    return c, _csrf_token_from(resp.content.decode("utf-8", "replace"))


def _duplicate_submit(client, token, next_url=NEXT_URL):
    """模拟: 登录表单被提交两次。

    第一次 -> admin 登录成功, django 的 rotate_token() 把 csrftoken cookie 换掉
    第二次 -> 继续用旧 token 提交 (浏览器里就是这个状态)
    """
    url = "/admin/login/?next=%s" % next_url
    data = {
        "username": ADMIN_USER,
        "password": ADMIN_PWD,
        "csrfmiddlewaretoken": token,
        "next": next_url,
    }
    first = client.post(url, data=data, HTTP_HOST="127.0.0.1")
    second = client.post(url, data=data, HTTP_HOST="127.0.0.1")
    return first, second


# ---------------------------------------------------------------- A / B


def test_duplicate_submit_redirects_to_next_instead_of_403():
    """★ 重复提交 -> 第二次不再 403, 直接 302 跳回 next 目标页。"""
    staff, plain = _make_users()
    c, token = _admin_login_page_client(plain)

    first, second = _duplicate_submit(c, token)

    assert first.status_code == 302, "第一次提交应登录成功, 实际 %s" % first.status_code
    assert second.status_code == 302, (
        "重复提交应被识别为『登录已成功』并跳回目标页, 实际 %s" % second.status_code
    )
    assert second.headers.get("Location") == NEXT_URL, (
        "应跳回 next 目标页, 实际 %s" % second.headers.get("Location")
    )
    assert staff.is_staff


def test_duplicate_submit_is_403_with_django_default_failure_view():
    """★ A/B 对照: 用 Django 默认 CSRF_FAILURE_VIEW 时, 同样的重复提交确实是 403。

    这条证明上一条不是因为『本来就不拦』, 而是本次修复真的把 403 消掉了。
    """
    staff, plain = _make_users()
    with override_settings(CSRF_FAILURE_VIEW="django.views.csrf.csrf_failure"):
        c, token = _admin_login_page_client(plain)
        first, second = _duplicate_submit(c, token)

    assert first.status_code == 302
    assert second.status_code == 403, (
        "对照组: Django 默认行为下重复提交就是 403, 实际 %s" % second.status_code
    )
    body = second.content.decode("utf-8", "replace")
    assert "CSRF" in body, "对照组应返回 Django 的 CSRF 失败页"


def test_duplicate_submit_failure_page_has_no_csrf_error_text():
    """★ 修复后不再出现 Django 的 CSRF 失败页。"""
    staff, plain = _make_users()
    c, token = _admin_login_page_client(plain)
    _, second = _duplicate_submit(c, token)

    body = second.content.decode("utf-8", "replace")
    assert "CSRF token from POST incorrect" not in body
    assert "禁止访问" not in body


# ---------------------------------------------------------------- C


def test_next_to_external_host_is_not_used_for_redirect():
    """★ next 是外部地址时不能被拿来跳转（开放重定向防护）。"""
    staff, plain = _make_users()
    c, token = _admin_login_page_client(plain)

    evil = "http://evil.example.com/steal"
    first, second = _duplicate_submit(c, token, next_url=evil)

    assert first.status_code == 302
    assert second.status_code == 302
    loc = second.headers.get("Location", "")
    assert "evil.example.com" not in loc, "不允许跳到外部站点, 实际 %s" % loc


# ---------------------------------------------------------------- D


def test_expired_token_shows_explain_page_with_relogin_entry():
    """★ 真正的 token 过期 -> 说明页 + 「重新登录」入口, 不再是看不懂的 403。"""
    staff, plain = _make_users()
    c, token = _admin_login_page_client(plain)

    # 用一个**坏的** token 提交 -> CSRF 失败, 且当前不是 staff -> 走分支②
    bad = c.post(
        "/admin/login/?next=%s" % NEXT_URL,
        data={
            "username": ADMIN_USER,
            "password": ADMIN_PWD,
            "csrfmiddlewaretoken": token + "x",  # 故意改坏
            "next": NEXT_URL,
        },
        HTTP_HOST="127.0.0.1",
    )
    assert bad.status_code == 403
    body = bad.content.decode("utf-8", "replace")
    assert "登录表单已失效" in body, "应给出明确的失效说明"
    assert "/admin/login/?next=" in body, "应提供重新登录的入口"


# ---------------------------------------------------------------- E


def test_other_path_csrf_failure_keeps_django_default_behaviour():
    """★ 其它路径的 CSRF 失败行为不变 —— 仍是 Django 默认的 403。"""
    staff, plain = _make_users()
    c = Client(enforce_csrf_checks=True)
    c.force_login(plain)

    resp = c.post("/authenticate/", data={"username": "x", "password": "y"},
                  HTTP_HOST="127.0.0.1")
    assert resp.status_code == 403, (
        "非 admin 路径的 CSRF 失败应保持 Django 默认 403, 实际 %s" % resp.status_code
    )
    body = resp.content.decode("utf-8", "replace")
    assert "登录表单已失效" not in body, "非 admin 路径不应出现 admin 的提示页"


def test_csrf_failure_view_setting_is_wired():
    """★ settings 里确实接管了 CSRF_FAILURE_VIEW。"""
    from django.conf import settings

    assert settings.CSRF_FAILURE_VIEW == "common.views.csrf_failure"
