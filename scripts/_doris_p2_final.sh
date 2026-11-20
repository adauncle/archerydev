#!/bin/bash
# 110 prod 发布后独立复核 + 暂存区清理（只读复核, 清理只删 /tmp 暂存物）
set -u
ROOT=/dbdata/archery_v114_c9236a0
cd "$ROOT" || exit 1
PY=$ROOT/venv/bin/python

echo "=== 1. 现网文件 md5（应等于新版）==="
for f in \
    sql/extensions/ddl_sync/models.py \
    sql/extensions/ddl_sync/forms.py \
    sql/extensions/ddl_sync/services/sync_trigger.py \
    sql/extensions/ddl_sync/templates/ddl_sync/pair_form.html \
    sql/extensions/ddl_sync/templates/ddl_sync/pair_detail.html \
    sql/extensions/ddl_sync/migrations/0005_ddlsyncpair_target_table_prefix_and_more.py
do
    printf "  %s  %s\n" "$(md5sum "$f" | cut -d' ' -f1)" "$f"
done

echo
echo "=== 2. migration 状态 ==="
PYTHONIOENCODING=utf-8 "$PY" manage.py showmigrations ddl_sync 2>&1 | tail -8

echo
echo "=== 3. makemigrations --check（不应有遗漏迁移）==="
PYTHONIOENCODING=utf-8 "$PY" manage.py makemigrations --check --dry-run ddl_sync 2>&1 | tail -3

echo
echo "=== 4. 库对现状（应 19 个 / 0 个 Doris 目标）==="
cat > /tmp/_p2_final.py <<'PYEOF'
import os, sys
sys.path.insert(0, os.getcwd())
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "archery.settings")
import django
django.setup()
from sql.extensions.ddl_sync.models import DdlSyncPair, DdlSyncTable, DdlSyncHistory
from sql.models import Instance
qs = DdlSyncPair.objects.all()
print("pair 总数 =", qs.count())
print("Doris 目标库对 =", sum(1 for p in qs if p.target_instance.db_type == "doris"))
print("库简称非空的库对 =", [p.id for p in qs if (p.target_table_prefix or "").strip()])
print("DdlSyncTable 总数 =", DdlSyncTable.objects.count())
print("表级覆盖非空 =", [t.id for t in DdlSyncTable.objects.all() if (t.target_table_name or "").strip()])
print("DdlSyncHistory 总数 =", DdlSyncHistory.objects.count())
for i in Instance.objects.filter(db_type="doris"):
    print("  doris 实例: id=%s name=%s %s:%s" % (i.id, i.instance_name, i.host, i.port))
PYEOF
cat /tmp/_p2_final.py | PYTHONIOENCODING=utf-8 "$PY" manage.py shell 2>&1 | grep -v "objects imported automatically" | grep -v "import local settings"

echo
echo "=== 5. 服务 + HTTP ==="
systemctl is-active archery-v114-gunicorn
systemctl is-active archery-v114-qcluster
systemctl show archery-v114-gunicorn -p ActiveEnterTimestamp
for u in /login/ /gh_ost/; do
  echo "  $u -> $(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:9123$u")"
done

echo
echo "=== 6. 备份目录（保留, 供回滚）==="
ls -la "$ROOT/_bak_doris_sync_pre_push_20261120/sql/extensions/ddl_sync/" 2>/dev/null | head -8

echo
echo "=== 7. 清理暂存区（只删 /tmp 里的本次暂存物）==="
rm -rf /tmp/_doris_p2_stage_20261120
rm -f /tmp/_doris_p2_diag.sh /tmp/_p2_final.py /tmp/_p2_pairs.py /tmp/_doris_p2_recon.sh
echo "  已清理 /tmp 暂存区"
ls -d /tmp/_doris_p2_stage_20261120 2>/dev/null || echo "  确认: 暂存区已不存在"

echo
echo "=== 8. 最近的异常日志（发布后 10 分钟）==="
journalctl -u archery-v114-gunicorn --since "-10min" --no-pager 2>/dev/null | grep -iE "traceback|error|exception" | tail -10 || echo "  (无)"
journalctl -u archery-v114-qcluster --since "-10min" --no-pager 2>/dev/null | grep -iE "traceback|error|exception" | tail -10 || echo "  (无)"
