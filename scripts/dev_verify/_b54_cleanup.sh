#!/bin/bash
# DBA-bug 54 —— 134 dev 演练现场清理
set -u
BASE=/tmp/b54
ARCH=/opt/archery/prod
U=$(grep -oP "(?<=^CUSTOM_GH_OST_PRECHECK_USER=).*" "$ARCH/.env" | tr -d '\r')
P=$(grep -oP "(?<=^CUSTOM_GH_OST_PRECHECK_PASSWORD=).*" "$ARCH/.env" | tr -d '\r')

echo "########## 1. 停演练实例 ##########"
for d in "$BASE/x" "$BASE/y" "$BASE/replica"; do
  if [ -S "$d/tmp/mysql.sock" ]; then
    mysqladmin --socket="$d/tmp/mysql.sock" -uroot shutdown >/dev/null 2>&1 && echo "  stopped $d" || echo "  stop fail $d"
  fi
done
sleep 3
echo "--- 残留 mysqld 进程 ---"
ps -eo pid,args | grep -E "[m]ysqld --defaults-file=/tmp/b54" || echo "  (无)"

echo ""
echo "########## 2. 停转发器 ##########"
pkill -f "[t]cp_fwd.py" && echo "  killed" || echo "  (无残留)"
sleep 1

echo ""
echo "########## 3. 清主 dev MySQL 上的演练库 ##########"
# 早期一版脚本往主 dev MySQL 的 b54_test 灌过数据, 要删掉
mysql -h 127.0.0.1 -P 3306 -u"$U" -p"$P" -e "DROP DATABASE IF EXISTS b54_test;" 2>&1 | grep -v Warning
mysql -h 127.0.0.1 -P 3306 -u"$U" -p"$P" -e \
  "SELECT SCHEMA_NAME FROM information_schema.SCHEMATA WHERE SCHEMA_NAME='b54_test';" 2>&1 | grep -v Warning
echo "  (空 = 已删除)"

echo ""
echo "########## 4. 删演练目录 + 临时脚本 ##########"
rm -rf "$BASE"
rm -f /tmp/_b54_*.sh /tmp/_b54_*.py /tmp/_ghost_dns_check.sh /tmp/_ghost_task62_probe.py /tmp/_ghost_port_identity_probe.py /tmp/_ghost_table62_probe.py
ls -d /tmp/b54 2>/dev/null && echo "  !!! 残留" || echo "  /tmp/b54 已删"

echo ""
echo "########## 5. 主 dev MySQL 完好性复核 ##########"
systemctl is-active mysqld
mysql -h 127.0.0.1 -P 3306 -u"$U" -p"$P" -e \
  "SELECT @@version AS v, @@port AS port, @@read_only AS ro; SHOW DATABASES;" 2>&1 | grep -v Warning | head -14
echo "--- 端口占用复核 ---"
ss -lntp 2>/dev/null | grep -E ':3306|:3307|:3308|:16446' || echo "(仅主库 3306)"
echo "--- 转发器进程 ---"
ps -eo pid,args | grep "[t]cp_fwd.py" || echo "  (无)"

echo ""
echo "########## CLEANUP_OK ##########"
