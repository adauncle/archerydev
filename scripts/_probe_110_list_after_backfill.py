# -*- coding: utf-8 -*-
"""110 prod: 复核**列表口径**算出来的碎片率 == 补刷后的真值 (只读)。

注意: 列表页默认只返回 TOP200 (按 free 倒序), 那 11 张碎片率都不高,
      大概率进不了 TOP200 => 不能靠列表返回体逐张验。
      所以这里做两件事:
  A. 用**视图同口径**(同一 session: stats_expiry=0; 同一公式: free = max(0, ibd-D-I))
     逐张算, 跟补刷后的期望值比对;
  B. 能在列表返回体里出现的那几张, 直接比对列表返回的 data_free_pct。
"""
import json
import os

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "archery.settings")
django.setup()

import pymysql

import sql.extensions.ddl_gh_ost.views as v
from sql.models import Instance, Users

CHANGED = [
    (147, "hly_accesscard.accesscard_vehicle_review_vehiclepic", 2.7),
    (158, "hly_accesscard.vehicle_risk_hit", 53.5),
    (135, "hly_base_info.baseinfo_fileupload_md5id", 10.4),
    (136, "hly_accesscard.accesscard_cancelcardapply", 11.2),
    (140, "hly_usercenter.credit_score_attribute_record_billinfo", 13.0),
    (146, "hly_accesscard.accesscard_cardsubsidiary", 13.1),
    (131, "nacos_k8s.his_config_info", 84.0),
    (143, "hly_crontab.monitor_xxl_job_log", 66.6),
    (151, "hly_accesscard.accesscard_cancelaccountapply_progress", 88.5),
    (152, "hly_accesscard.risk_hit_vehicle", 72.9),
    (165, "hly_accesscard.vehicle_transport_type", 44.5),
]

inst = Instance.objects.get(pk=5)
user, pwd, (host, port) = v._get_creds(inst)
conn = pymysql.connect(host=host, port=port, user=user, password=pwd,
                       connect_timeout=10, read_timeout=120, write_timeout=120,
                       autocommit=True)
cur = conn.cursor()
cur.execute("SET SESSION information_schema_stats_expiry = 0")

fails = []
print("A. 视图同口径逐张算 (expiry=0, free = max(0, ibd-D-I))")
for tid, name, expect in CHANGED:
    db, tbl = name.split(".", 1)
    cur.execute("SELECT t.DATA_LENGTH, t.INDEX_LENGTH FROM INFORMATION_SCHEMA.TABLES t "
                "WHERE t.TABLE_SCHEMA=%s AND t.TABLE_NAME=%s", (db, tbl))
    row = cur.fetchone() or (0, 0)
    # INNODB_TABLESPACES.NAME 的格式是 **库/表** (斜杠), 不是 库.表
    cur.execute("SELECT FILE_SIZE FROM INFORMATION_SCHEMA.INNODB_TABLESPACES WHERE NAME=%s",
                ("%s/%s" % (db, tbl),))
    r2 = cur.fetchone()
    fs = r2[0] if r2 else 0
    d, i = row[0] or 0, row[1] or 0
    free = max(0, fs - d - i)
    pct = (free / fs * 100) if fs else None
    same = pct is not None and abs(pct - expect) <= 0.2
    print("  task#%-4s %-52s 期望 %-6s 实算 %-6s %s" % (
        tid, name, "%.1f%%" % expect,
        ("%.1f%%" % pct) if pct is not None else "?",
        "✔" if same else "❌"))
    if not same:
        fails.append("%s (期望 %.1f%%, 实算 %s)" % (name, expect, pct))
cur.close()
conn.close()

print()
print("B. 列表返回体直接比对 (sort_by=pct desc, 高碎片率的能进 TOP200)")
su = Users.objects.filter(is_superuser=True, is_active=True).order_by("id").first()
from django.test import RequestFactory
rf = RequestFactory()
view = v.rebuild_list.__wrapped__.__wrapped__
req = rf.get("/gh_ost/rebuild/list/", {"instance_id": "5", "sort_by": "pct",
                                       "sort_dir": "desc"})
req.user = su
resp = view(req)
body = json.loads(resp.content.decode("utf-8"))
m = {"%s.%s" % (t.get("db"), t.get("table")): t for t in (body.get("tables") or [])}
hit_n = 0
for tid, name, expect in CHANGED:
    hit = m.get(name)
    if not hit:
        continue
    hit_n += 1
    got = float(hit.get("data_free_pct"))
    same = abs(got - expect) <= 0.2
    print("  task#%-4s %-52s 列表显示 %-6s 期望 %-6s %s" % (
        tid, name, "%.1f%%" % got, "%.1f%%" % expect, "✔" if same else "❌"))
    if not same:
        fails.append("列表 %s 显示 %s, 期望 %.1f%%" % (name, got, expect))
print("  (11 张里 %s 张在 TOP200 内, 其余进不了前 200 属正常)" % hit_n)

print()
if fails:
    print("❌ %d 项对不上:" % len(fails))
    for f in fails:
        print("   - %s" % f)
    raise SystemExit(1)
print("✔ 列表口径算出的碎片率与补刷后的真值一致")
