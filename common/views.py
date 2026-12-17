# -*- coding: UTF-8 -*-
"""
@author: hhyo
@license: Apache Licence
@file: views.py
@time: 2019/12/21
"""

from django.shortcuts import render

__author__ = "hhyo"

from django.http import (
    HttpResponseBadRequest,
    HttpResponseForbidden,
    HttpResponseNotFound,
    HttpResponseRedirect,
    HttpResponseServerError,
)
from django.urls import reverse
from django.template.loader import get_template
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.csrf import requires_csrf_token
from urllib.parse import quote

__author__ = "hhyo"

# Django admin 的登录路径（以及它的 next 目标）
ADMIN_LOGIN_PATH = "/admin/login/"


@requires_csrf_token
def bad_request(request, exception, template_name="errors/400.html"):
    return HttpResponseBadRequest(render(request, template_name))


@requires_csrf_token
def permission_denied(request, exception, template_name="errors/403.html"):
    return HttpResponseForbidden(render(request, template_name))


@requires_csrf_token
def page_not_found(request, exception, template_name="errors/404.html"):
    return HttpResponseNotFound(render(request, template_name))


@requires_csrf_token
def server_error(request, template_name="errors/500.html"):
    return HttpResponseServerError(render(request, template_name))


def _safe_next_url(request):
    """取 next 目标并做同源校验，避免开放重定向。"""
    next_url = request.POST.get("next") or request.GET.get("next") or ""
    if next_url and url_has_allowed_host_and_scheme(
        next_url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return next_url
    return reverse("admin:index")


def csrf_failure(request, reason=""):
    """CSRF 校验失败的处理。

    Django 默认对所有 CSRF 失败返回 403 页面。这里只接管 Django admin 的登录表单：

    - 已认证且 is_staff：Django admin 的登录其实已经成功过一次（同一个表单被重复提交，
      第二次撞上 ``auth.login()`` 里的 ``rotate_token()``，token 被换掉）⇒ 直接跳回目标页，
      不给用户看 403。
    - 其余情况：给一个说明白原因 + 「重新登录」按钮的页面。

    其它路径一律沿用 Django 默认行为，不做任何改变。
    """
    # 其它路径 => Django 默认行为，一字不变
    if not request.path.startswith(ADMIN_LOGIN_PATH):
        from django.views.csrf import csrf_failure as django_csrf_failure

        return django_csrf_failure(request, reason=reason)

    # 分支①：登录已经成功过（重复提交）=> 跳回目标页，用户无感
    if request.user.is_authenticated and request.user.is_staff:
        return HttpResponseRedirect(_safe_next_url(request))

    # 分支②：真正的 token 过期 => 给出可操作的提示页（重新登录一次即可）
    #
    # 用普通 Context 渲染（不走 RequestContext），因此**不触发上下文处理器**
    # （global_info 会去查 Config 表）—— 错误页不该依赖数据库。
    next_url = _safe_next_url(request)
    login_url = "/admin/login/?next=%s" % quote(next_url, safe="")
    template = get_template("errors/csrf_expired.html")
    return HttpResponseForbidden(
        template.render({"login_url": login_url, "next_url": next_url})
    )
