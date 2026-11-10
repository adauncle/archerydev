#!/bin/bash
# 110 prod 部署 —— 可写入库被误判成「只读副本」修复 (DBA-bug 57, commit 72161f9)
# 授权: 产品负责人 2026-11-10 当轮明确点头
# 流程: 暂存校验 -> Py3.9 语法预检 -> 基线 check -> 基线 md5 核对 -> 备份 -> 替换
#       -> check -> 只读验证 -> 重启 -> HTTP -> 日志
#
# 本脚本**只在 110 prod 上执行**（scp 过去后 bash 执行），全程不碰真实业务库：
# 验证段只读 server 级变量 + 跑预检，不建表不写库不执行任何 DDL。
set -u

ROOT=/dbdata/archery_v114_c9236a0
STAGE=/tmp/_b57_push_20261110
BAK=$ROOT/_bak_b57_pre_push_20261110
PY=$ROOT/venv/bin/python
VER=/tmp/_b57_verify_110.py
BASE=http://127.0.0.1:9123

FILES="sql/extensions/ddl_gh_ost/services/db.py sql/extensions/ddl_gh_ost/services/precheck.py"

# runner.py **本次不改**（DBA-bug 46 的 --skip-port-validation 必须保留）
RUNNER=sql/extensions/ddl_gh_ost/services/runner.py

want_md5() {
  case "$1" in
    sql/extensions/ddl_gh_ost/services/db.py)       echo 5820b810875ac03c8c2c43cb23392a0e ;;
    sql/extensions/ddl_gh_ost/services/precheck.py) echo b2c67f362dad1d5664a3d302f5b108b1 ;;
    *) echo "" ;;
  esac
}

# 现网应该是 e24feaf (DBA-bug 54/55/56 发布后) 的版本 —— 不一致说明有人改过, 中止
base_md5() {
  case "$1" in
    sql/extensions/ddl_gh_ost/services/db.py)       echo 3abdded8efebea299d2197a62ae4232b ;;
    sql/extensions/ddl_gh_ost/services/precheck.py) echo 2c5e521a3371faffb50a5743cf919f54 ;;
    *) echo "" ;;
  esac
}

fail() { echo ""; echo "########## !!! FAIL: $* ##########"; echo ""; exit 1; }

rollback() {
  echo ""
  echo "### >>> 自动回滚 <<<"
  for f in $FILES; do
    if [ -f "$BAK/$f" ]; then
      cp -p "$BAK/$f" "$ROOT/$f" && chown archery:archery "$ROOT/$f" && chmod 664 "$ROOT/$f"
      echo "    restored $f  ($(md5sum "$ROOT/$f" | cut -d' ' -f1))"
    else
      echo "    !!! 备份缺失, 无法还原 $f"
    fi
  done
  systemctl restart archery-v114-gunicorn >/dev/null 2>&1
  systemctl restart archery-v114-qcluster  >/dev/null 2>&1
  sleep 4
  echo "### >>> 回滚完成, 服务已重启 <<<"
  echo ""
}

echo "########## Phase 0: 环境快照 ##########"
echo "  root   = $ROOT"
echo "  python = $("$PY" -V 2>&1)"
echo "  gunicorn = $(systemctl is-active archery-v114-gunicorn)"
echo "  qcluster = $(systemctl is-active archery-v114-qcluster)"
echo "  runner.py md5 (本次不改, 只记录) = $(md5sum "$ROOT/$RUNNER" | cut -d' ' -f1)"
echo "  runner.py 是否含 --skip-port-validation = $(grep -c 'skip-port-validation' "$ROOT/$RUNNER")"
[ -f "$ROOT/$RUNNER" ] || fail "runner.py 不存在, DBA-bug 46 的修复丢了"

echo ""
echo "########## Phase A: 暂存区 md5 校验 ##########"
for f in $FILES; do
  [ -f "$STAGE/$f" ] || fail "暂存区缺文件 $f"
  got=$(md5sum "$STAGE/$f" | cut -d' ' -f1)
  want=$(want_md5 "$f")
  [ "$got" = "$want" ] || fail "$f md5 不符 got=$got want=$want"
  echo "  OK  $got  $f"
done

echo ""
echo "########## Phase B: Python 3.9 语法预检 (110 prod 解释器) ##########"
for f in $FILES; do
  if "$PY" -m py_compile "$STAGE/$f" 2>&1; then
    echo "  OK  py_compile $f"
  else
    fail "py_compile 失败 $f"
  fi
done

