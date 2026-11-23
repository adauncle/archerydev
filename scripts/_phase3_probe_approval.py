# -*- coding: utf-8 -*-
"""110 prod 只读 —— Phase 3 新建「prod core for Doris」审批组所需的模板数据。

查:
  1. 全部 ResourceGroup (命名风格 / group_id 下一个可用值)
  2. 全部 WorkflowAuditSetting (审批流配置 —— 新组必须配这个, 否则 create_audit 抛异常)
  3. group 22 的完整配置 + 成员 (照着复制)
"""
import subprocess
import sys

HOST = "root@172.20.2.110"
ROOT = "/dbdata/archery_v114_c9236a0"

CODE = r'''
from sql.models import ResourceGroup, Users, WorkflowAuditSetting

print("=== 全部 ResourceGroup ===")
for g in ResourceGroup.objects.all().order_by("group_id"):
    print("  id=%-4s name=%-32s parent=%s level=%s sort=%s deleted=%s" % (
        g.group_id, g.group_name, g.group_parent_id, g.group_level, g.group_sort, g.is_deleted))

print("")
print("=== 全部 WorkflowAuditSetting (审批流配置) ===")
for s in WorkflowAuditSetting.objects.all().order_by("group_id", "workflow_type"):
    print("  group_id=%-4s group_name=%-32s workflow_type=%-3s audit_auth_groups=%r" % (
        s.group_id, s.group_name, s.workflow_type, s.audit_auth_groups))

print("")
print("=== group 22 详情 (照着建的模板) ===")
g22 = ResourceGroup.objects.filter(group_id=22).first()
if g22:
    print("  group_id=%s name=%r parent=%s level=%s sort=%s" % (
        g22.group_id, g22.group_name, g22.group_parent_id, g22.group_level, g22.group_sort))
    print("  ding_webhook=%r" % g22.ding_webhook)
    print("  feishu_webhook=%r" % g22.feishu_webhook)
    print("  qywx_webhook=%r" % g22.qywx_webhook)
    # 组成员 (Users.resource_group M2M)
    try:
        us = g22.users.all()
        print("  成员(%d): %s" % (us.count(), [(u.username, u.display) for u in us]))
    except Exception as e:
        print("  成员查询失败: %s" % e)
else:
    print("  !! group 22 不存在")

print("")
print("=== 下一个可用的 group_id ===")
max_id = ResourceGroup.objects.order_by("-group_id").first()
print("  当前最大 group_id = %s -> 新组建议用 %s" % (
    max_id.group_id if max_id else 0, (max_id.group_id + 1) if max_id else 1))

print("")
print("=== Users 的 resource_group 关联字段 ===")
f = [x.name for x in Users._meta.get_fields() if x.many_to_many or x.name == "resource_group"]
print("  Users 多对多/相关字段: %s" % f)
'''

assert "'" not in CODE, "CODE 里不能出现单引号"

remote = "cd %s && echo '%s' | PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell" % (ROOT, CODE)

r = subprocess.run(
    ["ssh", "-o", "StrictHostKeyChecking=no", HOST, remote],
    capture_output=True, timeout=300,
)
sys.stdout.write(r.stdout.decode("utf-8", errors="replace"))
err = r.stderr.decode("utf-8", errors="replace")
if err.strip():
    sys.stderr.write(err[:3000])
print("__RC__=%d" % r.returncode)
