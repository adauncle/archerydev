#!/bin/bash
# 134 dev: DROP 孤儿表后的后置验证 (应用层 / 服务层)
set -u

APP=/opt/archery/prod
PY=$APP/venv/bin/python

echo "========== [1] manage.py check =========="
cd "$APP"
"$PY" manage.py check 2>&1 | tail -3

echo
echo "========== [2] 服务状态 =========="
systemctl is-active archery-prod-gunicorn
systemctl is-active archery-prod-qcluster

echo
echo "========== [3] HTTP 探测 (本机 9003) =========="
for u in /login/ /sqlworkflow/ /gh_ost/admin_list/ /gh_ost/rebuild/select/ /gh_ost/rebuild/progress/batch/; do
    code=$(curl -s -o /dev/null -w "%{http_code}" "http://127.0.0.1:9003$u")
    echo "  $code  $u"
done

echo
echo "========== [4] 登录态页面 (带 session, 用 archery 账号走一遍) =========="
echo "(跳过: 页面鉴权由浏览器标签已验证; 这里只验服务健康)"

echo
echo "========== [5] 近 5 分钟报错数 =========="
journalctl -u archery-prod-gunicorn -u archery-prod-qcluster --since '-5 min' --no-pager \
  | grep -icE 'traceback|internal server error'
echo "(上面应为 0)"

echo
echo "========== [6] 备份文件仍在 (可重建空表) =========="
ls -l "$APP/_dropped_inspect_tables_20261217/"
echo "--- 保留的清理备份区 ---"
ls -l "$APP/_removed_raccoonx_20261217/" | head -5
