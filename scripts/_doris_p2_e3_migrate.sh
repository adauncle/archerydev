#!/bin/bash
# Phase 2-E3 —— 110 prod 应用 migration 0006 (Doris 试点库对上线前置)
# 只动 ddl_sync app, 绝不全量 migrate (110 prod 的 sql/migrations 是 upstream 原版,
# 跟 fork models 有既有漂移, 全量 migrate 会误建表)
set -euo pipefail

APP_DIR=/dbdata/archery_v114_c9236a0
cd "$APP_DIR"

cat > /tmp/_doris_p2_e3_show.py <<'PYEOF'
from django.db import connection
from sql.extensions.ddl_sync.models import DdlSyncPair

with connection.cursor() as cur:
    cur.execute("SHOW CREATE TABLE ext_ddl_sync_pair")
    row = cur.fetchone()
    print("---- SHOW CREATE TABLE ext_ddl_sync_pair ----")
    print(row[1])
    cur.execute("SELECT COUNT(*), COUNT(DISTINCT name) FROM ext_ddl_sync_pair")
    total, distinct = cur.fetchone()
    print("---- 行数=%s  name 去重数=%s  (两者相等说明加 unique 不会冲突) ----" % (total, distinct))
print("---- ORM 读回 ----")
print("pair 数=%d" % DdlSyncPair.objects.count())
PYEOF

echo "################ BEFORE ################"
cat /tmp/_doris_p2_e3_show.py | PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell

echo ""
echo "################ APPLY migrate ddl_sync ################"
PYTHONIOENCODING=utf-8 venv/bin/python manage.py migrate ddl_sync

echo ""
echo "################ AFTER ################"
cat /tmp/_doris_p2_e3_show.py | PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell

echo ""
echo "################ showmigrations ddl_sync ################"
PYTHONIOENCODING=utf-8 venv/bin/python manage.py showmigrations ddl_sync
