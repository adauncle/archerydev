"""134 dev: 哪些账号登录后能看到「数据库巡检」菜单 + 当前实例清单。"""
from django.contrib.auth import get_user_model

from sql.extensions.sql_inspect.services.perm_guard import (
    is_inspect_admin, visible_instances,
)
from sql.models import Instance, ResourceGroup

U = get_user_model()

print("=" * 72)
print("账号 · 菜单可见性 · 实例可见性")
print("=" * 72)
print("%-22s %-8s %-8s %-8s %-10s %s" % (
    "用户名", "超管", "DBA白名单", "看菜单", "可见实例", "所属组"))
print("-" * 72)

for u in U.objects.filter(is_active=True).order_by("username"):
    admin = is_inspect_admin(u)
    menu = u.is_superuser or u.has_perm("sql_inspect.view_inspecttask")
    n = visible_instances(u).count()
    groups = ",".join(g.name for g in u.groups.all())[:28]
    print("%-22s %-8s %-8s %-8s %-10s %s" % (
        u.username[:22],
        "是" if u.is_superuser else "-",
        "是" if admin else "-",
        "✔ 可见" if menu else "✘ 不可见",
        n,
        groups or "-",
    ))

print()
print("=" * 72)
print("实例清单 (下拉框里就这几个)")
print("=" * 72)
for i in Instance.objects.order_by("id"):
    print("  #%-3s %-24s %s:%s  db_type=%s" % (
        i.id, i.instance_name[:24], i.host, i.port, i.db_type))

print()
print("=" * 72)
print("资源组 → 实例 映射 (非超管用户按这个看得到)")
print("=" * 72)
for g in ResourceGroup.objects.filter(is_deleted=0):
    insts = list(g.instance_set.values_list("id", "instance_name"))
    users = list(g.users_set.values_list("username", flat=True))
    if insts or users:
        print("  %-24s 实例=%s 用户=%s" % (
            g.group_name, insts or "-", users or "-"))
