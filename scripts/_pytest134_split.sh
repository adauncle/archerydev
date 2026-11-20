#!/bin/bash
# 134 dev 全仓回归 —— 拆两路并行, 用于定位 test_sql_inspect_tasks.py 的卡点
#   A: 全仓 (deselect 掉卡住的那个文件)
#   B: 单独跑卡住的那个文件
cd /opt/archery/prod || exit 1

rm -f /tmp/pytest_a.log /tmp/pytest_b.log

setsid nohup env PYTHONIOENCODING=utf-8 \
    venv/bin/python -m pytest tests/ --deselect tests/test_sql_inspect_tasks.py \
    --no-migrations -v > /tmp/pytest_a.log 2>&1 < /dev/null &
echo "A started"

setsid nohup env PYTHONIOENCODING=utf-8 \
    venv/bin/python -m pytest tests/test_sql_inspect_tasks.py \
    --no-migrations -v > /tmp/pytest_b.log 2>&1 < /dev/null &
echo "B started"

sleep 8
for f in /tmp/pytest_a.log /tmp/pytest_b.log; do
    echo "--- $f"
    tail -3 "$f"
done
