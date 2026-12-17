#!/bin/bash
# 110 prod: CSRF 403 事件的时间线 + 与 12-16 发布的时间关系（只读）
echo "=== 4 次 CSRF 403 的完整上下文（带时间戳） ==="
journalctl -u archery-v114-gunicorn --since '-7 days' --no-pager \
  | grep -n 'Forbidden (CSRF' | head -20

echo
echo "=== 每次 CSRF 403 前后各 4 行 ==="
journalctl -u archery-v114-gunicorn --since '-7 days' --no-pager \
  | grep -B 4 -A 4 'Forbidden (CSRF token from POST incorrect.)' | head -80

echo
echo "=== 所有 POST /admin/login/ 的原始行（带时间戳） ==="
journalctl -u archery-v114-gunicorn --since '-7 days' --no-pager \
  | grep 'POST /admin/login/' | head -20

echo
echo "=== 发布窗口 (12-16 16:39) 前后的 CSRF 403 ==="
echo "--- 12-16 16:00 之前 ---"
journalctl -u archery-v114-gunicorn --since '-7 days' --until '2026-12-16 16:00:00' --no-pager \
  | grep -c 'Forbidden (CSRF'
echo "--- 12-16 16:00 之后 ---"
journalctl -u archery-v114-gunicorn --since '2026-12-16 16:00:00' --no-pager \
  | grep -c 'Forbidden (CSRF'

echo
echo "=== 近 30 天 CSRF 403 计数（排除本次发布窗口后是否新增） ==="
journalctl -u archery-v114-gunicorn --since '-30 days' --no-pager \
  | grep 'Forbidden (CSRF' | grep -oE '^[A-Za-z]+ [0-9]+ [0-9:]+' | head -20

echo
echo "=== 12-16 16:00 之后所有 403 的 path ==="
journalctl -u archery-v114-gunicorn --since '2026-12-16 16:00:00' --no-pager \
  | grep -oE 'Forbidden \([^)]*\): /[^ ]*' | sort | uniq -c | sort -rn | head -20