echo ""
echo "########## Phase C: 基线 django check (旧代码, 确认环境本身干净) ##########"
cd "$ROOT" || fail "cd $ROOT"
out=$("$PY" manage.py check 2>&1); rc=$?
echo "$out" | tail -8
[ $rc -eq 0 ] || fail "基线 django check 失败 rc=$rc"

echo ""
echo "########## Phase D: 现网基线 md5 核对 (防覆盖别人的改动) ##########"
for f in $FILES; do
  got=$(md5sum "$ROOT/$f" | cut -d' ' -f1)
  want=$(base_md5 "$f")
  if [ "$got" != "$want" ]; then
    fail "$f 现网版本与预期基线不符 got=$got want=$want —— 有人改过, 请人工确认后再发"
  fi
  echo "  OK  $got  $f (与 e24feaf 一致)"
done

echo ""
echo "########## Phase E: 备份现网文件 ##########"
rm -rf "$BAK"
mkdir -p "$BAK/sql/extensions/ddl_gh_ost/services"
for f in $FILES; do
  cp -p "$ROOT/$f" "$BAK/$f" || fail "备份失败 $f"
  cmp -s "$ROOT/$f" "$BAK/$f" || fail "备份内容不一致 $f"
  echo "  备份 $(md5sum "$BAK/$f" | cut -d' ' -f1)  $f"
done
chown -R archery:archery "$BAK"
echo "  备份目录: $BAK"

echo ""
echo "########## Phase F: 原子替换 ##########"
for f in $FILES; do
  cp "$STAGE/$f" "$ROOT/$f.b57new" || fail "拷贝失败 $f"
  chown archery:archery "$ROOT/$f.b57new"
  chmod 664 "$ROOT/$f.b57new"
  mv "$ROOT/$f.b57new" "$ROOT/$f" || fail "替换失败 $f"
  got=$(md5sum "$ROOT/$f" | cut -d' ' -f1)
  want=$(want_md5 "$f")
  [ "$got" = "$want" ] || { rollback; fail "$f 落盘后 md5 不符 got=$got want=$want"; }
  echo "  OK  $got  $f"
done

echo ""
echo "########## Phase G: 修复后 django check ##########"
out=$("$PY" manage.py check 2>&1); rc=$?
echo "$out" | tail -8
if [ $rc -ne 0 ]; then
  rollback
  fail "修复后 django check 失败 rc=$rc"
fi

echo ""
echo "########## Phase H: Django 层只读验证 (真实生产实例, 不写任何数据) ##########"
out=$(PYTHONIOENCODING=utf-8 "$PY" manage.py shell < "$VER" 2>&1)
echo "$out"
if ! echo "$out" | grep -q "VERIFY_ALL_PASS"; then
  rollback
  fail "Django 层验证未全过, 已回滚"
fi

echo ""
echo "########## Phase I: 重启 gunicorn + qcluster ##########"
systemctl restart archery-v114-gunicorn || fail "gunicorn 重启失败"
systemctl restart archery-v114-qcluster  || fail "qcluster 重启失败"
sleep 8
echo "  gunicorn = $(systemctl is-active archery-v114-gunicorn)"
echo "  qcluster = $(systemctl is-active archery-v114-qcluster)"
[ "$(systemctl is-active archery-v114-gunicorn)" = "active" ] || fail "gunicorn 未起来"
[ "$(systemctl is-active archery-v114-qcluster)"  = "active" ] || fail "qcluster 未起来"

echo ""
echo "########## Phase J: HTTP 层只读验证 ##########"
for u in /login/ /gh_ost/ /__zzz_not_a_real_path_zzz/; do
  code=$(curl -s -o /dev/null -w '%{http_code}' "$BASE$u")
  echo "  $u -> $code"
done
c_login=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/login/")
[ "$c_login" = "200" ] || fail "登录页异常 code=$c_login"

echo ""
echo "########## Phase K: 日志核查 ##########"
echo "--- gunicorn 异常行 (最近 3 分钟) ---"
journalctl -u archery-v114-gunicorn --since "-3min" --no-pager 2>/dev/null | grep -iE "traceback|error|exception" | tail -15 || echo "  (无)"
echo "--- qcluster 异常行 (最近 3 分钟) ---"
journalctl -u archery-v114-qcluster --since "-3min" --no-pager 2>/dev/null | grep -iE "traceback|error|exception" | tail -15 || echo "  (无)"

echo ""
echo "########## DEPLOY_OK 全部通过 ##########"
echo "  备份: $BAK"
echo "  回滚命令: for f in $FILES; do cp -p $BAK/\$f $ROOT/\$f; done; \\"
echo "            systemctl restart archery-v114-gunicorn; systemctl restart archery-v114-qcluster"
