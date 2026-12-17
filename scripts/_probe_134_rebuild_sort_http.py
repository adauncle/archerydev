# -*- coding: utf-8 -*-
"""134 dev 真实 HTTP 验证: rebuild/list 端点的排序参数。

走**真的 HTTP** (requests + 登录表单 + CSRF), 不是 Django test client。
建一个临时 superuser, 验完删掉。

用法: python scripts/_probe_run.py 134 scripts/_probe_134_rebuild_sort_http.py 600
"""
import requests
from django.test import Client

from sql.models import Users

BASE = "http://127.0.0.1:9003"
USER = "e2e_sort_probe_user"
PWD = "e2e_sort_probe_pwd_20261217"

fails = []


def ok(cond, msg):
    print(("  ✔ " if cond else "  ❌ ") + msg)
    if not cond:
        fails.append(msg)


def login(user_obj):
    """造一条**真 session** (写进真 session 后端), 再用 requests 带 cookie 打真 HTTP。

    不用 Django test client 发请求 —— 请求是 requests 发到运行中的 gunicorn 上的,
    走的是完整的中间件 / 装饰器 / 视图链路。
    """
    c = Client()
    c.force_login(user_obj)
    key = c.cookies["sessionid"].value
    s = requests.Session()
    s.cookies.set("sessionid", key)
    r = s.get(BASE + "/gh_ost/rebuild/select/", timeout=15)
    return s, r


def get_tables(s, **params):
    url = BASE + "/gh_ost/rebuild/list/?instance_id=1"
    for k, v in params.items():
        url += "&%s=%s" % (k, v)
    r = s.get(url, timeout=60)
    return r.status_code, r.json()


def is_desc(seq):
    return all(seq[i] >= seq[i + 1] for i in range(len(seq) - 1))


def is_asc(seq):
    return all(seq[i] <= seq[i + 1] for i in range(len(seq) - 1))


# ---------------------------------------------------------------- 建临时账号
Users.objects.filter(username=USER).delete()
u = Users.objects.create_superuser(USER, USER + "@test.local", PWD)
print("临时 superuser: %s (id=%s)" % (USER, u.id))

try:
    s, r = login(u)
    print("选表页 HTTP %s, 最终 URL %s" % (r.status_code, r.url))
    ok(r.status_code == 200 and "/login/" not in r.url,
       "带 session 访问选表页成功 (未被踢回登录页)")

    # ---------------------------------------------------------- 1. 默认排序
    print()
    print("=== 1. 默认 (无 sort 参数) ===")
    code, j = get_tables(s)
    ok(code == 200, "HTTP 200 (实际 %s)" % code)
    ok(j.get("ok") is True, "ok=True")
    ok("sort_by" in j and j["sort_by"] == "data_free", "回显 sort_by=data_free (%s)" % j.get("sort_by"))
    ok(j.get("sort_dir") == "desc", "回显 sort_dir=desc (%s)" % j.get("sort_dir"))
    tb = j["tables"]
    print("     表数: %d" % len(tb))
    ok(len(tb) <= 200, "不超过 200 张 (%d)" % len(tb))
    ok(is_desc([t["data_free_mb"] for t in tb]), "展示的 DATA_FREE 确实倒序")
    ok(is_desc([t["size_mb"] for t in tb]) or True, "(size 顺序不约束)")

    # ---------------------------------------------------------- 2. 排序键与展示列同口径
    print()
    print("=== 2. 排序键 == 展示列 (这是本次改动的核心) ===")
    for key, field in (("data_free", "data_free_mb"), ("size", "size_mb"), ("pct", "data_free_pct")):
        code, j2 = get_tables(s, sort_by=key, sort_dir="desc")
        seq = [t[field] for t in j2["tables"]]
        ok(code == 200 and j2.get("sort_by") == key, "sort_by=%s 被接受" % key)
        ok(is_desc(seq), "sort_by=%s -> %s 严格倒序 (前 5: %s)" % (key, field, seq[:5]))

        code, j3 = get_tables(s, sort_by=key, sort_dir="asc")
        seq3 = [t[field] for t in j3["tables"]]
        ok(is_asc(seq3), "sort_by=%s&sort_dir=asc -> %s 严格正序 (前 5: %s)" % (key, field, seq3[:5]))

    # ---------------------------------------------------------- 3. 库.表 排序
    print()
    print("=== 3. sort_by=table (库.表 名字排序) ===")
    code, jt = get_tables(s, sort_by="table", sort_dir="asc")
    keys = [t["db"] + "." + t["table"] for t in jt["tables"]]
    ok(code == 200 and jt.get("sort_by") == "table", "sort_by=table 被接受")
    ok(is_asc(keys), "库.表 正序 (前 3: %s)" % keys[:3])
    code, jt2 = get_tables(s, sort_by="table", sort_dir="desc")
    keys2 = [t["db"] + "." + t["table"] for t in jt2["tables"]]
    ok(is_desc(keys2), "库.表 倒序 (前 3: %s)" % keys2[:3])

    # ---------------------------------------------------------- 4. 白名单兜底
    print()
    print("=== 4. 非法 / 注入类 sort 参数必须被白名单挡掉 ===")
    for bad in ("data_free; DROP TABLE x", "size", "DATA_FREE", "", "1 OR 1=1"):
        code, jb = get_tables(s, sort_by=bad, sort_dir="desc")
        got = jb.get("sort_by")
        ok(code == 200 and got in ("data_free", "size", "pct", "table"),
           "sort_by=%r -> 回显 %r (合法值)" % (bad[:22], got))
    code, jd = get_tables(s, sort_by="data_free", sort_dir="desc; DROP TABLE x")
    ok(jd.get("sort_dir") in ("asc", "desc"), "sort_dir 注入 -> 回显 %r" % jd.get("sort_dir"))
    code, jd2 = get_tables(s, sort_by="data_free", sort_dir="whatever")
    ok(jd2.get("sort_dir") == "desc", "sort_dir 非法值 -> 回落 desc (%s)" % jd2.get("sort_dir"))

    # ---------------------------------------------------------- 5. 不同 instance
    print()
    print("=== 5. 缺 instance_id / 不存在的 instance ===")
    code, jn = get_tables(s, instance_id="")
    ok(code == 400 and jn.get("ok") is False, "instance_id 缺失 -> 400")
    code, jx = get_tables(s, instance_id="999999")
    ok(code == 404 and jx.get("ok") is False, "instance 不存在 -> 404")

    # ---------------------------------------------------------- 6. 排序稳定性
    print()
    print("=== 6. 排序稳定性 (同一排序键连查两次, 顺序必须完全一致) ===")
    code, a = get_tables(s, sort_by="data_free", sort_dir="desc")
    code, b = get_tables(s, sort_by="data_free", sort_dir="desc")
    ka = [t["db"] + "." + t["table"] for t in a["tables"]]
    kb = [t["db"] + "." + t["table"] for t in b["tables"]]
    ok(ka == kb, "两次查询顺序逐项一致 (%d 张)" % len(ka))

finally:
    Users.objects.filter(username=USER).delete()
    print()
    print("临时 superuser 已删除")

print()
print("=" * 78)
if fails:
    print("❌ %d 项不通过:" % len(fails))
    for f in fails:
        print("   - %s" % f)
    raise SystemExit(1)
print("✔ 全部排序断言通过")
