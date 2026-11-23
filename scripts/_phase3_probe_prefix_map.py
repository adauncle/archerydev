# -*- coding: utf-8 -*-
"""110 prod 只读 —— 反推「Doris 库简称 -> 源业务库」映射 + 导出 Phase 3 清单素材。

背景:
    DdlSyncPair.target_table_prefix (库简称) 按模型定义**不可机械推导**
    (agcy -> hly_etc_agency), 必须显式配。
    但 Phase 3 要新增 11 个库对, 如果纯靠人工拍映射表, 没有交叉验证很容易配错。

做法 (投票法):
    1. 拉 Doris ods 全量表名 -> 按 ods_<简称>_<源表名>_<后缀> 规则拆出 (简称, 源表名)
    2. 拉 19 个 MySQL 业务库的全量表名
    3. 对每个 (简称, 源表名), 查出「哪个业务库真的有这张表」-> 投票
    4. 某个简称的表 100%/绝大多数落在同一个业务库 -> 该简称归属该库

产出 (本地 JSON):
    scripts/_phase3_prefix_map.json  —— 供 _phase3_gen_manifest.py 生成清单

只读: 只 SELECT, 不写任何表。
"""
import json
import os
import subprocess
import sys

HOST = "root@172.20.2.110"
ROOT = "/dbdata/archery_v114_c9236a0"
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_phase3_prefix_map.json")

# 注意: 远端代码会被包在单引号里 echo 过去, 代码里**不能出现单引号**
CODE = r'''
import json
from sql.extensions.ddl_sync.models import DdlSyncPair, DdlSyncTable
from sql.extensions.ddl_sync.services import compute_diff as CD
from sql.models import ResourceGroup, Users, WorkflowAuditSetting

# ---------- 1. Doris 目标 ----------
doris_pairs = list(DdlSyncPair.objects.filter(target_instance__db_type="doris").order_by("id"))
if not doris_pairs:
    print("!! 没有 Doris 库对, 无法继续")
    raise SystemExit(1)
dp = doris_pairs[0]
doris_inst = dp.target_instance
target_db = dp.target_db
doris_tables = CD._fetch_tables(doris_inst, target_db)

# 后缀候选: 取自已配 Doris 库对
suffixes = []
for p in doris_pairs:
    for s in (p.target_table_suffixes or "").split(","):
        s = s.strip()
        if s and s not in suffixes:
            suffixes.append(s)
if not suffixes:
    suffixes = ["df", "di"]

# ---------- 2. 拆 (简称, 源表名, 后缀) ----------
parsed = []          # (doris_table, prefix, src_table, suffix)
unparsed = []
for t in sorted(doris_tables):
    if not t.startswith("ods_"):
        unparsed.append(t)
        continue
    body = t[4:]
    suf = ""
    for s in suffixes:
        if body.endswith("_" + s):
            body = body[: -(len(s) + 1)]
            suf = s
            break
    if "_" not in body:
        unparsed.append(t)
        continue
    prefix, src = body.split("_", 1)
    parsed.append((t, prefix, src, suf))

# ---------- 3. 拉 MySQL 业务库表集合 ----------
mysql_pairs = list(
    DdlSyncPair.objects.filter(
        source_instance__db_type="mysql", target_instance__db_type="mysql"
    ).order_by("id")
)
lib_tables = {}
lib_meta = {}
for p in mysql_pairs:
    key = p.source_db
    if key in lib_tables:
        continue
    try:
        ts = set(CD._fetch_tables(p.source_instance, p.source_db))
        err = ""
    except Exception as exc:
        ts = set()
        err = str(exc)[:120]
    lib_tables[key] = ts
    lib_meta[key] = {
        "instance_id": p.source_instance_id,
        "instance_name": p.source_instance.instance_name,
        "instance_host": p.source_instance.host,
        "instance_port": p.source_instance.port,
        "table_count": len(ts),
        "fetch_error": err,
    }

# ---------- 4. 投票 ----------
prefixes = {}
for (t, prefix, src, suf) in parsed:
    d = prefixes.setdefault(prefix, {
        "count": 0,
        "suffixes": {},
        "libs": {},
        "tables": {},
    })
    d["count"] += 1
    d["suffixes"][suf] = d["suffixes"].get(suf, 0) + 1
    d["tables"][src] = t
    owners = [lib for lib, ts in lib_tables.items() if src in ts]
    for lib in owners:
        d["libs"][lib] = d["libs"].get(lib, 0) + 1

# ---------- 5. 已配库对的配置细节 (给新库对照抄) ----------
pair_tpl = []
for p in doris_pairs:
    rows = list(
        DdlSyncTable.objects.filter(pair=p).values(
            "table_name", "sync_type", "target_table_name", "transform_rule"
        )
    )
    with_override = sum(1 for r in rows if r["target_table_name"])
    pair_tpl.append({
        "id": p.id,
        "name": p.name,
        "source_instance_id": p.source_instance_id,
        "source_instance_name": p.source_instance.instance_name,
        "source_db": p.source_db,
        "target_instance_id": p.target_instance_id,
        "target_db": p.target_db,
        "target_group_id": p.target_group_id,
        "target_group_name": p.target_group_name,
        "prefix": p.target_table_prefix,
        "suffixes": p.target_table_suffixes,
        "sync_mode": p.sync_mode,
        "enabled": p.enabled,
        "created_by": p.created_by_id,
        "created_by_username": p.created_by.username,
        "table_rows": len(rows),
        "rows_with_target_table_name": with_override,
        "transform_rule_sample": [
            r["transform_rule"] for r in rows[:3]
        ],
    })

# ---------- 6. group 22 模板 ----------
g22 = ResourceGroup.objects.get(group_id=22)
members = list(
    Users.objects.filter(resource_group=g22).values_list("id", flat=True)
)
g22_data = {
    "group_id": g22.group_id,
    "group_name": g22.group_name,
    "group_parent_id": g22.group_parent_id,
    "group_sort": g22.group_sort,
    "group_level": g22.group_level,
    "is_deleted": g22.is_deleted,
    "ding_webhook": g22.ding_webhook,
    "feishu_webhook": g22.feishu_webhook,
    "qywx_webhook": g22.qywx_webhook,
    "member_ids": members,
    "member_count": len(members),
}
audit_rows = list(
    WorkflowAuditSetting.objects.filter(group_id=22).values(
        "audit_setting_id", "group_id", "group_name", "workflow_type", "audit_auth_groups"
    )
)

# ---------- 7. 用户 / 库对数 (给新库对 created_by 用) ----------
admin_users = list(
    Users.objects.filter(is_superuser=True).values_list("id", "username")
)

out = {
    "doris_instance": {
        "id": doris_inst.id,
        "name": doris_inst.instance_name,
        "host": doris_inst.host,
        "port": doris_inst.port,
    },
    "target_db": target_db,
    "doris_table_count": len(doris_tables),
    "suffixes": suffixes,
    "unparsed": unparsed,
    "prefixes": prefixes,
    "libs": lib_meta,
    "pair_tpl": pair_tpl,
    "group22": g22_data,
    "audit_settings_22": audit_rows,
    "superusers": admin_users,
    "max_group_id": ResourceGroup.objects.order_by("-group_id").first().group_id,
}
print("__JSON_BEGIN__")
print(json.dumps(out, ensure_ascii=False))
print("__JSON_END__")
'''

