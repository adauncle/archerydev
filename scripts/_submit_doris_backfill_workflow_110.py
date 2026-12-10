"""110 prod: 提 Doris 补数工单 (把 wf#5233 漏掉的 12 个新列补齐)

产品负责人 2026-12-10 当轮授权。
- 走平台正常审批流: 建 SqlWorkflow + SqlWorkflowContent + create_audit()
- 提交人: archery (平台服务账号, 在目标组 'prod core for Doris' 且有 DBA 权限组)
- 状态: workflow_manreviewing (等 DBA 审核执行)
- 不代审、不代执行 —— 只提单

幂等: 同名工单已存在则直接返回, 不重复提。
"""
import json

from django.db import transaction

from sql.models import (
    Instance, ResourceGroup, SqlWorkflow, SqlWorkflowContent, Users,
)
from sql.extensions.ddl_sync.models import DdlSyncPair
from sql.utils.workflow_audit import get_auditor

WF_NAME = "[补数] wf#5226 跨库同步补齐 Doris 侧 12 个新列"

BACKFILL_SQL = """ALTER TABLE `ods_agcy_agency_commission_detail_new_df`
  ADD COLUMN `withdrawable_amount` DECIMAL(16,2) NOT NULL DEFAULT 0.00 COMMENT '可提现金额',
  ADD COLUMN `settle_rule` tinyint NULL DEFAULT 0 COMMENT '结算规则：0：次日结算，1：考核结算',
  ADD COLUMN commission_type INT NOT NULL DEFAULT 0 COMMENT '结算类型：0发卡结算，1展期结算，2周结结算，3增值服务通行权益结算，4增值服务月白名单，默认0',
  ADD COLUMN tier_rule_id BIGINT NULL DEFAULT NULL COMMENT '结算规则表ID，为空按老数据查找方式',
  ADD COLUMN assess_rule_id  BIGINT NULL DEFAULT NULL COMMENT '考核规则表ID，为空按老数据查找方式';

ALTER TABLE `ods_agcy_agency_reward_detail_new_df`
  ADD COLUMN `withdrawable_amount` DECIMAL(16,2) NOT NULL DEFAULT 0.00 COMMENT '可提现金额',
  ADD COLUMN `settle_rule` tinyint NULL DEFAULT 0 COMMENT '结算规则：0：次日结算，1：考核结算',
  ADD COLUMN deduct_type tinyint NULL COMMENT '0未通行扣除，1销卡扣除，2办卡嫌疑扣除',
  ADD COLUMN again_settle tinyint DEFAULT 0 COMMENT '0未再次计算，1已再次结算，2不需要再次结算',
  ADD COLUMN tier_rule_id BIGINT NULL DEFAULT NULL COMMENT '结算规则表ID，为空按老数据查找方式',
  ADD COLUMN assess_rule_id  BIGINT NULL DEFAULT NULL COMMENT '考核规则表ID，为空按老数据查找方式';

ALTER TABLE `ods_agcy_agency_advance_commission_df`
  ADD COLUMN `advance_type` tinyint NOT NULL DEFAULT '-1' COMMENT '提现类型,-1:对账单ID,0:佣金结算明细表ID,1:奖励结算明细表ID' AFTER commission_id;"""

out = {}

# 幂等检查
existing = SqlWorkflow.objects.filter(workflow_name=WF_NAME).order_by("-id").first()
if existing is not None:
    out["created"] = False
    out["workflow_id"] = existing.id
    out["status"] = existing.status
    out["note"] = "同名工单已存在, 未重复提"
    print("###JSON###")
    print(json.dumps(out, ensure_ascii=False, separators=(",", ":"), default=str))
    raise SystemExit(0)

pair = DdlSyncPair.objects.get(pk=26)
inst = pair.target_instance
grp = pair.target_group
submitter = Users.objects.get(username="archery")

out["target"] = {
    "instance": inst.instance_name,
    "instance_id": inst.id,
    "instance_type": inst.type,
    "db": pair.target_db,
    "group_id": grp.group_id,
    "group_name": grp.group_name,
    "submitter": submitter.username,
}
assert inst.type == "master", "目标实例必须可写 (type=master), 实际 %s" % inst.type

with transaction.atomic():
    wf = SqlWorkflow.objects.create(
        workflow_name=WF_NAME,
        group_id=grp.group_id,
        group_name=grp.group_name,
        engineer=submitter.username,
        engineer_display=submitter.display or submitter.username,
        audit_auth_groups="",
        status="workflow_manreviewing",
        syntax_type=1,          # DDL
        is_backup=False,        # 本工单不含备份语句
        instance=inst,
        db_name=pair.target_db,
        enable_gh_ost=False,    # Doris 禁用 gh-ost (与镜像工单一致)
        gh_ost_mode="smart",
    )
    placeholder = json.dumps([{
        "id": 0,
        "stage": "DBA 补数",
        "errlevel": 0,
        "stagestatus": "待审核",
        "errormessage": (
            "补齐源工单 wf#5226 跨库同步到 Doris 时被 MODIFY COLUMN 拖掉的 12 个新列"
            " (5 + 6 + 1)。"
            "说明: 源工单里的 MODIFY COLUMN settle_status NOT NULL 与 "
            "ADD INDEX idx_settle_config_create 属 MySQL 专有/索引语义, "
            "按跨库同步既有口径不同步到 Doris, 两边该约束与索引长期不一致。"
        ),
        "sql": BACKFILL_SQL,
        "affected_rows": 0,
        "sequence": "0",
        "backup_dbname": "",
        "execute_time": "",
        "sqlsha1": "",
        "backup_time": "",
        "actual_affected_rows": "",
    }], ensure_ascii=False)
    SqlWorkflowContent.objects.create(
        workflow=wf,
        sql_content=BACKFILL_SQL,
        review_content=placeholder,
        execute_result="",
    )
    # 走当前配置的审批流
    audit_note = ""
    try:
        get_auditor(workflow=wf).create_audit()
        audit_note = "create_audit() OK"
    except Exception as exc:
        audit_note = "create_audit() 失败: %s" % exc
        raise

out["created"] = True
out["workflow_id"] = wf.id
out["status"] = wf.status
out["audit_note"] = audit_note
out["audit_auth_groups"] = wf.audit_auth_groups
out["sql_len"] = len(BACKFILL_SQL)

# 复核: 审批流节点
from sql.models import WorkflowAudit
out["audits"] = [
    {"group_id": a.group_id, "group_name": a.group_name,
     "audit_auth_groups": a.audit_auth_groups,
     "current_audit": a.current_audit, "next_audit": a.next_audit,
     "current_status": a.current_status}
    for a in WorkflowAudit.objects.filter(workflow_id=wf.id)
]

print("###JSON###")
print(json.dumps(out, ensure_ascii=False, separators=(",", ":"), default=str))
