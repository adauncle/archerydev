#!/bin/bash
# 110 prod: 安装 RaccoonX (同机, 完全隔离)
# 红线:
#   1) 独立目录 /dbdata/raccoonx/          —— 不进 Archery 目录
#   2) 独立 venv                            —— 不动 Archery venv (python3.9)
#   3) 独立用户 raccoonx                    —— 不复用 archery
#   4) 端口 5003, iptables 只放行回环        —— /api/reports 未鉴权, 绝不对外
#   5) 独立 systemd 服务
set -e
BASE=/dbdata/raccoonx
SRC=/root/raccoonx_src.tar.gz
PIPURL=https://pypi.tuna.tsinghua.edu.cn/simple

echo "===== 1. 建用户 ====="
if ! id raccoonx >/dev/null 2>&1; then
  useradd -r -m -d /home/raccoonx -s /sbin/nologin raccoonx
  echo "useradd raccoonx OK"
else
  echo "raccoonx 已存在"
fi
id raccoonx

echo
echo "===== 2. 解压源码到 $BASE ====="
cd /dbdata
tar xzf "$SRC" -C /dbdata
ls -d /dbdata/raccoonx
ls /dbdata/raccoonx | head -20

echo
echo "===== 3. 建 venv (python3.11 便携版, 不碰系统 python) ====="
if [ ! -x "$BASE/venv/bin/python3.11" ]; then
  "$BASE/python3.11/bin/python3.11" -m venv "$BASE/venv"
fi
"$BASE/venv/bin/python" -V
"$BASE/venv/bin/python" -c "import ssl, sqlite3; print('ssl', ssl.OPENSSL_VERSION); print('sqlite3', sqlite3.sqlite_version)"

echo
echo "===== 4. 装依赖 (60 个, 与 134 dev **同一份 pip freeze**, 不手抄) ====="
wc -l /root/_rx_reqs.txt
head -5 /root/_rx_reqs.txt

"$BASE/venv/bin/pip" install \
  --index-url "$PIPURL" \
  --trusted-host pypi.tuna.tsinghua.edu.cn \
  --timeout 120 --retries 5 \
  -r /root/_rx_reqs.txt 2>&1 | tail -30

echo
echo "===== 5. 关键模块自检 ====="
"$BASE/venv/bin/python" - <<'PYEOF'
import importlib
bad = []
for m in ["flask", "flask_socketio", "gevent", "numpy", "pandas", "pymysql",
          "docx", "docxtpl", "reportlab", "openpyxl", "jpype", "lxml",
          "cryptography", "jwt", "redis", "pymongo", "yaml", "requests"]:
    try:
        importlib.import_module(m)
    except Exception as e:
        bad.append("%s -> %s: %s" % (m, type(e).__name__, e))
if bad:
    print("!! 缺模块:")
    for b in bad:
        print("   ", b)
else:
    print("OK: 关键模块全部可导入")
import ssl, sqlite3
print("ssl", ssl.OPENSSL_VERSION, "| sqlite3", sqlite3.sqlite_version)
PYEOF

echo
echo "===== 6. 目录属主 ====="
chown -R raccoonx:raccoonx "$BASE"
chmod 750 "$BASE"
ls -ld "$BASE" "$BASE/venv"

echo
echo "===== 7. 防火墙: 5003 只放行回环 ====="
if iptables -C INPUT -p tcp --dport 5003 ! -i lo -j DROP 2>/dev/null; then
  echo "规则已存在, 不重复添加"
else
  iptables -I INPUT 1 -p tcp --dport 5003 ! -i lo -j DROP
  echo "已插入 INPUT 规则: 非 lo 接口访问 5003 一律 DROP"
fi
iptables -S INPUT | head -5
echo "--- 持久化 ---"
if [ -x /usr/sbin/iptables-save ]; then
  mkdir -p /etc/sysconfig
  /usr/sbin/iptables-save > /etc/sysconfig/iptables
  echo "已写 /etc/sysconfig/iptables"
  systemctl is-enabled iptables 2>/dev/null || true
fi

echo
echo "===== 8. systemd 服务 ====="
cat > /etc/systemd/system/raccoonx.service <<'UNITEOF'
[Unit]
Description=RaccoonX (DBCheck) Database Inspection Tool - port 5003 (loopback only)
After=network.target

[Service]
Type=simple
User=raccoonx
Group=raccoonx
WorkingDirectory=/dbdata/raccoonx
ExecStart=/dbdata/raccoonx/venv/bin/python /dbdata/raccoonx/web_ui.py
Environment="PYTHONUNBUFFERED=1"
Environment="PYTHONIOENCODING=utf-8"
Environment="TZ=Asia/Shanghai"
Restart=always
RestartSec=5
LimitNOFILE=65536
StandardOutput=append:/var/log/raccoonx.log
StandardError=append:/var/log/raccoonx.log

[Install]
WantedBy=multi-user.target
UNITEOF
systemctl daemon-reload
systemctl enable raccoonx
echo "unit 已写 + 已 enable"
cat /etc/systemd/system/raccoonx.service | head -8

echo
echo "===== 9. 启动 ====="
systemctl restart raccoonx
sleep 12
systemctl is-active raccoonx
systemctl status raccoonx --no-pager -l | head -18

echo
echo "===== 10. 监听 + API 烟雾测试 ====="
ss -lntp | grep 5003
echo "--- /api/reports (回环) ---"
curl -s -m 20 -o /root/_reports.json -w 'code=%{http_code} size=%{size_download}\n' http://127.0.0.1:5003/api/reports
head -c 400 /root/_reports.json; echo
echo "--- 日志尾部 ---"
tail -25 /var/log/raccoonx.log 2>/dev/null
