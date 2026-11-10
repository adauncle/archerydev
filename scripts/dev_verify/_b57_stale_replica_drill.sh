#!/bin/bash
# DBA-bug 57 —— 复刻「可写主库 + 残留复制配置」拓扑, 实测 gh-ost 会不会顺着
# 残留的复制关系跑到只读副本上去。
#
# 与生产的同构点 (110 prod 172.20.2.9 cluster1):
#   - 落点 read_only=0 / super_read_only=0        (可写)
#   - SHOW REPLICA STATUS 有行                      (配过复制)
#   - Replica_IO_Running=No / Replica_SQL_Running=No (线程没跑 = 残留)
#   - 复制源是「另一个可达的只读实例」
#
# 生产配置:
#   落点   172.20.2.9:6446  cluster1  可写
#   复制源 172.20.2.207:6446 cluster3  read_only=1 super_read_only=1 (可达)
#
# 复刻:
#   落点   127.0.0.2:3307    X        可写 (加残留复制配置)
#   复制源 127.0.0.3:3308    Y        read_only=1 super_read_only=1 (可达)
set -u
BASE=/tmp/b54
ARCH=/opt/archery/prod

echo "########## 1. 给 X (可写) 加「残留复制配置」, 源指向只读的 Y ##########"
mysql --socket="$BASE/x/tmp/mysql.sock" -uroot --force <<'EOF'
CHANGE MASTER TO
  MASTER_HOST='127.0.0.3',
  MASTER_PORT=3308,
  MASTER_USER='b54repl',
  MASTER_PASSWORD='b54repl_pwd',
  MASTER_AUTO_POSITION=1;
EOF

echo ""
echo "########## 2. X 的身份 (应= 生产 cluster1 的形状) ##########"
mysql --socket="$BASE/x/tmp/mysql.sock" -uroot -e \
  "SELECT @@hostname AS hostname, @@read_only AS ro, @@super_read_only AS sro, @@log_slave_updates AS lsu;" 2>&1 | grep -v Warning
mysql --socket="$BASE/x/tmp/mysql.sock" -uroot -e "SHOW REPLICA STATUS\G" 2>&1 \
  | grep -iE "Source_Host|Source_Port|Replica_IO_Running|Replica_SQL_Running|Last_IO_Error" | head -6

echo ""
echo "########## 3. 生成 gh-ost 命令 (落点 = 127.0.0.9:16446 -> X) ##########"
cd "$ARCH" || exit 1
GEN=$(PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell < /tmp/_b57_gen.py 2>&1)
echo "$GEN" | grep -E "^(CMD_NEW|PRECHECK_MASTER|PRECHECK_REPLICA)" | cut -c1-220
CMD=$(echo "$GEN" | grep '^CMD_NEW=' | cut -d= -f2-)
[ -n "$CMD" ] || { echo "!!! 没生成命令"; exit 1; }

echo ""
echo "########## 4. 真跑 gh-ost ##########"
rm -f /tmp/b57_ghost.log
eval "$CMD" > /tmp/b57_ghost.log 2>&1
rc=$?
echo "  exit code = $rc"
echo ""
echo "--- gh-ost 日志关键行 ---"
grep -iE "starting gh-ost|Migrating|Inspector initiated|Recursively searching|Copy:|magic cut-over|Success|FATAL|ERROR" /tmp/b57_ghost.log | head -20

echo ""
echo "########## 5. 落点判定 ##########"
if grep -q "Inspector initiated on archery:3307" /tmp/b57_ghost.log; then
  echo "  ✅ gh-ost 落在 X (127.0.0.2:3307, 可写落点) —— 没有被残留复制配置带跑"
elif grep -q "Inspector initiated on archery:3308" /tmp/b57_ghost.log; then
  echo "  ❌ gh-ost 被残留复制配置带到了 Y (127.0.0.3:3308, 只读副本)"
else
  echo "  ? 没看到 Inspector initiated 行, 看完整日志"
  tail -25 /tmp/b57_ghost.log
fi
echo ""
echo "########## 6. 落点表上索引有没有落地 ##########"
mysql --socket="$BASE/x/tmp/mysql.sock" -uroot -e \
  "SHOW INDEX FROM b54_test.t_b54;" 2>&1 | grep -v Warning | awk '{print "  "$2" "$5}' | head -6
echo ""
echo "########## B57_DRILL_DONE ##########"
