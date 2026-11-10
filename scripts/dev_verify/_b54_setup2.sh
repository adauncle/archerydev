#!/bin/bash
# DBA-bug 54 —— 演练现场 v3: X(master 角色) / Y(只读副本 角色) 双实例
#
# 为什么必须双实例 (v2 的复刻偏差):
#   主 dev MySQL 绑 0.0.0.0:3306, 把 127.0.0.9:3306 也占了 -> 没法让
#   "host:@@port" 那个入口指向副本。而生产的因果链恰恰依赖这一点:
#       配置端口 6446 -> master(logisticsdbm), master 报 @@port=3306,
#       而 172.20.2.20:3306 直连 -> 只读 replica(logisticsdbs)
#   所以让 **X 扮演 master** (自己 listen 一个空闲端口, @@port=3307),
#   "host:3307" 指向副本 Y -> 与生产完全同构。
#
# 拓扑:
#   127.0.0.9:16446 -> 127.0.0.2:3307   (X, master 角色, read_only=0, @@port=3307)
#   127.0.0.9:3307  -> 127.0.0.3:3308   (Y, 只读副本 角色, Master_Host=b54ghostmaster)
#   instance 配置 = host 127.0.0.9, port 16446
#   旧代码: 探测到 @@port=3307 -> 换成 3307 -> 落到 Y -> 复现 no such host
#   新代码: 保持 16446 -> 落到 X -> 迁移成功
set -u
BASE=/tmp/b54
X_DIR=$BASE/x          # master 角色
Y_DIR=$BASE/y          # 只读副本 角色
FWD=$BASE/fwd
ARCH=/opt/archery/prod

# ---------- 幂等: 先把上一轮现场彻底清掉, 保证「从零重跑」 ----------
# 不做这一步的话: ① 上一轮的 mysqld 还占着 127.0.0.2:3307 -> 新 X 起不来;
#                 ② datadir 残留 -> 数据不是干净的 -> 5000 行基线不可信;
#                 ③ tcp_fwd.py 会被 rm -rf 一起删掉 -> 必须内联生成(见第 5 节)。
reset_prev() {
  echo "  停上一轮演练实例 ..."
  for d in "$BASE/x" "$BASE/y" "$BASE/replica"; do
    if [ -S "$d/tmp/mysql.sock" ]; then
      mysqladmin --socket="$d/tmp/mysql.sock" -uroot shutdown >/dev/null 2>&1 || true
    fi
  done
  sleep 2
  pkill -f "[m]ysqld --defaults-file=/tmp/b54" 2>/dev/null || true
  pkill -f "[t]cp_fwd.py" 2>/dev/null || true
  sleep 2
  rm -rf "$BASE"
  echo "  /tmp/b54 已清空 -> 下面是真正从零搭建"
}

reset_prev

mkdir -p "$X_DIR/data" "$X_DIR/tmp" "$X_DIR/binlog" \
         "$Y_DIR/data" "$Y_DIR/tmp" "$Y_DIR/binlog" "$FWD"

U=$(grep -oP "(?<=^CUSTOM_GH_OST_PRECHECK_USER=).*" "$ARCH/.env" | tr -d '\r')
P=$(grep -oP "(?<=^CUSTOM_GH_OST_PRECHECK_PASSWORD=).*" "$ARCH/.env" | tr -d '\r')

