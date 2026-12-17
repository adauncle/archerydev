# -*- coding: utf-8 -*-
"""110 prod 发布前预检 (只读, 零写入, 不碰任何生产业务库)。

校验 3 件事:
  A. 新 ORDER BY 表达式在 **prod 的 MySQL 5.7.44** 上语法合法、可执行;
  B. 整条视图链路 (perm -> instance -> 排序白名单 -> ORDER BY -> 取数 -> 响应回显)
     在 prod 的 Django 4.2.30 / Python 3.9.10 上跑通;
  C. 四种排序的返回结果与**展示列**严格单调 (排序键 == 展示列口径)。

★ 落点说明: MySQL 连接被指向 **prod 本机 Archery 元数据库 (127.0.0.1)**,
  不是任何业务库 —— 视图的 MySQL 落点由 monkeypatch 掉 _get_creds 改写。
★ 不写库: 不建账号、不写 session、不触发任何工单、不改任何 instance。
"""
import inspect
import json
import os

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "archery.settings")
django.setup()

from django.conf import settings
from django.test import RequestFactory

import sql.extensions.ddl_gh_ost.views as v
from sql.models import Instance, Users

fails = []


def ok(cond, msg):
    print(("  ✔ " if cond else "  ❌ ") + msg)
    if not cond:
        fails.append(msg)


def is_desc(seq):
    return all(seq[i] >= seq[i + 1] for i in range(len(seq) - 1))


def is_asc(seq):
    return all(seq[i] <= seq[i + 1] for i in range(len(seq) - 1))


# --------------------------------------------------------------- prod 本机 Archery MySQL
DB = settings.DATABASES["default"]
LOCAL_HOST = DB["HOST"]
LOCAL_PORT = int(DB["PORT"] or 3306)
LOCAL_USER = DB["USER"]
LOCAL_PWD = DB["PASSWORD"]
print("prod Archery 元数据库: %s:%s  MySQL 版本:" % (LOCAL_HOST, LOCAL_PORT))

import pymysql
_tmp = pymysql.connect(host=LOCAL_HOST, port=LOCAL_PORT, user=LOCAL_USER,
                       password=LOCAL_PWD, connect_timeout=10)
with _tmp.cursor() as _c:
    _c.execute("SELECT VERSION()")
    print("   %s" % (_c.fetchone()[0],))
_tmp.close()

# --------------------------------------------------------------- 取一个已存在的超管 (只读)
su = Users.objects.filter(is_superuser=True, is_active=True).order_by("id").first()
print("超管(只读取, 未新建): %s id=%s" % (su.username, su.id))

# --------------------------------------------------------------- 把 MySQL 落点改到本机元数据库
_orig_get_creds = v._get_creds


def _patched_get_creds(instance):
    return LOCAL_USER, LOCAL_PWD, (LOCAL_HOST, LOCAL_PORT)


v._get_creds = _patched_get_creds

rf = RequestFactory()
raw_view = inspect.unwrap(v.rebuild_list)   # 绕过 @login_required / @require_GET (不写 session)


def call(sort_by=None, sort_dir=None, instance_id=None):
    qs = {}
    if instance_id is not None:
        qs["instance_id"] = str(instance_id)
    if sort_by is not None:
        qs["sort_by"] = sort_by
    if sort_dir is not None:
        qs["sort_dir"] = sort_dir
    req = rf.get("/gh_ost/rebuild/list/", qs)
    req.user = su
    resp = raw_view(req)
    body = json.loads(resp.content.decode("utf-8"))
    return resp.status_code, body


