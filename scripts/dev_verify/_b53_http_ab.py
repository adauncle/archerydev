# -*- coding: utf-8 -*-
"""DBA-bug 53: 134 dev 真实 HTTP A/B 对照 (改前 vs 改后)。

跑法 (134 dev):
    cd /opt/archery/prod && B53_PHASE=old PYTHONIOENCODING=utf-8 \
        venv/bin/python manage.py shell < /tmp/_b53_http_ab.py

阶段:
    old —— 服务器上跑的是 HEAD (修复前) 的 sql/views.py
    new —— 服务器上跑的是修复后的 sql/views.py

对照点:
    提交人 b53_sub 明确指定 group_id=41 (b53 prod core for etc 本地查询,
    审批流 = b53 研发组长组 -> b53 副总组)
    - 改前: 后端忽略 group_id, 按 group_id 升序取第一个配了 type=4 的组
            -> 落到 39 (b53 prod 业务部) -> 审批流走成「b53 大数据组」= 生产症状
    - 改后: 落到 41 -> 审批流 = 研发组长组 -> 副总组 (正确)
"""
import io
import json
import logging
import http.cookiejar
import os
import urllib.parse
import urllib.request

logging.disable(logging.CRITICAL)

from django.test import Client

from sql.models import (
    Instance,
    SqlExportWorkflow,
    Users,
    WorkflowAudit,
    WorkflowAuditDetail,
    WorkflowLog,
)

PHASE = os.environ.get("B53_PHASE", "new")
INST_NAME = "b53 ETC-本地查询"
# 资源组 id 按名字动态查 (重建现场后 id 会变, 写死会踩空)
from sql.models import ResourceGroup


def gid(name):
    g = ResourceGroup.objects.get(group_name=name)
    return g.group_id


GOOD_GROUP_ID = gid("b53 prod core for etc 本地查询")   # 名字最匹配 -> 应该是它
WRONG_GROUP_ID = gid("b53 prod 业务部")                 # group_id 最小 -> 老逻辑会选它
NOFLOW_GROUP_ID = gid("b53 prod 无审流组")              # 没配 type=4 -> 不在候选里
SQL_TEXT = "SELECT id, instance_name FROM sql_instance LIMIT 3"
DB_NAME = "archery_prod"

OUT = io.open("/tmp/_b53_ab_out.txt", "w", encoding="utf-8")


def w(s=""):
    OUT.write(str(s) + "\n")
    print(s)


# ---------------------------------------------------------------- 现场自检
inst = Instance.objects.get(instance_name=INST_NAME)
w("=" * 78)
w("phase = %s   (B53_PHASE)" % PHASE)
with io.open("/opt/archery/prod/sql/views.py", encoding="utf-8") as f:
    deployed = f.read()
has_new = "resolve_export_group(" in deployed
w("远端 sql/views.py 含 resolve_export_group : %s  -> %s" % (
    has_new,
    "新代码 (已修复)" if has_new else "老代码 (修复前, HEAD)",
))
w("实例 %s (id=%s)" % (INST_NAME, inst.id))
w("候选资源组 (按 group_id):")
for g in inst.resource_group.filter(is_deleted=0).order_by("group_id"):
    w("   id=%-3s %s" % (g.group_id, g.group_name))
w("=" * 78)
w()

# ---------------------------------------------------------------- HTTP 会话
BASE = "http://127.0.0.1:9003"
u_sub = Users.objects.get(username="b53_sub")
c = Client()
c.force_login(u_sub)
key = c.cookies["sessionid"].value

jar = http.cookiejar.CookieJar()
jar.set_cookie(http.cookiejar.Cookie(
    version=0, name="sessionid", value=key, port=None, port_specified=False,
    domain="127.0.0.1", domain_specified=False, domain_initial_dot=False,
    path="/", path_specified=True, secure=False, expires=None, discard=True,
    comment=None, comment_url=None, rest={}, rfc2109=False,
))
opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))


def _csrf():
    for ck in jar:
        if ck.name == "csrftoken":
            return ck.value
    return ""


def get(path):
    req = urllib.request.Request(BASE + path)
    try:
        with opener.open(req, timeout=60) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def post(path, data):
    req = urllib.request.Request(
        BASE + path,
        data=urllib.parse.urlencode(data).encode(),
        headers={"X-CSRFToken": _csrf(), "X-Requested-With": "XMLHttpRequest",
                 "Referer": BASE + path},
    )
    try:
        with opener.open(req, timeout=120) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


# 先 GET 一次带 csrf 的页面拿 csrftoken cookie
st, _ = get("/sqlexportsubmit_v0/")
w("[准备] GET /sqlexportsubmit_v0/  http=%s  csrftoken=%s" % (st, "yes" if _csrf() else "NO"))
w()


