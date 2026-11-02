# -*- coding: utf-8 -*-
"""110 prod 发布后 —— Django 层只读验证。

用法: cd /dbdata/archery_v114_c9236a0 && venv/bin/python manage.py shell < /tmp/_b53_verify_110.py

全程只读: 只查库、只渲染模板、只调视图函数, 不创建/修改任何业务数据。
"""
import json
import traceback

FAIL = []


def check(name, cond, extra=""):
    print("[%s] %s %s" % ("OK  " if cond else "FAIL", name, extra))
    if not cond:
        FAIL.append(name)


# ---------- 1. 模板编译 ----------
from django.template.loader import get_template

for _name in ["sqlexportsubmit_v0.html", "sqlexportworkflow_detail.html"]:
    try:
        get_template(_name)
        check("template_compile:" + _name, True)
    except Exception:
        check("template_compile:" + _name, False, traceback.format_exc())

# ---------- 2. 路由 ----------
## 注意: archery/urls.py 用 path("", include(("sql.urls","sql"), namespace="sql")) 挂载
##       => reverse 名必须带 sql: 前缀; 同时用 resolve() 做与命名空间无关的判定
from django.urls import reverse, resolve

try:
    _m = resolve("/sqlexportsubmit_groups/")
    check(
        "resolve:sqlexportsubmit_groups",
        getattr(_m.func, "__name__", "") == "sqlexportsubmit_groups",
        "func=%s" % getattr(_m.func, "__name__", "?"),
    )
except Exception:
    check("resolve:sqlexportsubmit_groups", False, traceback.format_exc())

try:
    _u = reverse("sql:sqlexportsubmit_groups")
    print("[INFO] reverse:sql:sqlexportsubmit_groups = %s" % _u)
except Exception:
    ## path() 未写 name= => Django 不可 reverse; 这是路由命名风格问题, 不是路由缺失
    ## 权威判据是上面的 resolve() (URL -> 视图函数映射) + HTTP 层实际访问
    print("[INFO] 该路由未命名 name=, 不可 reverse (与同文件 sqlexportsubmit_v0/ 一致, 不影响访问)")

# ---------- 3. 导入链 ----------
try:
    from sql.views import sqlexportsubmit_groups, sqlexportsubmit_v0, sqlexportsubmit_create
    from sql.utils.sql_export import (
        resolve_export_group,
        list_export_group_candidates,
        ExportGroupError,
    )
    check("import_chain", True)
except Exception:
    check("import_chain", False, traceback.format_exc())

# ---------- 4. 只读渲染提交页 ----------
from django.test import RequestFactory
## 注意: 本项目把 auth.User 换成了 sql.Users (AUTH_USER_MODEL 指向 sql.Users)
from sql.models import Users

_admin = Users.objects.filter(is_superuser=True, is_active=True).order_by("id").first()
check("admin_exists", _admin is not None, _admin.username if _admin else "")

_rf = RequestFactory()
try:
    _req = _rf.post(
        "/sqlexportsubmit_v0/",
        {"instance_name": "", "db_name": "", "max_rows": "100", "sql": ""},
    )
    _req.user = _admin
    _resp = sqlexportsubmit_v0(_req)
    _html = _resp.content.decode("utf-8", "ignore")
    check("submit_v0_status", _resp.status_code == 200, str(_resp.status_code))
    for _m in [
        'id="group_name"',
        'id="group_id"',
        "div-group-picker",
        "div-group-warning",
        "export-group-candidates",
    ]:
        check("marker:" + _m, _m in _html)
except Exception:
    check("submit_v0_render", False, traceback.format_exc())

# ---------- 5. 在真实生产实例上跑候选/解析逻辑 (只读) ----------
from sql.utils.resource_group import user_instances

try:
    _insts = list(user_instances(_admin, tag_codes=["can_read"]))
    check("instances_visible", len(_insts) > 0, str(len(_insts)))
    _ok = 0
    _multi = 0
    for _inst in _insts:
        try:
            _cands = list_export_group_candidates(_inst)
            try:
                _rg, _all = resolve_export_group(_inst, None)
                _mode = "single -> group_id=%s name=%s" % (
                    _rg.get("group_id"),
                    _rg.get("group_name"),
                )
            except ExportGroupError as _e:
                _mode = "need-explicit: %s" % str(_e)[:70]
                _multi += 1
            print("    inst=%-28s cands=%d  %s" % (_inst.instance_name, len(_cands), _mode))
            _ok += 1
        except Exception:
            print("    inst=%s EXCEPTION" % _inst.instance_name)
            traceback.print_exc()
    check("candidate_scan_no_exception", _ok == len(_insts), "%d/%d" % (_ok, len(_insts)))
    check("multi_candidate_detected", _multi > 0, "多候选实例数=%d" % _multi)
except Exception:
    check("candidate_scan", False, traceback.format_exc())

# ---------- 6. 真实视图函数跑 API (只读) ----------
try:
    _target = _insts[0]
    _req2 = _rf.get("/sqlexportsubmit_groups/", {"instance_name": _target.instance_name})
    _req2.user = _admin
    _resp2 = sqlexportsubmit_groups(_req2)
    _data = json.loads(_resp2.content.decode("utf-8"))
    check("api_status_0", _data.get("status") == 0, str(_data)[:180])
    check(
        "api_candidates_list",
        isinstance(_data.get("data", {}).get("candidates"), list),
        "n=%s" % len(_data.get("data", {}).get("candidates", []) or []),
    )
except Exception:
    check("api_call", False, traceback.format_exc())

# ---------- 7. 越权/非法参数被拒 (只读, 不落库) ----------
try:
    _req3 = _rf.get("/sqlexportsubmit_groups/", {"instance_name": "__not_exist_instance__"})
    _req3.user = _admin
    _d3 = json.loads(sqlexportsubmit_groups(_req3).content.decode("utf-8"))
    check("api_reject_unknown_instance", _d3.get("status") == 1, str(_d3)[:120])
except Exception:
    check("api_reject_unknown_instance", False, traceback.format_exc())

print("=" * 50)
if FAIL:
    print("VERIFY_FAIL: " + ", ".join(FAIL))
else:
    print("VERIFY_ALL_PASS")
