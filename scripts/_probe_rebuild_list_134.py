# -*- coding: utf-8 -*-
"""134 dev: 用 app 自己的 /gh_ost/rebuild/list/ 看 e2e 测试表在页面里的真实呈现。"""
import json

from django.test import Client

from sql.models import Users

c = Client()
c.force_login(Users.objects.get(username="e2e_rebuild_user"))
resp = c.get("/gh_ost/rebuild/list/?instance_id=1", HTTP_HOST="127.0.0.1")
print("### HTTP", resp.status_code)
data = json.loads(resp.content.decode("utf-8"))
print("### ok=%s instance=%s tables=%d" % (data.get("ok"), data.get("instance_name"), len(data.get("tables", []))))
hit = [t for t in data.get("tables", []) if t.get("table") == "e2e_rebuild_t1"]
for t in hit:
    print("### e2e_rebuild_t1 ->", json.dumps(t, ensure_ascii=False))
    print("### 可勾选(碎片率>=5%%)? %s" % (t.get("data_free_pct", 0) >= 5))
if not hit:
    print("### !! 没找到 e2e_rebuild_t1")
    for t in data.get("tables", [])[:8]:
        print("    ", json.dumps(t, ensure_ascii=False))