write_cnf() {
  # $1=dir  $2=port  $3=bind  $4=server-id  $5=read-only  $6=super-read-only  $7=general-log
  # super_read_only 必须显式给 —— /etc/my.cnf 里是 OFF, 只设 read-only=ON 的话
  # root 仍可写, gh-ost 会「意外成功」, 复现不出「落在只读副本必挂」。
  # performance_schema 必须 ON —— gh-ost 的 metadata lock 自检需要它。
  # general_log 只能写进 my.cnf —— super_read_only 的实例上 SET GLOBAL 会被拒(1290)。
  # ⚠️ super_read_only 传 OFF 时, 调用方必须在建完账号/复制关系后自己 SET GLOBAL 打开 ——
  #    因为 super_read_only=ON 的实例连 CREATE USER 都被挡(1290), 账号建不出来,
  #    后面走 TCP 就 1130 "Host '127.0.0.1' is not allowed"。
  cat > "$1/my.cnf" <<EOF
!include /etc/my.cnf

[mysqld]
datadir                         = $1/data
socket                          = $1/tmp/mysql.sock
pid-file                        = $1/tmp/mysql.pid
port                            = $2
bind-address                    = $3
server-id                       = $4
read-only                       = $5
super_read_only                 = $6
log-error                       = $1/tmp/error.log
log_bin                         = $1/binlog/mysql-bin
relay_log                       = $1/relay
tmpdir                          = $1/tmp/
general_log_file                = $1/tmp/general.log
slow_query_log_file             = $1/tmp/slow.log
innodb_data_file_path           = ibdata1:256M;ibdata2:128M:autoextend
innodb_buffer_pool_size         = 256M
innodb_log_file_size            = 64M
performance_schema              = ON
max_connections                 = 100
slow_query_log                  = OFF
general_log                     = $7
admin_address                   = $3
mysqlx                          = OFF
mysqlx_socket                   = $1/tmp/mysqlx.sock
EOF
}

init_and_start() {
  # $1=dir  $2=label
  if [ ! -d "$1/data/mysql" ]; then
    chown -R mysql:mysql "$1" 2>/dev/null || true
    /usr/sbin/mysqld --defaults-file="$1/my.cnf" --initialize-insecure >"$1/init.log" 2>&1
    rc=$?
    [ $rc -eq 0 ] || { echo "!!! $2 初始化失败"; tail -20 "$1/init.log"; exit 1; }
    echo "  $2 初始化 ok"
  else
    echo "  $2 datadir 已存在"
  fi
  if ! mysqladmin --socket="$1/tmp/mysql.sock" -uroot ping >/dev/null 2>&1; then
    nohup /usr/sbin/mysqld --defaults-file="$1/my.cnf" >"$1/stdout.log" 2>&1 &
    for i in $(seq 1 45); do
      mysqladmin --socket="$1/tmp/mysql.sock" -uroot ping >/dev/null 2>&1 && break
      sleep 2
    done
  fi
  mysqladmin --socket="$1/tmp/mysql.sock" -uroot ping >/dev/null 2>&1 \
    || { echo "!!! $2 没起来"; tail -20 "$1/tmp/error.log"; exit 1; }
  echo "  $2 up"
}

echo "########## 1. X (master 角色) ##########"
write_cnf "$X_DIR" 3307 127.0.0.2 2 OFF OFF OFF
init_and_start "$X_DIR" "X"

echo ""
echo "########## 2. Y (只读副本 角色) ##########"
# super_read_only 先 OFF —— 启动即只读的实例连 CREATE USER 都被拒(1290),
# 账号建不出来 -> 后面走 TCP 直接 1130。建完账号和复制关系后再 SET GLOBAL 锁死。
write_cnf "$Y_DIR" 3308 127.0.0.3 3 OFF OFF ON
init_and_start "$Y_DIR" "Y"

echo ""
echo "########## 3. Y: 建 root@% + 配复制源(不可解析名) ##########"
# --force: 单条语句失败不中断整批 (STOP SLAVE 在没配过复制时只是 warning)
mysql --socket="$Y_DIR/tmp/mysql.sock" -uroot --force <<'EOF'
CREATE USER IF NOT EXISTS 'root'@'%' IDENTIFIED WITH mysql_native_password BY '';
GRANT ALL PRIVILEGES ON *.* TO 'root'@'%' WITH GRANT OPTION;
CREATE USER IF NOT EXISTS 'b54repl'@'%' IDENTIFIED WITH mysql_native_password BY 'b54repl_pwd';
GRANT REPLICATION SLAVE, REPLICATION CLIENT ON *.* TO 'b54repl'@'%';
EOF
mysql --socket="$Y_DIR/tmp/mysql.sock" -uroot --force <<'EOF' 2>&1 | tail -2
CHANGE MASTER TO
  MASTER_HOST='b54ghostmaster',
  MASTER_PORT=3306,
  MASTER_USER='b54repl',
  MASTER_PASSWORD='b54repl_pwd',
  MASTER_AUTO_POSITION=1;
