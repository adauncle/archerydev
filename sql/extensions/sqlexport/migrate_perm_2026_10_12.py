# -*- coding: utf-8 -*-
"""v0.9 (DBA-bug 33) 数据导出工单 perm 分配脚本

CUSTOM-MODIFIED: v0.9 数据导出工单 (DBA-bug 33) sql.sqlexport_view_all perm 分配 @ 2026-10-12 @ mavis
关联: docs/changelogs/2026-10-12_v0.9-list-view-perm.md
业务: 10/12 15:36 阿达叔叔拍板"默认只看自己, 想看全量通过权限菜单分配"
       新加 sql.sqlexport_view_all perm, admin 后台可分配

跑法:
  cd /dbdata/archery_v114_c9236a0
  source .env
  export CAS_SERVER_URL='https://cas.example.com' CAS_VERSION='3'
  venv/bin/python3.9 sql/extensions/sqlexport/migrate_perm_2026_10_12.py

实战 (10/12 16:30):
  - 110 prod migration 0007 自动创建 sql.sqlexport_view_all perm
  - 本脚本 idempotent 重跑安全, 缺啥补啥
  - DBA 业务实战: 默认所有人看不到全部, 阿达叔叔想给 AuthGroup 3 (DBA) 配 perm
    或者直接 admin 后台给指定 user 配
"""
import os
import sys

# 跑在 manage.py shell 同等环境
_BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
sys.path.insert(0, _BASE_DIR)
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "archery.settings")

import django

django.setup()

from django.contrib.auth.models import Group as AuthGroup
from django.contrib.auth.models import Permission


def main():
    print("=" * 90)
    print("v0.9 (DBA-bug 33) 数据导出工单 perm 分配脚本")
    print("=" * 90)

    # 1. 拿 sql.sqlexport_view_all perm
    perm = Permission.objects.filter(codename="sqlexport_view_all").first()
    if not perm:
        print("  ✗ sql.sqlexport_view_all perm 不存在!")
        print("    必先跑 migration 0007: python manage.py migrate sql 0007")
        sys.exit(1)
    print(f"  ✓ sql.sqlexport_view_all perm id={perm.id} name={perm.name!r}")

    # 2. 110 prod 默认给 AuthGroup 3 (DBA) 配 perm (DBA 工具台需要看全)
    #    阿达叔叔可以编辑这个 list 改成其他 group
    TARGET_GROUP_IDS = [
        3,  # DBA 业务实战: 110 prod DBA 组
        # 18,  # (可选) 全量工单查看组, v0.7.2 已加 menu_sqlexportworkflow
    ]

    print(f"\n=== 给 {len(TARGET_GROUP_IDS)} 个 AuthGroup 配 perm ===")
    for gid in TARGET_GROUP_IDS:
        g = AuthGroup.objects.filter(id=gid).first()
        if not g:
            print(f"  ⚠ AuthGroup id={gid} 不存在, 跳过")
            continue
        if g.permissions.filter(id=perm.id).exists():
            print(f"  SKIP AuthGroup {g.id} ({g.name}): 已有 perm")
        else:
            g.permissions.add(perm)
            print(f"  ✓ ADD AuthGroup {g.id} ({g.name}): 加 perm sql.sqlexport_view_all")

    # 3. 列出所有 AuthGroup perm 状态
    print(f"\n=== 所有 AuthGroup 跟 sql.sqlexport_view_all 关联 ===")
    groups_with_perm = AuthGroup.objects.filter(permissions=perm)
    for g in groups_with_perm:
        member_count = g.user_set.count()
        print(f"  AuthGroup {g.id} ({g.name}): {member_count} members")
    if not groups_with_perm.exists():
        print("  (无任何 AuthGroup 有此 perm)")

    print("\n=== 实战后续 ===")
    print("  1. 阿达叔叔 admin 后台: http://prodarchery.ahggwl.com:9123/admin/auth/user/")
    print("  2. 选目标 user (例如 dba/archery) → User permissions → 加 'sql | sqlexport workflow | 可以查看所有数据导出工单'")
    print("  3. 或者本脚本编辑 TARGET_GROUP_IDS 加 group, 重跑分配整组 perm")
    print("  4. 实战建议: 先给 DBA 业务组 (AuthGroup 3) + 阿达叔叔自己配, 其他人默认只看自己")
    print("  5. 不动铃铛 logic: 铃铛 Audit.todo() 跨 wf_type 通用, 审批人铃铛通知不受 view perm 影响")
    print("\n=== v0.9 perm 分配完成 ===")


if __name__ == "__main__":
    main()
