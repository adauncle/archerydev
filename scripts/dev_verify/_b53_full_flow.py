# -*- coding: utf-8 -*-
"""DBA-bug 53: 134 dev 端到端闭环 —— 审批通过 -> 异步导出真跑 -> 文件落地。

前置: 已在 phase=new 的 A/B 里建好一条落在「正确资源组」的导出工单
      (SqlExportWorkflow.group_id=41, 审批流 = b53 研发组长组 -> b53 副总组)

跑法:
    cd /opt/archery/prod && PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell < /tmp/_b53_full_flow.py
"""
import io
import json
import logging
import http.cookiejar
import os
import time
import urllib.parse
import urllib.request

logging.disable(logging.CRITICAL)

from django.test import Client

from sql.models import SqlExportWorkflow, Users, WorkflowAudit

BASE = "http://127.0.0.1:9003"
OUT = io.open("/tmp/_b53_full_out.txt", "w", encoding="utf-8")


def w(s=""):
    OUT.write(str(s) + "\n")
    print(s)


def _anon_csrf_cookie():
    """借一个匿名 GET /login/ 的 csrftoken cookie。

    ⚠️ 已登录状态下访问 /login/ 会 302 重定向, 拿不到 token;
       审批人 (b53_lead) 又没有 sql.sqlexport_submit 权限, 进不去带 csrf 的提交页
       -> 只能从匿名 /login/ 借 token (项目既有成熟做法, 见 scripts/dev_verify/_dd_http_check.py)。
    """
    anon_jar = http.cookiejar.CookieJar()
    anon_opener = urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(anon_jar))
    try:
        anon_opener.open(urllib.request.Request(BASE + "/login/"), timeout=60).read()
    except Exception:
        pass
    for ck in list(anon_jar):
        if ck.name == "csrftoken":
            return ck
    return None


def session_for(username):
    u = Users.objects.get(username=username)
    c = Client()
    c.force_login(u)
    key = c.cookies["sessionid"].value
    jar = http.cookiejar.CookieJar()
    jar.set_cookie(http.cookiejar.Cookie(
        version=0, name="sessionid", value=key, port=None, port_specified=False,
        domain="127.0.0.1", domain_specified=False, domain_initial_dot=False,
        path="/", path_specified=True, secure=False, expires=None, discard=True,
        comment=None, comment_url=None, rest={}, rfc2109=False,
    ))
    ck = _anon_csrf_cookie()
    if ck is not None:
        jar.set_cookie(ck)
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    return opener, jar


def csrf_of(jar):
    for ck in jar:
        if ck.name == "csrftoken":
            return ck.value
    return ""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """不跟随重定向 —— 否则 302 会被跟到详情页, 审批人没详情页权限 -> 403 被误判成失败"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def post(opener, jar, path, data):
    req = urllib.request.Request(
        BASE + path,
        data=urllib.parse.urlencode(data).encode(),
        headers={"X-CSRFToken": csrf_of(jar), "X-Requested-With": "XMLHttpRequest",
                 "Referer": BASE + path},
    )
    nr = urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(jar), NoRedirect())
    try:
        with nr.open(req, timeout=120) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


# ---------------------------------------------------------------- 找工单
wf = SqlExportWorkflow.objects.filter(title__startswith="b53 ").order_by("-id").first()
if not wf:
    raise SystemExit("没有 b53 工单, 先跑 phase=new 的 A/B")
aud = WorkflowAudit.objects.filter(workflow_id=wf.id).first()

w("=" * 78)
w("工单 #%s  %s" % (wf.id, wf.title))
w("  资源组 group_id=%s (%s)" % (wf.group_id, wf.group_name))
w("  审批流 audit_auth_groups=%s  current_audit=%s" % (
    wf.audit_auth_groups, aud.current_audit if aud else None))
w("  状态 status=%s (0待审核/1审核中/2审批通过/5导出完成/6导出失败)" % wf.status)
w("=" * 78)
w()

# ---------------------------------------------------------------- 两级审批
# 第一级: b53 研发组长组 (id=28) -> 第二级: b53 副总组 (id=29)
for username, remark in (("b53_lead", "b53 研发组长审批通过"), ("b53_vice", "b53 副总审批通过")):
    opener, jar = session_for(username)
    st, body = post(opener, jar, "/sqlexport_passed/",
                    {"workflow_id": wf.id, "audit_remark": remark})
    wf.refresh_from_db()
    aud.refresh_from_db()
    w("[审批] %s -> HTTP %s  (csrf=%s)" % (username, st, "yes" if csrf_of(jar) else "NO"))
    w("   工单 status=%s  current_audit=%s  next_audit=%s" % (
        wf.status, aud.current_audit, aud.next_audit))
    if st not in (200, 302):
        w("   响应: %s" % body[:400])
        break
w()

# ---------------------------------------------------------------- 等异步导出
w("等待 qcluster 执行异步导出 (最多 180 秒) ...")
deadline = time.time() + 180
last = None
while time.time() < deadline:
    wf.refresh_from_db()
    if wf.status != last:
        last = wf.status
        w("   status -> %s" % wf.status)
    if wf.status in (5, 6):
        break
    time.sleep(3)

wf.refresh_from_db()
w()
w("=" * 78)
w("导出结果")
w("=" * 78)
w("  status      = %s  (5=导出完成 / 6=导出失败)" % wf.status)
w("  row_count   = %s" % wf.row_count)
w("  file_size   = %s" % wf.file_size)
w("  file_path   = %s" % wf.file_path)
w("  error_msg   = %s" % (wf.error_msg or "-"))
if wf.file_path and os.path.exists(wf.file_path):
    w("  ✅ 文件真实存在, 大小=%d bytes" % os.path.getsize(wf.file_path))
    import zipfile
    try:
        with zipfile.ZipFile(wf.file_path) as z:
            w("  zip 内含: %s" % z.namelist())
            for n in z.namelist():
                w("  ---- %s ----" % n)
                w(z.read(n).decode("utf-8", "replace")[:400])
    except Exception as e:
        w("  zip 读取失败: %s" % e)
else:
    w("  ❌ 文件不存在")
w()
w("审计日志:")
from sql.models import WorkflowLog
for lg in WorkflowLog.objects.filter(audit_id=aud.audit_id).order_by("id"):
    w("   [%s] %s | %s" % (lg.operation_type, lg.operator, lg.operation_info))

OUT.close()
print("B53 FULL FLOW DONE")
