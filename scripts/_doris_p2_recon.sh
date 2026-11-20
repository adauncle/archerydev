"""110 prod 发布前侦察（只读，不改任何东西）。

检查:
- sql/extensions/ddl_sync/ 是否存在、里面有哪些文件
- 5 个待发布文件的现网 md5（与本地「修复前」基线比对）
- Python / Django 版本
- ddl_sync migration 当前状态
- 现有 DdlSyncPair 清单（数量 / 目标实例 db_type 分布）
- 服务状态

用法: bash /tmp/_doris_p2_recon.sh
"""
set -u
APP=/dbdata/archery_v114_c9236a0
cd "$APP" || exit 1

echo "=== 1. ddl_sync 扩展目录 ==="
if [ -d sql/extensions/ddl_sync ]; then
    echo "存在。"
    find sql/extensions/ddl_sync -maxdepth 2 -type f \( -name "*.py" -o -name "*.html" \) | sort | head -40
else
    echo "!!! 不存在 sql/extensions/ddl_sync —— 生产可能没部署这个扩展"
fi

echo
echo "=== 2. 待发布文件现网 md5 ==="
for f in \
    sql/extensions/ddl_sync/models.py \
    sql/extensions/ddl_sync/forms.py \
    sql/extensions/ddl_sync/services/sync_trigger.py \
    sql/extensions/ddl_sync/templates/ddl_sync/pair_form.html \
    sql/extensions/ddl_sync/templates/ddl_sync/pair_detail.html \
    sql/extensions/ddl_sync/migrations/0005_ddlsyncpair_target_table_prefix_and_more.py
do
    if [ -f "$f" ]; then
        printf "  %s  %s\n" "$(md5sum "$f" | cut -d' ' -f1)" "$f"
    else
        printf "  MISSING                              %s\n" "$f"
    fi
done

echo
echo "=== 3. migration 目录 ==="
ls -1 sql/extensions/ddl_sync/migrations/ 2>/dev/null || echo "  (无 migrations 目录)"

echo
echo "=== 4. 运行时版本 ==="
venv/bin/python -V 2>&1
venv/bin/python -c "import django;print('Django', django.get_version())" 2>&1 | tail -1

echo
echo "=== 5. ddl_sync migration 状态 ==="
PYTHONIOENCODING=utf-8 venv/bin/python manage.py showmigrations ddl_sync 2>&1 | tail -12

echo
echo "=== 6. 现有 DdlSyncPair 清单 ==="
cat > /tmp/_p2_pairs.py <<'PYEOF'
import os, sys
sys.path.insert(0, os.getcwd())
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "archery.settings")
import django
django.setup()
from sql.extensions.ddl_sync.models import DdlSyncPair, DdlSyncTable, DdlSyncHistory
from sql.models import Instance
qs = DdlSyncPair.objects.all()
print("pair 总数 =", qs.count())
for p in qs.order_by("id"):
    print("  id=%-4s name=%-28s src=(%s,%s) tgt=(%s,%s db_type=%s) mode=%s enabled=%s prefix=%r" % (
        p.id, p.name, p.source_instance_id, p.source_db,
        p.target_instance_id, p.target_db, p.target_instance.db_type,
        p.sync_mode, p.enabled, p.target_table_prefix))
print("有 Doris 目标的 pair 数 =", sum(1 for p in qs if p.target_instance.db_type == "doris"))
print("DdlSyncTable 总数 =", DdlSyncTable.objects.count())
print("DdlSyncHistory 总数 =", DdlSyncHistory.objects.count())
print("Instance 总数 =", Instance.objects.count())
for i in Instance.objects.filter(db_type="doris"):
    print("  doris 实例: id=%s name=%s %s:%s" % (i.id, i.instance_name, i.host, i.port))
PYEOF
cat /tmp/_p2_pairs.py | PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell 2>&1 | grep -v "objects imported automatically"

echo
echo "=== 7. 服务状态 ==="
systemctl is-active archery-v114-gunicorn
systemctl is-active archery-v114-qcluster
systemctl show archery-v114-gunicorn -p ActiveEnterTimestamp
