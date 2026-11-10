#!/bin/bash
# DBA-bug 54 —— 最终合并 A/B (Y 已是真只读副本 super_read_only=1, 与生产一致)
#   A: 旧行为 (端口被换成 @@port -> 落只读副本) -> 必须失败
#   B: 新行为 (保持配置端口 -> 落 master)       -> 必须成功
set -u
BASE=/tmp/b54
OUT=/tmp/b54/out
GROUP=127.0.0.9
PROXY=16446
mkdir -p "$OUT"

echo "########## 0. 身份 + 命令 ##########"
cd /opt/archery/prod || exit 1
GEN=$(PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell < /tmp/_b54_gen_cmd.py 2>&1)
echo "$GEN" | grep -E "^(DETECTED_PORT|PRECHECK_)"
CMD_NEW=$(echo "$GEN" | grep '^CMD_NEW=' | cut -d= -f2-)
CMD_OLD=$(echo "$GEN" | grep '^CMD_OLD=' | cut -d= -f2-)

echo ""
echo "--- 落点身份 (配置端口 16446 应=master; @@port 3307 应=只读副本) ---"
OUT1=$(mysql -h $GROUP -P $PROXY -uroot -e \
  "SELECT @@port AS port, @@read_only AS ro, @@super_read_only AS sro;" 2>&1)
echo "$OUT1" | grep -v Warning
OUT2=$(mysql -h $GROUP -P 3307 -uroot -e \
  "SELECT @@port AS port, @@read_only AS ro, @@super_read_only AS sro;" 2>&1)
echo "$OUT2" | grep -v Warning
if ! echo "$OUT1" | awk 'NR>1 && $2==0 && $3==0 {ok=1} END{exit !ok}'; then
  echo "  !!! 16446 落点不是 master 角色 —— 演练无效, 中止"; exit 1
fi
if ! echo "$OUT2" | awk 'NR>1 && $2==1 && $3==1 {ok=1} END{exit !ok}'; then
  echo "  !!! 3307 落点不是只读副本 —— 演练无效, 中止"; exit 1
fi
mysql -h $GROUP -P 3307 -uroot -e "SHOW SLAVE STATUS\G" 2>&1 | grep -iE "Master_Host|Master_Port" | head -2
echo "--- 副本上必须有 b54_test 库 (否则 gh-ost 会早退在 1049, 走不到生产的失败点) ---"
mysql -h $GROUP -P 3307 -uroot -e \
  "SELECT COUNT(*) AS rows_on_replica FROM b54_test.t_b54;" 2>&1 | grep -v Warning

echo ""
echo "--- general log 第 1 段: 预检阶段 (新代码的落点身份探测) ---"
GL=$BASE/y/tmp/general.log
grep -aiE "select|show" "$GL" 2>/dev/null \
  | grep -aviE "general_log|@@session|performance_schema.setup_instruments|SET @|information_schema|SHOW WARNINGS|SHOW GLOBAL VARIABLES|SHOW MASTER STATUS|SHOW BINARY LOGS|grants for current_user" \
  | sed -E 's/^[0-9T:.+-]+ +[0-9]+ +Query[[:space:]]*//' | sort -u | head -40
cp "$GL" "$OUT/general_precheck.log" 2>/dev/null || true

echo ""
echo "########## 1. 重置 X 测试表 ##########"
mysql --socket="$BASE/x/tmp/mysql.sock" -uroot <<'EOF' 2>&1 | grep -v Warning
SET SESSION cte_max_recursion_depth = 100000;
USE b54_test;
DROP TABLE IF EXISTS _t_b54_gho;
DROP TABLE IF EXISTS _t_b54_del;
DROP TABLE IF EXISTS _t_b54_ghc;
DROP TABLE IF EXISTS t_b54;
CREATE TABLE t_b54 (id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY, c1 VARCHAR(64) NOT NULL, c2 INT NOT NULL, c3 DATETIME NOT NULL) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
INSERT INTO t_b54 (c1, c2, c3) SELECT CONCAT('row-', n), n, NOW()
FROM (WITH RECURSIVE seq(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM seq WHERE n < 5000) SELECT n FROM seq) t;
SELECT COUNT(*) AS rows_before FROM t_b54;
EOF

