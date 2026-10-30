#!/bin/bash
# Phase 3 部署后: 重启 gunicorn + qcluster (代码和 settings 都改了)
set -e
cd /opt/archery/prod

echo "=== restart ==="
systemctl restart archery-prod-gunicorn
systemctl restart archery-prod-qcluster
sleep 6
echo "gunicorn: $(systemctl is-active archery-prod-gunicorn)"
echo "qcluster: $(systemctl is-active archery-prod-qcluster)"

echo "=== sync metrics schedule (cron -> */1) ==="
PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell < /tmp/p3_sync_schedule.py

echo "=== qcluster 最近日志 ==="
journalctl -u archery-prod-qcluster --no-pager -n 15 | tail -15
