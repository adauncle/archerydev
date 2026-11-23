# -*- coding: utf-8 -*-
"""110 prod 只读 —— Phase 3 上线前/后**基线快照**, 逐字段对账用。

用法:
    python scripts/_phase3_prod_snapshot.py baseline   # 上线前
    python scripts/_phase3_prod_snapshot.py verify     # 上线后

产出 (本地):
    scripts/_phase3_prod_snapshot_baseline.json
    scripts/_phase3_prod_snapshot_verify.json

**不传任何文件**: 代码经 echo 管道进 manage.py shell, 只 SELECT。

为什么要有基线:
    「库对 21 → 32」这种总数对比看不出「已有的 21 个库对有没有被动过」。
    快照里带**全量 DdlSyncTable 行的 md5** —— 上线后这个 md5 必须一模一样,
    证明「已有 1666 行清单 + 34 个历史镜像工单一行未动」。
"""
import hashlib
import json
import os
import subprocess
import sys

HOST = "root@172.20.2.110"
ROOT = "/dbdata/archery_v114_c9236a0"
HERE = os.path.dirname(os.path.abspath(__file__))

STAGE = sys.argv[1] if len(sys.argv) > 1 else "baseline"
if STAGE not in ("baseline", "verify"):
    print("用法: python _phase3_prod_snapshot.py baseline|verify")
    sys.exit(2)

# 注意: 远端代码会被包在单引号里 echo 过去, 代码里**不能出现单引号**
CODE = r'''
import hashlib
import json
import os
from sql.extensions.ddl_sync.models import (
    DdlSyncPair, DdlSyncTable, DdlSyncHistory, DdlSyncAuditLog,
)
from sql.models import ResourceGroup, Users, WorkflowAuditSetting, SqlWorkflow
pairs = []
for p in DdlSyncPair.objects.select_related(
        "source_instance", "target_instance").order_by("id"):
    pairs.append({
        "id": p.id,
        "name": p.name,
        "source_instance_id": p.source_instance_id,
        "source_db": p.source_db,
        "target_instance_id": p.target_instance_id,
        "target_db": p.target_db,
        "target_group_id": p.target_group_id,
        "target_group_name": p.target_group_name,
        "sync_mode": p.sync_mode,
        "prefix": p.target_table_prefix,
        "suffixes": p.target_table_suffixes,
        "enabled": p.enabled,
        "created_by": p.created_by_id,
        "wl": DdlSyncTable.objects.filter(pair=p, sync_type="whitelist").count(),
        "bl": DdlSyncTable.objects.filter(pair=p, sync_type="blacklist").count(),
    })

groups = []
for g in ResourceGroup.objects.order_by("group_id"):
    groups.append({
        "group_id": g.group_id,
        "group_name": g.group_name,
        "parent": g.group_parent_id,
        "sort": g.group_sort,
        "level": g.group_level,
        "is_deleted": g.is_deleted,
        "has_ding": bool(g.ding_webhook),
        "members": Users.objects.filter(resource_group=g).count(),
    })

audits = []
for a in WorkflowAuditSetting.objects.order_by("audit_setting_id"):
    audits.append({
        "group_id": a.group_id,
        "group_name": a.group_name,
        "workflow_type": a.workflow_type,
        "auth_groups": a.audit_auth_groups,
    })

# 全量清单行的 md5 —— 证明「已有行一行未动」
lines = []
for t in DdlSyncTable.objects.order_by("id"):
    lines.append("%s|%s|%s|%s" % (t.pair_id, t.table_name, t.sync_type, t.target_table_name))
tbl_md5 = hashlib.md5("\n".join(lines).encode("utf-8")).hexdigest()

# 前 N 行 (上线前就存在的那些行) 的 md5 —— 与上线前基线比,
# 证明「旧行逐字节未动」(新行是自增 id 追加在后面的, 不会插到前面)
import os as _os
_first_n = _os.environ.get("PHASE3_MD5_FIRST_N", "").strip()
first_n_md5 = ""
if _first_n.isdigit() and int(_first_n) > 0:
    _n = int(_first_n)
    first_n_md5 = hashlib.md5("\n".join(lines[:_n]).encode("utf-8")).hexdigest()

out = {
    "pair_count": len(pairs),
    "pairs": pairs,
    "group_count": len(groups),
    "groups": groups,
    "audit_setting_count": len(audits),
    "audit_settings": audits,
    "ddl_sync_table_count": len(lines),
    "ddl_sync_table_md5": tbl_md5,
    "ddl_sync_table_md5_first_n": first_n_md5,
    "ddl_sync_history_count": DdlSyncHistory.objects.count(),
    "ddl_sync_audit_log_count": DdlSyncAuditLog.objects.count(),
    "sql_workflow_count": SqlWorkflow.objects.count(),
    "mirror_workflow_count": SqlWorkflow.objects.filter(
        workflow_name__contains="[镜像]").count(),
}
print("__JSON_BEGIN__")
print(json.dumps(out, ensure_ascii=False))
print("__JSON_END__")
'''

assert "'" not in CODE, "CODE 里不能出现单引号"

env_prefix = ""
if STAGE == "verify":
    _bp = os.path.join(HERE, "_phase3_prod_snapshot_baseline.json")
    if os.path.isfile(_bp):
        with open(_bp, encoding="utf-8") as f:
            _base = json.load(f)
        env_prefix = "PHASE3_MD5_FIRST_N=%d " % _base["ddl_sync_table_count"]

remote = ("cd %s && echo '%s' | %sPYTHONIOENCODING=utf-8 venv/bin/python manage.py shell"
          % (ROOT, CODE, env_prefix))
r = subprocess.run(
    ["ssh", "-o", "StrictHostKeyChecking=no", HOST, remote],
    capture_output=True, timeout=900,
)
out = r.stdout.decode("utf-8", errors="replace")
if "__JSON_BEGIN__" not in out:
    sys.stdout.write(out)
    sys.stderr.write(r.stderr.decode("utf-8", "replace")[:3000])
    print("__RC__=%d" % r.returncode)
    sys.exit(1)

body = out.split("__JSON_BEGIN__", 1)[1].split("__JSON_END__", 1)[0].strip()
data = json.loads(body)

dst = os.path.join(HERE, "_phase3_prod_snapshot_%s.json" % STAGE)
with open(dst, "w", encoding="utf-8", newline="\n") as f:
    json.dump(data, f, ensure_ascii=False, indent=2, sort_keys=True)

print("[%s] 快照已存: %s" % (STAGE, dst))
print("  库对 %d / 组 %d / 审流配置 %d / 清单行 %d (md5 %s)" % (
    data["pair_count"], data["group_count"], data["audit_setting_count"],
    data["ddl_sync_table_count"], data["ddl_sync_table_md5"]))
print("  history %d / 操作日志 %d / 工单 %d / 镜像工单 %d" % (
    data["ddl_sync_history_count"], data["ddl_sync_audit_log_count"],
    data["sql_workflow_count"], data["mirror_workflow_count"]))
print("  Doris 库对 %d 个: %s" % (
    sum(1 for p in data["pairs"] if p["target_instance_id"] == 39),
    [p["name"] for p in data["pairs"] if p["target_instance_id"] == 39]))
