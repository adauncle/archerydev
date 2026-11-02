# -*- coding: utf-8 -*-
"""DBA-bug 53: 134 dev 造「多候选」现场 (复刻 110 prod 实例「ETC-本地查询」拓扑)。

现场:
    实例 "b53 ETC-本地查询"  (克隆 instance #1 的连接参数, 指向同一个真实 MySQL)

    资源组 (按创建顺序 => group_id 升序):
      A "b53 prod 业务部"                  type=4 -> b53 大数据组
      B "b53 prod bigdata 查询"            type=4 -> b53 大数据组
      C "b53 prod core for etc 本地查询"   type=4 -> b53 研发组长组 -> b53 副总组
      D "b53 prod 无审流组"                 (不配 type=4)

    老逻辑 (按 group_id 升序取【第一个】配了 type=4 的组) -> 必然选 A
      -> 审批流走成「b53 大数据组」(组里只有 1 个人) = 110 prod 的真实症状。
    新逻辑:
      - 候选列出来让人选 (提交页下拉 / API)
      - 默认选名字与实例最匹配的 C (「ETC」+「本地查询」两个词都命中)
      - 后端校验合法性, 不指定就明确报错

跑法 (134 dev):
    cd /opt/archery/prod && PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell < /tmp/_b53_setup.py
"""
from django.contrib.auth.models import Group as AuthGroup
from django.contrib.auth.models import Permission

from common.utils.const import WorkflowType
from sql.models import (
    Instance,
    InstanceTag,
    ResourceGroup,
    Users,
    WorkflowAuditSetting,
)

PREFIX = "b53 "
INST_NAME = "b53 ETC-本地查询"
U_SUB = "b53_sub"
U_BIG = "b53_big"
U_LEAD = "b53_lead"
U_VICE = "b53_vice"
PWD = "b53_test_pwd_2026"


def cleanup():
    """先清干净, 保证可重复执行"""
    print("--- 清理旧现场 ---")
    # 工单 / 审批
    from sql.models import SqlExportWorkflow, WorkflowAudit, WorkflowAuditDetail, WorkflowLog

    for wf in SqlExportWorkflow.objects.filter(title__startswith="b53 "):
        for a in WorkflowAudit.objects.filter(workflow_id=wf.id):
            WorkflowAuditDetail.objects.filter(audit_id=a.audit_id).delete()
            WorkflowLog.objects.filter(audit_id=a.audit_id).delete()
            a.delete()
        wf.delete()
    print("  清理导出工单 %d 条" % SqlExportWorkflow.objects.filter(
        title__startswith="b53 ").count())

    WorkflowAuditSetting.objects.filter(group_name__startswith=PREFIX).delete()
    for inst in Instance.objects.filter(instance_name__startswith=PREFIX):
        inst.resource_group.clear()
        inst.instance_tag.clear()
        inst.delete()
    for g in ResourceGroup.objects.filter(group_name__startswith=PREFIX):
        g.users_set.clear()
        g.delete()
    for g in AuthGroup.objects.filter(name__startswith=PREFIX):
        g.user_set.clear()
        g.permissions.clear()
        g.delete()
    for u in Users.objects.filter(username__startswith="b53_"):
        u.groups.clear()
        u.resource_group.clear()
        u.delete()
    print("  清理完成")


def perm(codename):
    p = Permission.objects.filter(codename=codename).first()
    if not p:
        raise SystemExit("权限 %s 不存在!" % codename)
    return p


cleanup()

print("=" * 74)
print("创建现场")
print("=" * 74)

# ---------- 权限组 (AuthGroup = django.contrib.auth.models.Group) ----------
ag_submit = AuthGroup.objects.create(name=PREFIX + "提交组")
ag_big = AuthGroup.objects.create(name=PREFIX + "大数据组")
ag_lead = AuthGroup.objects.create(name=PREFIX + "研发组长组")
ag_vice = AuthGroup.objects.create(name=PREFIX + "副总组")

ag_submit.permissions.add(perm("sqlexport_submit"))
for g in (ag_big, ag_lead, ag_vice):
    g.permissions.add(perm("sql_review"))

# ---------- 用户 ----------
u_sub = Users.objects.create_user(
    username=U_SUB, password=PWD, email="b53_sub@test.local", display="b53 提交人")
u_big = Users.objects.create_user(
    username=U_BIG, password=PWD, email="b53_big@test.local", display="b53 大数据")
u_lead = Users.objects.create_user(
    username=U_LEAD, password=PWD, email="b53_lead@test.local", display="b53 研发组长")
u_vice = Users.objects.create_user(
    username=U_VICE, password=PWD, email="b53_vice@test.local", display="b53 副总")

u_sub.groups.add(ag_submit)
u_big.groups.add(ag_big)
u_lead.groups.add(ag_lead)
u_vice.groups.add(ag_vice)

# ---------- 资源组 (创建顺序 = group_id 升序) ----------
grp_a = ResourceGroup.objects.create(group_name=PREFIX + "prod 业务部")
grp_b = ResourceGroup.objects.create(group_name=PREFIX + "prod bigdata 查询")
grp_c = ResourceGroup.objects.create(group_name=PREFIX + "prod core for etc 本地查询")
grp_d = ResourceGroup.objects.create(group_name=PREFIX + "prod 无审流组")

