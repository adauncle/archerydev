#!/bin/bash
# 134 dev: 给 Archery 配 RaccoonX 管理员凭据 (口令文件 + .env 指路径)
set -e
cd /opt/archery/prod

echo "=== 1) 复制口令文件给 archery 用户 ==="
install -o archery -g archery -m 600 /root/raccoonx_admin_pwd.txt /opt/archery/prod/.raccoonx_admin_pwd
ls -la /opt/archery/prod/.raccoonx_admin_pwd

echo
echo "=== 2) .env 加配置 (只存路径, 不存明文口令) ==="
if grep -q "CUSTOM_SQL_INSPECT_RX_ADMIN_PWD_FILE" .env; then
    sed -i 's#^CUSTOM_SQL_INSPECT_RX_ADMIN_PWD_FILE=.*#CUSTOM_SQL_INSPECT_RX_ADMIN_PWD_FILE=/opt/archery/prod/.raccoonx_admin_pwd#' .env
else
    printf '\n# CUSTOM-MODIFIED: Phase 2 RaccoonX 管理员凭据 (巡检项启停需要) @ 2026-10-29\nCUSTOM_SQL_INSPECT_RX_ADMIN_PWD_FILE=/opt/archery/prod/.raccoonx_admin_pwd\n' >> .env
fi
grep -n "CUSTOM_SQL_INSPECT_RX_ADMIN" .env

echo
echo "=== 3) 确认 .env 里没有明文口令 ==="
if grep -qE "CUSTOM_SQL_INSPECT_RX_ADMIN_PASSWORD=.+" .env; then
    echo "  [!] .env 里有明文口令, 请清掉"
    exit 1
else
    echo "  OK 只有路径, 没有明文口令"
fi

echo
echo "=== 4) 重启服务 ==="
systemctl restart archery-prod-gunicorn archery-prod-qcluster
sleep 6
systemctl is-active archery-prod-gunicorn archery-prod-qcluster

echo
echo "=== 5) 验证: archery 用户能不能用这个凭据登录 RaccoonX ==="
cd /opt/archery/prod
PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell <<'PYEOF'
from sql.extensions.sql_inspect.services import rx_admin
print("has_admin_creds:", rx_admin.has_admin_creds())
creds = rx_admin.get_admin_creds()
print("user:", creds[0] if creds else None, "| pwd len:", len(creds[1]) if creds else 0)
try:
    s = rx_admin.login_admin()
    print("login OK, cookies:", [c.name for c in s.cookies])
    r = s.get("http://127.0.0.1:5003/api/inspection/templates", timeout=10)
    print("templates HTTP:", r.status_code)
except Exception as e:
    print("login FAILED:", e)
PYEOF
