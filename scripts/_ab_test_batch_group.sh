#!/bin/bash
# A/B 对照: 把 views.py 临时改回"旧版(M2M 当 FK)"写法, 验证新测试确实会失败;
# 再还原, 验证测试恢复全绿。证明因果, 不是碰运气。
set -u
V=/opt/archery/prod/sql/extensions/sql_inspect/views.py
BAK=/tmp/views.py.abtest.bak

cd /opt/archery/prod

cp "$V" "$BAK"

echo "==================== A: 旧版写法 (M2M 当 FK) ===================="
PYTHONIOENCODING=utf-8 venv/bin/python - <<'PYEOF'
import io
p = "/opt/archery/prod/sql/extensions/sql_inspect/views.py"
s = io.open(p, encoding="utf-8").read()
new = '''    visible = list(instances.prefetch_related("resource_group"))
    group_map = {}
    for inst in visible:
        for grp in inst.resource_group.all():
            group_map.setdefault(grp.group_id, []).append(
                {"id": inst.id, "name": inst.instance_name}
            )
    resource_groups = []
    if group_map:
        for group in ResourceGroup.objects.filter(
            group_id__in=list(group_map.keys()), is_deleted=0,
        ).order_by("group_name"):
            resource_groups.append({
                "group_id": group.group_id,
                "group_name": group.group_name,
                "instances": group_map[group.group_id],
            })'''
old = '''    visible = list(instances)
    group_ids = {i.group_id for i in visible if getattr(i, "group_id", None)}
    resource_groups = []
    if group_ids:
        for group in ResourceGroup.objects.filter(
            group_id__in=group_ids, is_deleted=0,
        ).order_by("group_name"):
            resource_groups.append({
                "group_id": group.group_id,
                "group_name": group.group_name,
                "instances": [
                    {"id": i.id, "name": i.instance_name}
                    for i in visible if i.group_id == group.group_id
                ],
            })'''
assert new in s, "没找到新版代码块, 中止"
io.open(p, "w", encoding="utf-8").write(s.replace(new, old))
print("  已临时改回旧版写法")
PYEOF

PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell -c "
from sql.models import ResourceGroup
print('  资源组总数(数据没动):', ResourceGroup.objects.count())
" 2>&1 | tail -2

echo "-- 跑 4 项新测试 (期望 FAIL) --"
PYTHONIOENCODING=utf-8 venv/bin/python -m pytest \
  tests/test_sql_inspect_views.py -k "dropdown" \
  --no-migrations -p no:cacheprovider --no-header -q 2>&1 | tail -20
RC_A=${PIPESTATUS[0]}

echo
echo "==================== B: 还原修复版 ===================="
cp "$BAK" "$V"
echo "  已还原"

echo "-- 跑同样 4 项 (期望 PASS) --"
PYTHONIOENCODING=utf-8 venv/bin/python -m pytest \
  tests/test_sql_inspect_views.py -k "dropdown" \
  --no-migrations -p no:cacheprovider --no-header -q 2>&1 | tail -8
RC_B=${PIPESTATUS[0]}

rm -f "$BAK"
echo
echo "==================== 结论 ===================="
echo "旧版退出码 = $RC_A (非0 = 测试确实抓到了 bug ✅)"
echo "修复版退出码 = $RC_B (0 = 修复后通过 ✅)"