try:
    # ---------------------------------------------------------- 1. 基本路径
    print()
    print("=== 1. 基本路径 ===")
    inst = Instance.objects.order_by("id").first()
    code, body = call(instance_id=inst.id)
    ok(code == 200, "默认调用 HTTP 200 (实际 %s)" % code)
    ok(body.get("ok") is True, "ok=True")
    ok(body.get("sort_by") == "data_free", "回显 sort_by=data_free (%s)" % body.get("sort_by"))
    ok(body.get("sort_dir") == "desc", "回显 sort_dir=desc (%s)" % body.get("sort_dir"))
    tb = body.get("tables") or []
    print("   返回表数: %d (来自 prod 本机元数据库)" % len(tb))
    if tb:
        print("   第 1 行: %s.%s free=%s size=%s pct=%s"
              % (tb[0]["db"], tb[0]["table"], tb[0]["data_free_mb"],
                 tb[0]["size_mb"], tb[0]["data_free_pct"]))

    # ---------------------------------------------------------- 2. 四种排序 + 单调性
    print()
    print("=== 2. 四种排序与展示列单调性 ===")
    for key, field in (("data_free", "data_free_mb"), ("size", "size_mb"),
                       ("pct", "data_free_pct")):
        for direction, checker in (("desc", is_desc), ("asc", is_asc)):
            code, b = call(sort_by=key, sort_dir=direction, instance_id=inst.id)
            seq = [t[field] for t in (b.get("tables") or [])]
            ok(code == 200 and b.get("sort_by") == key and b.get("sort_dir") == direction,
               "sort_by=%s&sort_dir=%s 被接受 (回显 %s/%s)"
               % (key, direction, b.get("sort_by"), b.get("sort_dir")))
            ok(checker(seq), "  -> %s 严格%s (前 5: %s)"
               % (field, "倒序" if direction == "desc" else "正序", seq[:5]))
            # 第一行必须等于全库最大值 (全库 TOP200 语义)
            if direction == "desc" and seq:
                ok(seq[0] == max(seq), "  -> 第一行 = 全库最大 %s (%s)" % (seq[0], field))

    code, b = call(sort_by="table", sort_dir="asc", instance_id=inst.id)
    rows_t = b.get("tables") or []
    keys = [t["db"] + "." + t["table"] for t in rows_t]
    ok(code == 200 and b.get("sort_by") == "table", "sort_by=table 被接受")
    # ★ 判定「升序」必须用 **MySQL 自己的排序规则**, 不能用 Python 的码点序:
    #   prod 的 collation 会**忽略下划线** (accesscard_attachfeeaudit 排在
    #   accesscard_attachfee_vehicle 之前), Python 的 str 比较结果相反。
    #   所以这里把每一对相邻项丢回 MySQL 去比 (a <= b)。
    import pymysql as _pm
    _c = _pm.connect(host=LOCAL_HOST, port=LOCAL_PORT, user=LOCAL_USER,
                     password=LOCAL_PWD, connect_timeout=10)
    _cur = _c.cursor()
    bad_pairs = []
    for i in range(len(keys) - 1):
        _cur.execute("SELECT %s <= %s", (keys[i], keys[i + 1]))
        if not _cur.fetchone()[0]:
            bad_pairs.append((i, keys[i], keys[i + 1]))
    _cur.close()
    _c.close()
    ok(not bad_pairs, "库.表 按 **MySQL 排序规则**升序 (违反 %d 处)" % len(bad_pairs))
    for i, a, c_ in bad_pairs[:3]:
        print("        #%d %r > %r" % (i, a, c_))
    print("   (前 3: %s)" % keys[:3])
    # 顺带确认「下划线被忽略」这个 collation 行为 (解释上面为什么不能用 Python 序)
    _c2 = _pm.connect(host=LOCAL_HOST, port=LOCAL_PORT, user=LOCAL_USER,
                      password=LOCAL_PWD, connect_timeout=10)
    _cur2 = _c2.cursor()
    _cur2.execute("SELECT 'accesscard_attachfeeaudit' <= 'accesscard_attachfee_vehicle'")
    print("   collation 行为: MySQL 认为 accesscard_attachfeeaudit <= "
          "accesscard_attachfee_vehicle => %s" % (_cur2.fetchone()[0],))
    _cur2.close()
    _c2.close()

    # ---------------------------------------------------------- 3. 白名单 / 注入防护
    print()
    print("=== 3. 白名单 (非法值必须回落默认) ===")
    for bad in ("data_free; DROP TABLE x", "DATA_FREE", "1 OR 1=1", "", "size"):
        code, b = call(sort_by=bad, instance_id=inst.id)
        got = b.get("sort_by")
        ok(code == 200 and got in ("data_free", "size", "pct", "table"),
           "sort_by=%r -> 回显 %r" % (bad[:22], got))
    code, b = call(sort_by="data_free", sort_dir="desc; DROP TABLE x", instance_id=inst.id)
    ok(b.get("sort_dir") in ("asc", "desc"), "sort_dir 注入 -> 回显 %r" % b.get("sort_dir"))
    code, b = call(sort_by="data_free", sort_dir="whatever", instance_id=inst.id)
    ok(b.get("sort_dir") == "desc", "sort_dir 非法值 -> 回落 desc (%s)" % b.get("sort_dir"))

    # ---------------------------------------------------------- 4. 错误分支
    print()
    print("=== 4. 错误分支 ===")
    code, b = call(instance_id="")
    ok(code == 400 and b.get("ok") is False, "instance_id 缺失 -> 400")
    code, b = call(instance_id="999999")
    ok(code == 404 and b.get("ok") is False, "instance 不存在 -> 404")

    # ---------------------------------------------------------- 5. 模板渲染 (prod 的 Django 4.2.30)
    print()
    print("=== 5. 选表页模板在 prod 上真渲染 ===")
    from django.template.loader import get_template
    tpl = get_template("ddl_gh_ost/rebuild_select.html")
    html = tpl.render({"instances": [], "current_instance_id": 0})
    ok(len(html) > 2000, "模板渲染成功 (%d 字符)" % len(html))
    for token in ("rebuild-tables", "sortable", "fa-sort", "rebuild-pager",
                  "每页 50 张", "tables-sort-desc"):
        ok(token in html, "渲染结果含 %r" % token)

finally:
    v._get_creds = _orig_get_creds

print()
print("=" * 78)
if fails:
    print("❌ %d 项不通过:" % len(fails))
    for f in fails:
        print("   - %s" % f)
    raise SystemExit(1)
print("✔ 110 prod 发布前预检全部通过 (只读, 零写入)")
