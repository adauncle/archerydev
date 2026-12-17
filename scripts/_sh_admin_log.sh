#!/bin/bash
# 110 prod: 统计 /admin/ 相关请求的 状态码分布（只读，只看日志）
echo "=== 近 7 天 /admin/ 请求状态码分布 ==="
journalctl -u archery-v114-gunicorn --since '-7 days' --no-pager \
  | grep -oE '"(GET|POST) /admin/[^"]*" [0-9]{3}' \
  | sort | uniq -c | sort -rn | head -40

echo
echo "=== 近 7 天 CSRF 拒绝日志（Forbidden (CSRF ...)） ==="
journalctl -u archery-v114-gunicorn --since '-7 days' --no-pager \
  | grep -c 'Forbidden (CSRF'

echo "--- 其中 reason 分类 ---"
journalctl -u archery-v114-gunicorn --since '-7 days' --no-pager \
  | grep -oE 'Forbidden \(CSRF[^)]*\)' | sort | uniq -c | sort -rn

echo
echo "=== CSRF 拒绝里被拒的 path ==="
journalctl -u archery-v114-gunicorn --since '-7 days' --no-pager \
  | grep -oE 'Forbidden \(CSRF[^)]*\): /[^ ]*' | sort | uniq -c | sort -rn | head -20

echo
echo "=== 近 7 天 POST /admin/login/ 的状态码（逐条） ==="
journalctl -u archery-v114-gunicorn --since '-7 days' --no-pager \
  | grep -E '"POST /admin/login/' | grep -oE '^.{0,20}"POST /admin/login/[^"]*" [0-9]{3}' | tail -40

echo
echo "=== 近 7 天 /admin/sql/users/ 的请求状态码 ==="
journalctl -u archery-v114-gunicorn --since '-7 days' --no-pager \
  | grep -E '/admin/sql/users/' | grep -oE '"(GET|POST) /admin/sql/users/[^"]*" [0-9]{3}' | sort | uniq -c | sort -rn

echo
echo "=== 近 7 天 POST /authenticate/ 状态码 ==="
journalctl -u archery-v114-gunicorn --since '-7 days' --no-pager \
  | grep -E '"POST /authenticate/' | grep -oE '"POST /authenticate/[^"]*" [0-9]{3}' | sort | uniq -c | sort -rn

echo
echo "=== 近 7 天 403 总量（所有 path） ==="
journalctl -u archery-v114-gunicorn --since '-7 days' --no-pager \
  | grep -oE '" [0-9]{3} ' | sort | uniq -c | sort -rn | head -15
