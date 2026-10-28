"""Archery 审批流配置体检 —— 找出「配了流程但没人能审」的哑巴节点

## 为什么需要这个工具

Archery 的审批按钮判定 (`sql/utils/workflow_audit.py::Audit.can_review`) 要连过三道门:

  1. 工单处于待审核 (audit.current_status == WAITING)
  2. 用户是【工单所在资源组】∩【当前审批节点权限组】的人
     (`sql/utils/resource_group.py::auth_group_users`)
  3. 用户持有对应的 **模型权限**:
     - 查询权限申请 (type=1) -> sql.query_review
     - SQL 上线申请  (type=2) -> sql.sql_review
     - 数据归档申请  (type=3) -> sql.archive_review
     - 数据导出申请  (type=4) -> sql.sql_review  (v0.7 DBA-bug 24: sqlexport_review perm 压根没建, 复用 sql_review)

第 1、2 门在「工单审核流配置」页面配流程时就保证了; **第 3 门是另一套东西**
(Django 权限组在 admin 后台 `/admin/auth/group/` 单独授权), 配流程时**没有任何提示**。

结果: 流程配得漂漂亮亮, 但节点上的权限组没对应的 review 权限 -> 按钮不显示 -> 工单卡死。

## 真实案例

2026-10-28: `prod bigdata 查询` 组的查询权限申请, 审批流 bd->DBA,
DBA 组的 bd 组(`sql.query_review` 缺失)是第一节点, 结果申请人不显示「审核通过」按钮,
工单卡住无人能审 (apply#129)。

## 怎么用

    cd <app_dir> && venv/bin/python manage.py shell < scripts/check_audit_flow_perms.py

输出三段:
  A) 节点权限组缺 review 模型权限   -> 去 admin 后台给该组补 perm (立即生效)
  B) 节点权限组在该资源组没有活跃用户 -> 流程能流转但节点无人可审
  C) 僵尸配置 (资源组/权限组已不存在) -> 建议清理

## 只读

本脚本只做 SELECT, 不写任何数据。
"""

from django.contrib.auth.models import Group, Permission

from sql.models import ResourceGroup, WorkflowAudit, WorkflowAuditSetting

# workflow_type -> (app_label, review 权限 codename, 中文名)
REVIEW_PERM = {
    1: ("sql", "query_review", "查询权限申请"),
    2: ("sql", "sql_review", "SQL 上线申请"),
    3: ("sql", "archive_review", "数据归档申请"),
    4: ("sql", "sql_review", "数据导出申请"),
}


def _nodes():
    """产出 (setting, Django Group, 资源组, 是否缺 perm, 组内人数)"""
    rows = []
    for st in WorkflowAuditSetting.objects.order_by("workflow_type", "group_id"):
        app, codename, label = REVIEW_PERM.get(st.workflow_type, (None, None, None))
        if not codename:
            continue
        perm = Permission.objects.filter(
            content_type__app_label=app, codename=codename).first()
        rg = ResourceGroup.objects.filter(group_id=st.group_id).first()
        for gid in (st.audit_auth_groups or "").split(","):
            gid = gid.strip()
            if not gid:
                continue
            g = Group.objects.filter(id=gid).first()
            rows.append((st, g, rg, perm, codename))
    return rows


def main():
    rows = _nodes()
    missing_perm, empty_group, dead = [], [], []

    for st, g, rg, perm, codename in rows:
        if g is None:
            dead.append((st, None, "权限组 id=%s 不存在" % st.audit_auth_groups))
            continue
        if rg is None:
            dead.append((st, g, "资源组 %s 不存在" % st.group_name))
            continue
        has = perm is not None and perm in g.permissions.all()
        n_in = rg.users_set.filter(groups__name__in=[g.name], is_active=1).count()
        if not has:
            missing_perm.append((st, g, codename))
        elif n_in == 0:
            empty_group.append((st, g))

    print("=" * 78)
    print("A) 节点权限组【缺】review 模型权限  -> 后台 /admin/auth/group/<id>/change/ 补上即生效")
    print("=" * 78)
    if not missing_perm:
        print("  (无)")
    for st, g, codename in missing_perm:
        print("  type=%s %-24s 节点组=%-12s 缺 sql.%s"
              % (st.workflow_type, st.group_name[:22], g.name, codename))
    print("  合计 %d 条" % len(missing_perm))

    print()
    print("=" * 78)
    print("B) 节点权限组在该资源组【没有活跃用户】 -> 流程能流转但节点无人能审")
    print("=" * 78)
    if not empty_group:
        print("  (无)")
    for st, g in empty_group:
        print("  type=%s %-24s 节点组=%-12s"
              % (st.workflow_type, st.group_name[:22], g.name))
    print("  合计 %d 条" % len(empty_group))

    print()
    print("=" * 78)
    print("C) 僵尸配置 (资源组 / 权限组已不存在) -> 建议清理")
    print("=" * 78)
    if not dead:
        print("  (无)")
    for st, g, why in dead:
        print("  type=%s %-24s %s" % (st.workflow_type, st.group_name[:22], why))
    print("  合计 %d 条" % len(dead))

    # 当前有多少待审核工单正卡在哑巴节点上
    hit = []
    for st, g, codename in missing_perm:
        n = WorkflowAudit.objects.filter(
            current_status=0, workflow_type=st.workflow_type,
            group_id=st.group_id, current_audit=str(g.id)).count()
        if n:
            hit.append((st, g, n))
    print()
    print("=" * 78)
    print("D) 当前正卡在哑巴节点上的待审核工单")
    print("=" * 78)
    if not hit:
        print("  (无)")
    for st, g, n in hit:
        print("  ★ %s / type=%s / 节点组=%s : %s 条" % (st.group_name, st.workflow_type, g.name, n))
    print("  合计 %s 条" % sum(n for _, _, n in hit))

    print()
    print("CHECK_DONE (只读, 未修改任何数据)")


main()