echo ""
echo "########## A. 旧行为: --port=3307 (落只读副本) ##########"
# general_log 由 setup2 的 my.cnf 直接打开 (Y 有 super_read_only=ON,
# SET GLOBAL 会被 1290 拒掉 —— 这就是踩过的坑), 这里只做确认 + 清空,
# 让第 2 段只留 gh-ost 自己的 SQL。
mysql --socket="$BASE/y/tmp/mysql.sock" -uroot -e "SHOW VARIABLES LIKE 'general_log';" 2>&1 | grep -v Warning
: > "$GL" 2>/dev/null || true
eval "$CMD_OLD" > "$OUT/final_old.log" 2>&1
rc_old=$?
echo "    exit code = $rc_old   (期望 != 0)"
grep -iE "starting gh-ost|Migrating|Inspector initiated|Recursively searching|no such host|FATAL|read-only" "$OUT/final_old.log" | head -10
echo ""
echo "--- general log 第 2 段: gh-ost 自己在副本上发的 SQL ---"
grep -aiE "select|show" "$GL" 2>/dev/null \
  | grep -aviE "general_log|@@session|performance_schema.setup_instruments|SET @|INFORMATION_SCHEMA|information_schema|SHOW WARNINGS|SHOW GLOBAL VARIABLES|SHOW MASTER STATUS|SHOW BINARY LOGS|grants for current_user" \
  | sed -E 's/^[0-9T:.+-]+ +[0-9]+ +Query[[:space:]]*//' | sort -u | head -40
cp "$GL" "$OUT/general_ghost.log" 2>/dev/null || true
# 不关 general_log —— super_read_only 实例上 SET GLOBAL general_log=OFF 会被拒(1290);
# 收场由 _b54_cleanup.sh 直接停实例解决。

echo ""
echo "########## B. 新行为: --port=16446 (落 master) ##########"
eval "$CMD_NEW" > "$OUT/final_new.log" 2>&1
rc_new=$?
echo "    exit code = $rc_new   (期望 0)"
grep -iE "starting gh-ost|Migrating|Inspector initiated|Recursively searching|FATAL|Copy: 5000/5000|magic cut-over|Success" "$OUT/final_new.log" | head -12

echo ""
echo "########## 2. 结果核验 ##########"
mysql --socket="$BASE/x/tmp/mysql.sock" -uroot -e \
  "SHOW INDEX FROM b54_test.t_b54; SELECT COUNT(*) AS rows_after FROM b54_test.t_b54;" 2>&1 | grep -v Warning | head -8
echo "--- 残留影子表 (应只有 t_b54) ---"
mysql --socket="$BASE/x/tmp/mysql.sock" -uroot -e \
  "SELECT TABLE_NAME FROM information_schema.TABLES WHERE TABLE_SCHEMA='b54_test';" 2>&1 | grep -v Warning

echo ""
echo "########## 3. 判定 ##########"
IDX=$(mysql --socket="$BASE/x/tmp/mysql.sock" -uroot -e "SHOW INDEX FROM b54_test.t_b54;" 2>/dev/null | grep -c idx_c2)
ROWS=$(mysql --socket="$BASE/x/tmp/mysql.sock" -uroot -e "SELECT COUNT(*) FROM b54_test.t_b54;" 2>/dev/null | tail -1)
SHADOW=$(mysql --socket="$BASE/x/tmp/mysql.sock" -uroot -e \
  "SELECT COUNT(*) FROM information_schema.TABLES WHERE TABLE_SCHEMA='b54_test' AND TABLE_NAME LIKE '\_t\_b54%';" 2>/dev/null | tail -1)
# A 必须「挂在副本上」而不是别的偶然原因 —— 日志里要能看到 Inspector 落在 Y(3308)
LANDED_ON_REPLICA=$(grep -c "Inspector initiated on archery:3308" "$OUT/final_old.log")
if [ "$rc_old" -ne 0 ] && [ "$LANDED_ON_REPLICA" -ge 1 ]; then
  echo "  A(旧行为 落只读副本): 失败 (rc=$rc_old) ✅ —— 且日志证实 Inspector 落在副本 3308"
else
  echo "  A(旧行为): !!! 判定不成立 (rc=$rc_old, 落在副本证据=$LANDED_ON_REPLICA)"
fi
if [ "$rc_new" -eq 0 ] && [ "$IDX" -ge 1 ]; then
  echo "  B(新行为 落 master): 迁移成功, idx_c2 已落地 ✅ (命中 $IDX 行)"
else
  echo "  B(新行为): !!! 未成功 (rc=$rc_new, idx=$IDX)"
fi
if [ "$ROWS" = "5000" ]; then
  echo "  数据无损: 5000 行 ✅"
else
  echo "  数据无损: !!! 行数 = $ROWS (期望 5000)"
fi
if [ "$SHADOW" = "0" ]; then
  echo "  无残留影子表 ✅"
else
  echo "  无残留影子表: !!! 残留 $SHADOW 张"
fi
echo ""
echo "########## FINAL_AB_DONE (logs: $OUT) ##########"