EOF
echo "  --- 账号就位复核 (root@% 必须存在) ---"
mysql --socket="$Y_DIR/tmp/mysql.sock" -uroot -e \
  "SELECT user, host, plugin FROM mysql.user WHERE user='root';" 2>&1 | grep -v Warning
echo "  Y 的 Master_Host:"
mysql --socket="$Y_DIR/tmp/mysql.sock" -uroot -e "SHOW SLAVE STATUS\G" 2>&1 | grep -iE "Master_Host|Master_Port|Slave_IO_Running" | head -4

echo ""
echo "  --- Y 上也建一份同构库表 (必须在锁只读之前建) ---"
# 副本本该有和 master 一样的数据。少了这一步, gh-ost 落在 Y 上时会在
# 「database 存在性检查」就 FATAL 1049 Unknown database, 走不到生产的失败点
# (递归找 master -> 解析群内部 hostname -> no such host), general log 也是空的。
mysql --socket="$Y_DIR/tmp/mysql.sock" -uroot --force <<'EOF' 2>&1 | tail -3
SET SESSION cte_max_recursion_depth = 100000;
CREATE DATABASE IF NOT EXISTS b54_test;
USE b54_test;
DROP TABLE IF EXISTS t_b54;
CREATE TABLE t_b54 (
  id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  c1 VARCHAR(64) NOT NULL,
  c2 INT NOT NULL,
  c3 DATETIME NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
INSERT INTO t_b54 (c1, c2, c3)
SELECT CONCAT('row-', n), n, NOW()
FROM (WITH RECURSIVE seq(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM seq WHERE n < 5000)
      SELECT n FROM seq) t;
SELECT COUNT(*) AS rows_on_replica FROM t_b54;
EOF

echo ""
echo "  --- 现在把 Y 锁成真只读副本 (read_only=1, super_read_only=1) ---"
mysql --socket="$Y_DIR/tmp/mysql.sock" -uroot -e \
  "SET GLOBAL read_only=ON; SET GLOBAL super_read_only=ON;" 2>&1 | grep -v Warning
mysql --socket="$Y_DIR/tmp/mysql.sock" -uroot -e \
  "SELECT @@read_only AS ro, @@super_read_only AS sro;" 2>&1 | grep -v Warning

echo ""
echo "########## 4. X: 建测试库/表/用户 ##########"
mysql --socket="$X_DIR/tmp/mysql.sock" -uroot <<'EOF' 2>&1 | tail -3
CREATE USER IF NOT EXISTS 'root'@'%' IDENTIFIED WITH mysql_native_password BY '';
GRANT ALL PRIVILEGES ON *.* TO 'root'@'%' WITH GRANT OPTION;
SET SESSION cte_max_recursion_depth = 100000;
CREATE DATABASE IF NOT EXISTS b54_test;
USE b54_test;
DROP TABLE IF EXISTS t_b54;
CREATE TABLE t_b54 (
  id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  c1 VARCHAR(64) NOT NULL,
  c2 INT NOT NULL,
  c3 DATETIME NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
INSERT INTO t_b54 (c1, c2, c3)
SELECT CONCAT('row-', n), n, NOW()
FROM (WITH RECURSIVE seq(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM seq WHERE n < 5000)
      SELECT n FROM seq) t;
SELECT COUNT(*) AS rows_now FROM t_b54;
EOF

echo ""
echo "########## 5. 转发器 ##########"
# 内联生成转发器脚本 —— 不能依赖外部 scp, 否则 rm -rf /tmp/b54 之后就没了
cat > "$FWD/tcp_fwd.py" <<'PYEOF'
#!/usr/bin/env python3
"""极简多线程 TCP 转发器 (DBA-bug 54 134 dev 演练用)。"""
import socket
import sys
import threading


def _pump(src, dst):
    try:
        while True:
            data = src.recv(65536)
            if not data:
                break
            dst.sendall(data)
    except OSError:
        pass
    finally:
        for s in (src, dst):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


def _handle(client, target):
    try:
        up = socket.create_connection(target, timeout=10)
    except OSError:
        try:
            client.close()
        except OSError:
            pass
        return
    t1 = threading.Thread(target=_pump, args=(client, up), daemon=True)
    t2 = threading.Thread(target=_pump, args=(up, client), daemon=True)
    t1.start()
    t2.start()
    t1.join()
    t2.join()
    for s in (client, up):
        try:
            s.close()
        except OSError:
            pass


def main():
    listen_host, listen_port = sys.argv[1], int(sys.argv[2])
    target_host, target_port = sys.argv[3], int(sys.argv[4])
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((listen_host, listen_port))
    srv.listen(128)
    print("FORWARD %s:%d -> %s:%d" % (listen_host, listen_port, target_host, target_port),
          flush=True)
    while True:
        try:
            client, _addr = srv.accept()
        except OSError:
            continue
        threading.Thread(target=_handle, args=(client, (target_host, target_port)),
                         daemon=True).start()


if __name__ == "__main__":
    main()
PYEOF

pkill -f "[t]cp_fwd.py" 2>/dev/null || true
sleep 1
nohup python3 "$FWD/tcp_fwd.py" 127.0.0.9 16446  127.0.0.2 3307  > "$FWD/fwd_master.log"  2>&1 &
nohup python3 "$FWD/tcp_fwd.py" 127.0.0.9 3307   127.0.0.3 3308  > "$FWD/fwd_atport.log"  2>&1 &
sleep 2
cat "$FWD"/fwd_master.log "$FWD"/fwd_atport.log

echo ""
echo "########## 6. 身份复核 ##########"
echo "--- 127.0.0.9:16446 (instance 配置端口) 应=master 角色 ---"
OUT1=$(mysql -h 127.0.0.9 -P 16446 -uroot -e \
  "SELECT @@hostname AS hostname, @@port AS port, @@read_only AS ro, @@super_read_only AS sro;" 2>&1)
echo "$OUT1" | grep -v Warning
if ! echo "$OUT1" | awk 'NR>1 && $3==0 && $4==0 {ok=1} END{exit !ok}'; then
  echo "  !!! 16446 落点身份不对 (期望 read_only=0 super_read_only=0, 即 master 角色) —— 演练不能继续"; exit 1
fi
echo "--- 127.0.0.9:3307 (= @@port 那个入口) 应=只读副本 ---"
OUT2=$(mysql -h 127.0.0.9 -P 3307 -uroot -e \
  "SELECT @@hostname AS hostname, @@port AS port, @@read_only AS ro, @@super_read_only AS sro;" 2>&1)
echo "$OUT2" | grep -v Warning
if ! echo "$OUT2" | grep -qE "ERROR"; then
  # 输出列: hostname port read_only super_read_only -> 第 3、4 列都必须是 1
  if ! echo "$OUT2" | awk 'NR>1 && $3==1 && $4==1 {ok=1} END{exit !ok}'; then
    echo "  !!! 3307 落点不是只读副本 (期望 read_only=1 super_read_only=1) —— 演练不能继续"; exit 1
  fi
  OUT2B=$(mysql -h 127.0.0.9 -P 3307 -uroot -e "SHOW SLAVE STATUS\G" 2>&1)
  echo "$OUT2B" | grep -iE "Master_Host|Master_Port|Slave_IO_Running" | head -4
  if ! echo "$OUT2B" | grep -q "b54ghostmaster"; then
    echo "  !!! 3307 落点没有复制关系 —— 演练不能继续"; exit 1
  fi
else
  echo "  !!! 3307 连不上 —— 演练不能继续"; exit 1
fi
echo "--- b54ghostmaster 能否解析 (应不能) ---"
getent hosts b54ghostmaster && echo "  !!! 能解析" || echo "  解析失败 (符合预期)"

echo ""
echo "########## SETUP3_OK ##########"
