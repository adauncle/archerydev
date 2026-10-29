#!/bin/bash
# 134 dev: 对照实验 —— 验证 RaccoonX 两批端点的鉴权分层
#   /api/v1/*  (api.py 蓝图)   → 有 X-API-Key 校验
#   /api/*    (app.py 直挂)    → 无鉴权
BASE=http://127.0.0.1:5003
# 从 Archery 的 SysConfig(数据库) 取真实 key —— .env 里没有, 只有 DB 里存着
KEY=$(cd /opt/archery/prod && source venv/bin/activate && python manage.py shell -c "
from common.config import SysConfig
print(SysConfig().get('raccoonx_api_key') or '')
" 2>/dev/null | tail -1)
echo "取到真实 key 长度 = ${#KEY}"
BADKEY="wrong-key-for-test-000"

t () {
  local path="$1"
  local c1=$(curl -s -o /dev/null -w '%{http_code}' --max-time 12 -H "X-API-Key: $KEY"    "$BASE$path")
  local c2=$(curl -s -o /dev/null -w '%{http_code}' --max-time 12 -H "X-API-Key: $BADKEY" "$BASE$path")
  local c3=$(curl -s -o /dev/null -w '%{http_code}' --max-time 12 "$BASE$path")
  printf '%-34s 正确key=%s 错误key=%s 无key=%s\n' "$path" "$c1" "$c2" "$c3"
}

echo
echo "--- A组: /api/v1/*  (预期: 正确key=200, 错误key/无key=401/403) ---"
t /api/v1/health
t /api/v1/inspects
echo
echo "--- B组: /api/* app.py 直挂 (预期: 三者都=200 = 无鉴权) ---"
t /api/inspection/baselines
t /api/inspection/templates
t /api/server_thresholds
t /api/scheduler/jobs
t /api/reports
t /api/trend
t /api/notifier/config
t /api/history_instances