def cleanup_workflows():
    """把本次造的工单清掉 (每次 A/B 都从干净状态开始)"""
    n = 0
    for wf in SqlExportWorkflow.objects.filter(title__startswith="b53 "):
        for a in WorkflowAudit.objects.filter(workflow_id=wf.id):
            WorkflowAuditDetail.objects.filter(audit_id=a.audit_id).delete()
            WorkflowLog.objects.filter(audit_id=a.audit_id).delete()
            a.delete()
        wf.delete()
        n += 1
    return n


def submit(label, group_id):
    """提交一条导出工单, 返回 (http状态, 响应json, 落库结果dict)"""
    data = {
        "title": "b53 %s" % label,
        "instance_name": INST_NAME,
        "db_name": DB_NAME,
        "sql_content": SQL_TEXT,
        "export_format": "csv",
        "max_rows": "100",
    }
    if group_id is not None:
        data["group_id"] = str(group_id)

    st, body = post("/sqlexportsubmit_create/", data)
    w("-" * 78)
    w("[提交] %s   group_id=%s" % (label, group_id))
    w("  HTTP %s" % st)
    try:
        j = json.loads(body)
    except Exception:
        w("  非 JSON 响应: %s" % body[:400])
        return st, None, None
    w("  status = %s" % j.get("status"))
    w("  msg    = %s" % str(j.get("msg"))[:300])
    data_out = j.get("data") or {}
    w("  data   = %s" % {k: str(v)[:80] for k, v in data_out.items()})

    res = None
    wid = data_out.get("workflow_id")
    if wid:
        wf = SqlExportWorkflow.objects.get(id=wid)
        aud = WorkflowAudit.objects.filter(workflow_id=wf.id).first()
        res = {
            "workflow_id": wf.id,
            "group_id": wf.group_id,
            "group_name": wf.group_name,
            "audit_auth_groups": wf.audit_auth_groups,
            "current_audit": aud.current_audit if aud else None,
            "audit_flow_ids": aud.audit_auth_groups if aud else None,
            "status": wf.status,
        }
        w("  --- 落库结果 ---")
        w("  SqlExportWorkflow.group_id       = %s  (%s)" % (wf.group_id, wf.group_name))
        w("  SqlExportWorkflow.audit_auth_groups = %s" % wf.audit_auth_groups)
        w("  WorkflowAudit.current_audit      = %s" % (aud.current_audit if aud else None))
        w("  WorkflowAudit.audit_auth_groups   = %s" % (aud.audit_auth_groups if aud else None))
        w("  提交人想用 group_id=%s -> 实际落到 group_id=%s  %s" % (
            group_id, wf.group_id,
            "✅ 一致" if str(group_id) == str(wf.group_id) else "❌ 不一致 (送错组)",
        ))
    return st, j, res


# ================================================================ A/B 主流程
cleanup_workflows()

if PHASE == "new":
    # ---------- 新代码才有这个 API ----------
    st, body = get("/sqlexportsubmit_groups/?instance_name=%s"
                   % urllib.parse.quote(INST_NAME))
    w("[候选 API] GET /sqlexportsubmit_groups/  HTTP %s" % st)
    try:
        j = json.loads(body)
        w("  status=%s  实例=%s" % (j.get("status"), (j.get("data") or {}).get("instance_name")))
        for cd in (j.get("data") or {}).get("candidates") or []:
            w("    - group_id=%-3s %-38s 审批流=%s" % (
                cd["group_id"], cd["group_name"], cd["audit_flow"]))
    except Exception:
        w("  响应: %s" % body[:300])
    w()

# ---------- 场景 1: 明确指定正确的组 ----------
submit("指定正确组 group_id=%d" % GOOD_GROUP_ID, GOOD_GROUP_ID)

# ---------- 场景 2: 明确指定一个【没配审批流】的组 (越权尝试) ----------
submit("越权尝试 group_id=%d" % NOFLOW_GROUP_ID, NOFLOW_GROUP_ID)

# ---------- 场景 3: 不指定组 (老代码会静默挑最小组) ----------
submit("不指定组", None)

# ================================================================ 结论
w()
w("=" * 78)
w("phase=%s 结论" % PHASE)
w("=" * 78)
for wf in SqlExportWorkflow.objects.filter(title__startswith="b53 ").order_by("id"):
    aud = WorkflowAudit.objects.filter(workflow_id=wf.id).first()
    w("  工单 %s  %-28s -> group_id=%-3s %-34s 审批组=%s" % (
        wf.id, wf.title[:28], wf.group_id, wf.group_name,
        aud.audit_auth_groups if aud else "?",
    ))
if not SqlExportWorkflow.objects.filter(title__startswith="b53 ").exists():
    w("  (没有任何工单建成 —— 全部被拒)")
w()

OUT.close()
print("B53 AB DONE phase=%s" % PHASE)
