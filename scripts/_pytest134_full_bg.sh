#!/bin/bash
# 134 dev 全仓回归 —— 流式跑, 日志落 /tmp/pytest_full_e3.log 便于定位卡点
cd /opt/archery/prod || exit 1
rm -f /tmp/pytest_full_e3.log
setsid nohup env PYTHONIOENCODING=utf-8 \
    venv/bin/python -m pytest tests/ --no-migrations -v \
    > /tmp/pytest_full_e3.log 2>&1 < /dev/null &
echo "started"
sleep 6
ls -la /tmp/pytest_full_e3.log
tail -3 /tmp/pytest_full_e3.log
