# -*- coding: utf-8 -*-
"""110 prod: 追 /admin/login/ 的 302 去哪 + admin session 行为（只读）。"""
import re

from django.conf import settings
from django.test import Client
from django.urls import resolve, reverse

print("LOGIN_URL =", getattr(settings, "LOGIN_URL", "<未设置>"))
print("reverse('admin:login') =", reverse("admin:login"))
print("reverse('admin:index')  =", reverse("admin:index"))
m = resolve("/admin/login/")
print("resolve('/admin/login/') ->", m.func, "| view_class =", getattr(m.func, "view_class", None))
print("has_permission =", getattr(m.func, "has_permission", None))

c = Client(enforce_csrf_checks=True)
resp = c.get("/admin/login/", HTTP_HOST="127.0.0.1")
print("GET /admin/login/ ->", resp.status_code)
print("  Location =", resp.headers.get("Location"))
print("  body 前 300 ->", resp.content[:300])

print("--- follow redirect ---")
r2 = c.get("/admin/login/", HTTP_HOST="127.0.0.1", follow=True)
print("  status =", r2.status_code, "| redirect_chain =", r2.redirect_chain)
body = r2.content.decode("utf-8", "replace")
print("  含 csrfmiddlewaretoken ->", "csrfmiddlewaretoken" in body)
m2 = re.search(r'name="csrfmiddlewaretoken" value="([^"]*)"', body)
print("  token =", (m2.group(1) if m2 else "")[:20], "| len =", len(m2.group(1)) if m2 else 0)
print("  页面里的 action ->", (re.search(r'<form[^>]*action="([^"]*)"', body) or [None, "?"])[1] if re.search(r'<form[^>]*action="([^"]*)"', body) else "?")

print("--- GET /admin/sql/users/ (匿名) ---")
r3 = c.get("/admin/sql/users/", HTTP_HOST="127.0.0.1")
print("  status =", r3.status_code, "| Location =", r3.headers.get("Location"))
