# -*- coding: utf-8 -*-
"""110 prod 数据导出工单 perm 分配脚本 (DBA-bug 23 follow-up)
跑法:  cd /dbdata/archery_v114_c9236a0
        source .env 2>/dev/null
        export CAS_SERVER_URL='https://cas.example.com' CAS_VERSION='3'
        venv/bin/python3.9 sql/extensions/sqlexport/migrate_perm_2026_10_10.py

写操作:
1. AuthGroup 6 (研发组长) 加 group permissions: sql_review + menu_sqlexportworkflow
2. AuthGroup 15 (副总) 加 group permissions: sql_review + menu_sqlexportworkflow
3. AuthGroup 3 (DBA) 加 group permissions: menu_sqlexportworkflow
4. AuthGroup 18 (全量工单查看组) 加 group permissions: sql_review + menu_sqlexportworkflow

读操作 (verify):
- 打印每个 AuthGroup + members + 关键 perm 状态
- 模拟 wf#6 审批流程 superuser / 副总 lisp / 研发组长 archery
"""
import os, sys, logging
# 加 BASE_DIR (archery settings 所在目录) 到 sys.path, 让 import archery.settings 工作
# __file__ = <BASE_DIR>/sql/extensions/sqlexport/migrate_perm_2026_10_10.py
# 上 3 层到 BASE_DIR (sql/extensions/sqlexport -> sql/extensions -> sql -> BASE_DIR)
_BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
sys.path.insert(0, _BASE_DIR)
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "archery.settings")
import django; django.setup()
print(f"[info] BASE_DIR={_BASE_DIR}")

from django.contrib.auth.models import Group as AuthGroup, Permission as AuthPerm
from sql.models import Users, SqlExportWorkflow, WorkflowAudit
from common.utils.const import WorkflowType, WorkflowAction

logger = logging.getLogger("default")


def get_perm(codename):
    return AuthPerm.objects.filter(content_type__app_label="sql", codename=codename).first()


def ensure_group_perm(group_id, codename):
    try:
        g = AuthGroup.objects.get(id=group_id)
    except AuthGroup.DoesNotExist:
        print(f"  [WARN] AuthGroup id={group_id} 不存在, 跳过 (134 dev 演练环境可能没建, 110 prod 有)")
        return False
    perm = get_perm(codename)
    if not perm:
        print(f"  [WARN] perm sql.{codename} 不存在, 跳过")
        return False
    if g.permissions.filter(id=perm.id).exists():
        print(f"  [SKIP] {g.name!r} (id={group_id}) 已有 {codename}")
        return False
    g.permissions.add(perm)
    print(f"  [ADD]  {g.name!r} (id={group_id}) + {codename}")
    return True


def show_group_state(group_id):
    try:
        g = AuthGroup.objects.get(id=group_id)
    except AuthGroup.DoesNotExist:
        print(f"  [WARN] AuthGroup id={group_id} 不存在, 跳过")
        return
    members = g.user_set.count()
    perms = sorted([f"{p.content_type.app_label}.{p.codename}" for p in g.permissions.all()])
    relevant = [p for p in perms if "sqlexport" in p or "sql_review" in p or "menu_sqlexportworkflow" in p]
    print(f"  group {g.id} {g.name!r}: {members} members, sqlexport 相关 perm = {relevant}")


def main():
    print("=" * 90)
    print("110 prod 数据导出工单 perm 分配 - 写操作")
    print("=" * 90)

    print("\n=== 1. AuthGroup 6 (研发组长) 加 perm ===")
    ensure_group_perm(6, "sql_review")
    ensure_group_perm(6, "menu_sqlexportworkflow")

    print("\n=== 2. AuthGroup 15 (副总) 加 perm ===")
    ensure_group_perm(15, "sql_review")
    ensure_group_perm(15, "menu_sqlexportworkflow")

    print("\n=== 3. AuthGroup 3 (DBA) 加 menu_sqlexportworkflow ===")
    ensure_group_perm(3, "menu_sqlexportworkflow")

    print("\n=== 4. AuthGroup 18 (全量工单查看组) 加 perm ===")
    ensure_group_perm(18, "sql_review")
    ensure_group_perm(18, "menu_sqlexportworkflow")

    print("\n" + "=" * 90)
    print("Verify 写完后状态")
    print("=" * 90)
    for gid in [3, 6, 15, 18]:
        print()
        show_group_state(gid)

    print("\n" + "=" * 90)
    print("审批模拟验证 - wf#6 (audit_auth_groups=6,15)")
    print("=" * 90)
    from sql.utils.workflow_audit import get_auditor

    wf = SqlExportWorkflow.objects.filter(id=6).first()
    if not wf:
        print("  [SKIP] wf#6 不存在, 跳过审批模拟")
        return

    audit = WorkflowAudit.objects.filter(workflow_id=6, workflow_type=4).first()
    print(f"\n  wf#6: user={wf.user_name!r} status={wf.status} group_id={wf.group_id}")
    print(f"  audit: current_audit={audit.current_audit} next_audit={audit.next_audit} current_status={audit.current_status}")
    print(f"  audit_auth_groups={audit.audit_auth_groups}")

    for username in ["archery", "dba", "lisp"]:
        u = Users.objects.filter(username=username, is_active=True).first()
        if not u:
            print(f"\n  [{username}] user 不存在或 inactive, 跳过")
            continue
        in_group_6 = u.groups.filter(id=6).exists()
        in_group_15 = u.groups.filter(id=15).exists()
        has_sql_review = u.has_perm("sql.sql_review")
        has_menu = u.has_perm("sql.menu_sqlexportworkflow")
        is_super = u.is_superuser

        try:
            auditor = get_auditor(workflow=wf, workflow_type=WorkflowType.SQL_EXPORT)
            auditor.get_review_info()
            auditor.can_operate(WorkflowAction.PASS, u)
            can_review = True
            err_msg = ""
        except Exception as e:
            can_review = False
            err_msg = str(e)[:80]

        print(f"\n  [{username}] super={is_super} in_g6={in_group_6} in_g15={in_group_15} "
              f"sql_review={has_sql_review} menu={has_menu} can_review={can_review}")
        if not can_review and not is_super:
            print(f"    原因: {err_msg}")

    print("\n=== 分配完成 ===")


if __name__ == "__main__":
    main()
