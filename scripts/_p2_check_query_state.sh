#!/bin/bash
# 核对 Phase 2 浏览器验收后的 RaccoonX 侧真实状态（巡检项 enabled 是否复原）
set -u
DB=/opt/raccoonx/data/inspection.db

echo "=== inspection_query 里第一章的 4 个巡检项 enabled 现状 ==="
sqlite3 "$DB" "SELECT id, query_key, enabled FROM inspection_query WHERE query_key IN ('datadir','my_version','server_uuid','uptime') ORDER BY id;"

echo
echo "=== 全库 enabled=0 的巡检项数量（应为 0，若基线原本就停用过则非 0） ==="
sqlite3 "$DB" "SELECT COUNT(*) FROM inspection_query WHERE enabled = 0;"

echo
echo "=== inspection_baseline 是否残留本次验收改过的期望值 ==="
sqlite3 "$DB" "SELECT id, db_type, param_name, expected_value FROM inspection_baseline WHERE expected_value IN ('999999','1') AND db_type='mysql' LIMIT 20;"
