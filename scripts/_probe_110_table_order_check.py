# -*- coding: utf-8 -*-
"""110 prod 只读探针: 定位「库.表 正序」断言失败的具体那一对。

要分清两种可能:
  A. SQL 排序真的错了 (=> 真 bug)
  B. 我的断言把 (schema, table) 拼成 "schema.table" 字符串再比,
     与 SQL 的 (schema ASC, table ASC) **元组序**不等价
     (例如 schema "a" 的表 "z" 与 schema "a.b" 的表 "c":
      元组序 = a.z 在前; 字符串序 = "a.b.c" < "a.z" 在前)
只读, 不写任何东西。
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

DB = settings.DATABASES["default"]
_orig = v._get_creds
v._get_creds = lambda inst: (DB["USER"], DB["PASSWORD"], (DB["HOST"], int(DB["PORT"] or 3306)))

su = Users.objects.filter(is_superuser=True, is_active=True).order_by("id").first()
rf = RequestFactory()
raw = inspect.unwrap(v.rebuild_list)
inst = Instance.objects.order_by("id").first()
req = rf.get("/gh_ost/rebuild/list/", {"instance_id": str(inst.id), "sort_by": "table", "sort_dir": "asc"})
req.user = su
body = json.loads(raw(req).content.decode("utf-8"))
v._get_creds = _orig

rows = body["tables"]
print("返回行数: %d" % len(rows))

print()
print("=== A. 元组序 (schema, table) 是否严格升序 ===")
bad_tuple = []
for i in range(len(rows) - 1):
    a = (rows[i]["db"], rows[i]["table"])
    b = (rows[i + 1]["db"], rows[i + 1]["table"])
    if a > b:
        bad_tuple.append((i, a, b))
print("  违反 (schema, table) 升序的位置数: %d" % len(bad_tuple))
for i, a, b in bad_tuple[:5]:
    print("    #%d  %r  >  %r" % (i, a, b))

print()
print("=== B. 拼接字符串序 (db.table) 是否升序 ===")
keys = [(r["db"] + "." + r["table"]) for r in rows]
bad_str = []
for i in range(len(keys) - 1):
    if keys[i].lower() > keys[i + 1].lower():
        bad_str.append((i, keys[i], keys[i + 1]))
print("  违反 字符串 升序的位置数: %d" % len(bad_str))
for i, a, b in bad_str[:5]:
    print("    #%d  %r  >  %r" % (i, a, b))

print()
print("=== C. 这些 schema 里有没有含 '.' 或其它特殊字符的 ===")
special = sorted({r["db"] for r in rows if any(ch in r["db"] for ch in "._- ")})
print("  含特殊字符的 schema 数: %d" % len(special))
for s in special[:10]:
    print("    %r" % s)

print()
print("=== D. Python 自己的 sort (元组) 与返回顺序是否一致 ===")
py_sorted = sorted(rows, key=lambda r: (r["db"], r["table"]))
same = [ (a["db"], a["table"]) for a in py_sorted ] == [ (r["db"], r["table"]) for r in rows ]
print("  一致: %s" % same)
if not same:
    for i, (a, b) in enumerate(zip(py_sorted, rows)):
        if (a["db"], a["table"]) != (b["db"], b["table"]):
            print("    首个差异 #%d: python=%r  server=%r" % (i, (a["db"], a["table"]), (b["db"], b["table"])))
            break

print()
print("=== E. 结论 ===")
if not bad_tuple and bad_str:
    print("  ⇒ SQL 排序是对的 (元组序严格升序); 失败的是**断言写法** ——")
    print("    拼接 'db.table' 字符串再比, 与 (schema, table) 元组序不等价。")
elif bad_tuple:
    print("  ⇒ SQL 排序确实有问题, 需要修。")
else:
    print("  ⇒ 两种序都升序, 断言逻辑有别的问题。")
print("PROBE_OK")
