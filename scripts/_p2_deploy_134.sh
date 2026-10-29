#!/bin/bash
# 134 dev: Phase 2 迁移 + 定时采集注册 + 基本检查
cd /opt/archery/prod
PY=venv/bin/python
export PYTHONIOENCODING=utf-8

echo "=== 1) 迁移状态检查 (makemigrations --check) ==="
$PY manage.py makemigrations --check --dry-run sql_inspect 2>&1 | tail -5
echo "rc=$?"

echo
echo "=== 2) 应用迁移 0003 ==="
$PY manage.py migrate sql_inspect 2>&1 | tail -12

echo
echo "=== 3) showmigrations ==="
$PY manage.py showmigrations sql_inspect 2>&1 | tail -8

echo
echo "=== 4) 新表是否建好 ==="
$PY - <<'PYEOF'
import os, sys, django
sys.path.insert(0, '/opt/archery/prod')
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'archery.settings')
django.setup()
from django.db import connection
with connection.cursor() as c:
    c.execute("SHOW TABLES LIKE 'ext_inspect_metric'")
    print("ext_inspect_metric exists:", bool(c.fetchall()))
    c.execute("SHOW COLUMNS FROM ext_inspect_metric")
    cols = [r[0] for r in c.fetchall()]
    print("columns(%d):" % len(cols), ", ".join(cols))
PYEOF

echo
echo "=== 5) 注册定时指标采集 ==="
$PY manage.py sync_inspect_metrics_schedule 2>&1 | tail -12

echo
echo "=== 6) 状态复查 ==="
$PY manage.py sync_inspect_metrics_schedule --status 2>&1 | tail -8

echo
echo "=== 7) 重启 gunicorn + qcluster (代码改了必须重启) ==="
systemctl restart archery-prod-gunicorn archery-prod-qcluster
sleep 6
systemctl is-active archery-prod-gunicorn archery-prod-qcluster