assert "'" not in CODE, "CODE 里不能出现单引号"

remote = "cd %s && echo '%s' | PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell" % (ROOT, CODE)

r = subprocess.run(
    ["ssh", "-o", "StrictHostKeyChecking=no", HOST, remote],
    capture_output=True, timeout=900,
)
out = r.stdout.decode("utf-8", errors="replace")
err = r.stderr.decode("utf-8", errors="replace")

if "__JSON_BEGIN__" not in out:
    sys.stdout.write(out)
    if err.strip():
        sys.stderr.write(err[:4000])
    print("__RC__=%d" % r.returncode)
    sys.exit(1)

body = out.split("__JSON_BEGIN__", 1)[1].split("__JSON_END__", 1)[0].strip()
data = json.loads(body)

with open(OUT, "w", encoding="utf-8") as f:
    json.dump(data, f, ensure_ascii=False, indent=2, sort_keys=True)

# ---------- 本地摘要 ----------
print("Doris 实例: %s (%s:%s)  目标库 %s" % (
    data["doris_instance"]["name"], data["doris_instance"]["host"],
    data["doris_instance"]["port"], data["target_db"]))
print("Doris 表总数: %d   未解析: %d" % (data["doris_table_count"], len(data["unparsed"])))
if data["unparsed"]:
    print("  未解析样本: %s" % data["unparsed"][:10])
print("")
print("%-8s %-6s %-30s %s" % ("简称", "表数", "归属库(投票)", "后缀分布"))
for pref in sorted(data["prefixes"], key=lambda k: -data["prefixes"][k]["count"]):
    d = data["prefixes"][pref]
    libs = ", ".join("%s=%d" % (k, v) for k, v in sorted(d["libs"].items(), key=lambda x: -x[1]))
    print("%-8s %-6d %-30s %s" % (pref, d["count"], libs, d["suffixes"]))
print("")
print("已配 Doris 库对模板:")
for p in data["pair_tpl"]:
    print("  id=%s name=%s src=%s/%s(%s) grp=%s pref=%s suf=%s mode=%s enabled=%s rows=%d(带覆盖名 %d) created_by=%s" % (
        p["id"], p["name"], p["source_instance_name"], p["source_db"],
        p["source_instance_id"], p["target_group_id"], p["prefix"],
        p["suffixes"], p["sync_mode"], p["enabled"], p["table_rows"],
        p["rows_with_target_table_name"], p["created_by_username"]))
print("")
print("group 22: %s  成员 %d 人  ding_webhook=%s" % (
    data["group22"]["group_name"], data["group22"]["member_count"],
    "有值" if data["group22"]["ding_webhook"] else "空"))
print("  workflow_audit_setting: %s" % [
    "type=%s auth_groups=%s" % (a["workflow_type"], a["audit_auth_groups"])
    for a in data["audit_settings_22"]
])
print("现网最大 group_id = %d  -> 新组可用 %d" % (data["max_group_id"], data["max_group_id"] + 1))
print("超管: %s" % data["superusers"][:5])
print("")
print("已写入: %s" % OUT)