# ---------- 实例 (克隆 instance #1 的连接) ----------
src = Instance.objects.get(id=1)
inst = Instance.objects.create(
    instance_name=INST_NAME,
    type=src.type, db_type=src.db_type, host=src.host, port=src.port,
    user=src.user, password=src.password, charset=src.charset,
)
tag = InstanceTag.objects.get_or_create(
    tag_code="can_read", defaults=dict(tag_name="可读", active=True))[0]
inst.instance_tag.add(tag)
# ⚠️ 必须先 clear() 再 add():
#    134 dev 的 sql_instance_resource_group 里有历史孤儿行 (指向早已删除的实例),
#    新实例复用了被删掉的 id -> 旧的资源组关联会"复活"。clear() 把它洗掉。
inst.resource_group.clear()
inst.resource_group.add(grp_a, grp_b, grp_c, grp_d)

# 第二个实例: 只关联"没配 type=4"的组 -> 0 候选
# 用途: 验证提交页的红色告警 + 禁用提交按钮 (这两样只有 JS 会渲染, 服务端不渲染)
inst2 = Instance.objects.create(
    instance_name="b53 无审流实例",
    type=src.type, db_type=src.db_type, host=src.host, port=src.port,
    user=src.user, password=src.password, charset=src.charset,
)
inst2.instance_tag.add(tag)
inst2.resource_group.clear()
inst2.resource_group.add(grp_d)
u_sub.resource_group.add(grp_d)

# 提交人放进 C 组 -> 他能看见这个实例 (user_instances 走 ResourceGroup.users)
u_sub.resource_group.add(grp_c)
# 审批人也要在 C 组里: AuditV2.can_operate 要求「既在当前审批权限组、又在该工单的资源组内」
u_lead.resource_group.add(grp_c)
u_vice.resource_group.add(grp_c)

# ---------- type=4 审批流配置 ----------
WorkflowAuditSetting.objects.create(
    workflow_type=WorkflowType.SQL_EXPORT, group_id=grp_a.group_id,
    group_name=grp_a.group_name, audit_auth_groups=str(ag_big.id),
)
WorkflowAuditSetting.objects.create(
    workflow_type=WorkflowType.SQL_EXPORT, group_id=grp_b.group_id,
    group_name=grp_b.group_name, audit_auth_groups=str(ag_big.id),
)
WorkflowAuditSetting.objects.create(
    workflow_type=WorkflowType.SQL_EXPORT, group_id=grp_c.group_id,
    group_name=grp_c.group_name,
    audit_auth_groups="%s,%s" % (ag_lead.id, ag_vice.id),
)
# grp_d 故意不配 -> 必须在候选外

print()
print("实例: %s (id=%s) host=%s:%s user=%s" % (
    inst.instance_name, inst.id, inst.host, inst.port, inst.user))
print()
print("资源组:")
for g in (grp_a, grp_b, grp_c, grp_d):
    has = WorkflowAuditSetting.objects.filter(
        workflow_type=WorkflowType.SQL_EXPORT, group_id=g.group_id).first()
    flow = ""
    if has:
        names = []
        for aid in has.audit_auth_groups.split(","):
            names.append(AuthGroup.objects.get(id=int(aid)).name)
        flow = " -> ".join(names)
    print("  id=%-3s %-38s type4=%-4s 审批流=%s" % (
        g.group_id, g.group_name, "有" if has else "无", flow or "-"))
print()
print("权限组:")
for g in (ag_submit, ag_big, ag_lead, ag_vice):
    print("  id=%-3s %-22s 成员=%s" % (
        g.id, g.name, list(g.user_set.values_list("username", flat=True))))

# ---------- 用新代码算一遍候选, 顺便自检 ----------
print()
print("=" * 74)
print("候选自检 (新代码 list_export_group_candidates)")
print("=" * 74)
from sql.utils.sql_export import list_export_group_candidates, resolve_export_group
from sql.utils.sql_export import ExportGroupError

cands = list_export_group_candidates(inst)
for c in cands:
    print("  group_id=%-3s %-38s score=%s 审批流=%s" % (
        c["group_id"], c["group_name"], c["score"], c["audit_flow"]))

# 老逻辑复刻 (逐字抄 HEAD 版 views.py 的选组逻辑)
def flow_names(group_id):
    s = WorkflowAuditSetting.objects.filter(
        workflow_type=WorkflowType.SQL_EXPORT, group_id=group_id).first()
    if not s:
        return "-"
    names = []
    for aid in [x for x in (s.audit_auth_groups or "").split(",") if x.strip()]:
        try:
            names.append(AuthGroup.objects.get(id=int(aid)).name)
        except Exception:
            names.append("id=%s" % aid)
    return " -> ".join(names)


old = None
for g in inst.resource_group.filter(is_deleted=0).order_by("group_id"):
    if WorkflowAuditSetting.objects.filter(
            workflow_type=WorkflowType.SQL_EXPORT, group_id=g.group_id).exists():
        old = g
        break
print()
print("老逻辑(按 group_id 升序取第一个配了 type=4 的组) 会选: id=%s %s  (审批流=%s)" % (
    old.group_id, old.group_name, flow_names(old.group_id)))
print("新逻辑默认选 (score 最高): id=%s %s" % (cands[0]["group_id"], cands[0]["group_name"]))
try:
    resolve_export_group(inst, None)
    print("新逻辑不指定 -> 没有报错 (不该发生!)")
except ExportGroupError as e:
    print("新逻辑不指定 -> 明确报错: %s" % e)

print()
print("提交人账号: %s / %s" % (U_SUB, PWD))
print("SCENE READY")
