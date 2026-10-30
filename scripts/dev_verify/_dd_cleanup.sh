#!/bin/bash
# 134 dev 清理：一次性 Cookie 桥 + 本次真跑的临时文件
echo '--- 停一次性 Cookie 桥 ---'
pkill -f '_session_bridge_134.py'
sleep 1
ps aux | grep -c '[_]session_bridge_134.py'
rm -f /root/_session_bridge_134.py /root/_session_bridge.log
echo '--- 删临时文件 ---'
rm -f /tmp/_probe_134.py /tmp/_probe_134_out.txt
rm -f /tmp/_dd_hold.py /tmp/_dd_hold.log /tmp/_dd_hold_stdout.log /tmp/_dd_ready
rm -f /tmp/_dd_ab.py /tmp/_dd_ab_out.txt
rm -f /tmp/_dd_http_check.py /tmp/_dd_http_out.txt
rm -f /tmp/_dd_lowpriv.py /tmp/_dd_priv_out.txt
rm -f /tmp/_dd_cleanup.py /tmp/_dd_cleanup_out.txt
rm -f /tmp/_check_static_134.sh /tmp/_check_dbinfo_versions.sh
ls /tmp/_dd* /tmp/_probe* /tmp/_check* 2>&1 | head -5
echo '--- 服务状态 ---'
systemctl is-active archery-prod-gunicorn
systemctl is-active archery-prod-qcluster
systemctl is-active raccoonx.service
