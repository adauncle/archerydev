#!/bin/bash
# 110 prod: 撤销本轮所有暂存物, 恢复到部署前原样
# (用户明确要求: 未经同意不得对 110 prod 做任何部署动作)
set +e

echo "===== 1. 删掉本轮暂存的下载件 ====="
rm -f /root/raccoonx_src.tar.gz
rm -f /root/py311.tar.gz
rm -f /root/_mt.py
rm -f /root/_recon110_net.sh /root/_recon110_archery.sh /root/_recon110_anchors.sh \
      /root/_recon110_fw.sh /root/_test110_dl.sh /root/_install_py311_110.sh \
      /root/_install_raccoonx_110.sh /root/_verify110_clean.sh
rm -rf /tmp/_speedtest /tmp/_t.whl /tmp/_py311_head.bin
echo "已清理"

echo
echo "===== 2. 删掉暂存的便携 Python ====="
rm -rf /dbdata/raccoonx
rmdir /dbdata/raccoonx 2>/dev/null
ls -d /dbdata/raccoonx 2>/dev/null || echo "  /dbdata/raccoonx 已删除"

echo
echo "===== 3. 最终核对: 110 prod 必须完全原样 ====="
echo "--- raccoonx 用户 ---"
id raccoonx 2>&1 | head -1
echo "--- venv / 服务 / 端口 ---"
ls -d /dbdata/raccoonx/venv 2>/dev/null || echo "  无 venv"
ls /etc/systemd/system/raccoonx.service 2>/dev/null || echo "  无 systemd unit"
ss -lntp 2>/dev/null | grep 5003 || echo "  5003 未监听"
echo "--- 防火墙 ---"
iptables -S INPUT | grep 5003 || echo "  无 5003 规则"
echo "  INPUT 规则总数: $(iptables -S INPUT | grep -c '^-A')"
echo "--- Archery 代码 ---"
cd /dbdata/archery_v114_c9236a0 || exit
ls -d sql/extensions/sql_inspect 2>/dev/null || echo "  无 sql_inspect 扩展"
grep -c "CUSTOM_SQL_INSPECT" archery/settings.py 2>/dev/null
grep -c "sql_inspect" archery/urls.py 2>/dev/null
grep -c "数据库巡检" common/templates/base.html 2>/dev/null
grep -c "CUSTOM_SQL_INSPECT\|RACCOONX" .env 2>/dev/null
echo "--- Archery 服务 ---"
systemctl is-active archery-v114-gunicorn
systemctl is-active archery-v114-qcluster
echo "--- 根目录残留 ---"
ls /root/*.tar.gz /root/_*.sh /root/_*.py 2>/dev/null || echo "  无残留"
echo "--- /dbdata ---"
ls -d /dbdata/* 2>/dev/null
