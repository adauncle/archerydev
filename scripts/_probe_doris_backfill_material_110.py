"""110 prod 只读: Doris 补数工单的素材 (目标表列 + 库对审批组 + 提交人候选)"""
import json

from sql.models import Instance, ResourceGroup, SqlWorkflow, Users
from sql.extensions.ddl_sync.models import DdlSyncPair
from sql.engines import get_engine

out = {}

pair = DdlSyncPair.objects.get(pk=26)
out["pair"] = {
    "id": pair.id, "name": pair.name,
    "source_instance": pair.source_instance.instance_name,
    "source_db": pair.source_db,
    "target_instance_id": pair.target_instance_id,
    "target_instance": pair.target_instance.instance_name,
    "target_host": pair.target_instance.host,
    "target_port": pair.target_instance.port,
    "target_db": pair.target_db,
    "target_group_id": pair.target_group.group_id,
    "target_group_name": pair.target_group.group_name,
    "enabled": pair.enabled,
}

# 审批组里的成员 (挑一个 DBA 当提交人)
grp = pair.target_group
users = []
for u in grp.users_set.filter(is_active=1):
    users.append({
        "username": u.username,
        "display": u.display,
        "is_superuser": u.is_superuser,
        "auth_groups": [g.name for g in u.groups.all()],
    })
out["target_group_users"] = users

# 目标表当前列
eng = get_engine(instance=pair.target_instance)
for tbl in ("ods_agcy_agency_commission_detail_new_df",
            "ods_agcy_agency_reward_detail_new_df",
            "ods_agcy_agency_advance_commission_df"):
    try:
        r = eng.query(db_name="ods", sql="DESC `%s`" % tbl)
        rows = [[str(x) for x in row] for row in (getattr(r, "rows", r) or [])]
        out.setdefault("tables", {})[tbl] = {
            "cols": [row[0] for row in rows],
            "has_commission_id": "commission_id" in [row[0] for row in rows],
        }
    except Exception as exc:
        out.setdefault("tables", {})[tbl] = {"err": str(exc)[:200]}

# 参考: 真实镜像工单 #5233 的字段 (照着它的 group / instance 建补数工单)
m = SqlWorkflow.objects.get(pk=5233)
out["mirror_wf_shape"] = {
    "group_id": m.group_id, "group_name": m.group_name,
    "engineer": m.engineer, "engineer_display": m.engineer_display,
    "syntax_type": m.syntax_type, "is_backup": m.is_backup,
    "enable_gh_ost": m.enable_gh_ost, "gh_ost_mode": m.gh_ost_mode,
    "db_name": m.db_name, "instance_id": m.instance_id,
    "audit_auth_groups": m.audit_auth_groups,
}

print("###JSON###")
print(json.dumps(out, ensure_ascii=False, separators=(",", ":"), default=str))
