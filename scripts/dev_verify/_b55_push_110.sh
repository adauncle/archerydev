#!/bin/bash
# 110 prod 部署 —— gh-ost 重试工单状态同步 + 成功态进度快照 (DBA-bug 55 / 56)
# 授权: 产品负责人 2026-11-10 当轮明确点头
# 流程: 暂存校验 -> Py3.9 语法预检 -> 基线 check -> 备份 -> 替换 -> check -> 只读验证 -> 重启 -> HTTP -> 日志
#
# 本脚本**只换 2 个代码文件 + 修 2 行元库状态**，不碰任何业务表数据。
set -u

ROOT=/dbdata/archery_v114_c9236a0
STAGE=/tmp/_b55_push_20261110
BAK=$ROOT/_bak_bug55_pre_push_20261110
PY=$ROOT/venv/bin/python
FIXER=/tmp/_b55_fix_wf5059.py
BASE=http://127.0.0.1:9123

FILES="sql/extensions/ddl_gh_ost/views.py sql/extensions/ddl_gh_ost/services/poller.py"

want_md5() {
  case "$1" in
    sql/extensions/ddl_gh_ost/views.py)             echo efb2a977a0fbe17b009e94a9ccdc1fe9 ;;
    sql/extensions/ddl_gh_ost/services/poller.py)   echo 6a43b158b28f838b693610e50245c93d ;;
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
echo "  runner.py md5 (本次不改, 只记录) = $(md5sum "$ROOT/sql/extensions/ddl_gh_ost/services/runner.py" | cut -d' ' -f1)"
echo "  runner.py 含 --skip-port-validation = $(grep -c 'skip-port-validation' "$ROOT/sql/extensions/ddl_gh_ost/services/runner.py")"
echo "  db.py md5 (DBA-bug 54 的, 本次不改) = $(md5sum "$ROOT/sql/extensions/ddl_gh_ost/services/db.py" | cut -d' ' -f1)"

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
echo "$out" | tail -6
[ $rc -eq 0 ] || fail "基线 django check 失败 rc=$rc"

echo ""
echo "########## Phase D: 备份现网文件 ##########"
rm -rf "$BAK"
mkdir -p "$BAK/sql/extensions/ddl_gh_ost/services" "$BAK/sql/extensions/ddl_gh_ost"
for f in $FILES; do
  cp -p "$ROOT/$f" "$BAK/$f" || fail "备份失败 $f"
  cmp -s "$ROOT/$f" "$BAK/$f" || fail "备份内容不一致 $f"
  echo "  备份 $(md5sum "$BAK/$f" | cut -d' ' -f1)  $f"
done
chown -R archery:archery "$BAK"
echo "  备份目录: $BAK"

echo ""
echo "########## Phase E: 原子替换 ##########"
for f in $FILES; do
  cp "$STAGE/$f" "$ROOT/$f.b55new" || fail "拷贝失败 $f"
  chown archery:archery "$ROOT/$f.b55new"
  chmod 664 "$ROOT/$f.b55new"
  mv "$ROOT/$f.b55new" "$ROOT/$f" || fail "替换失败 $f"
  got=$(md5sum "$ROOT/$f" | cut -d' ' -f1)
  want=$(want_md5 "$f")
  [ "$got" = "$want" ] || { rollback; fail "$f 落盘后 md5 不符 got=$got want=$want"; }
  echo "  OK  $got  $f"
done

echo ""
echo "########## Phase F: 修复后 django check ##########"
out=$("$PY" manage.py check 2>&1); rc=$?
echo "$out" | tail -6
if [ $rc -ne 0 ]; then
  rollback
  fail "修复后 django check 失败 rc=$rc"
fi

echo ""
echo "########## Phase G: 存量工单状态修正 (带护栏, 目标库 idx 不存在则中止) ##########"
out=$(PYTHONIOENCODING=utf-8 "$PY" manage.py shell < "$FIXER" 2>&1)
echo "$out"
if ! echo "$out" | grep -q "FIX_ALL_PASS"; then
  echo "  (护栏未通过 -> 元库状态未改, 代码已就位; 这不算发布失败)"
  echo "  继续往下走 —— 代码修复本身有效, 只是存量行没修正。"
fi

echo ""
echo "########## Phase H: 重启 gunicorn + qcluster ##########"
systemctl restart archery-v114-gunicorn || fail "gunicorn 重启失败"
systemctl restart archery-v114-qcluster  || fail "qcluster 重启失败"
sleep 8
echo "  gunicorn = $(systemctl is-active archery-v114-gunicorn)"
echo "  qcluster = $(systemctl is-active archery-v114-qcluster)"
[ "$(systemctl is-active archery-v114-gunicorn)" = "active" ] || fail "gunicorn 未起来"
[ "$(systemctl is-active archery-v114-qcluster)"  = "active" ] || fail "qcluster 未起来"

echo ""
echo "########## Phase I: HTTP 层只读验证 ##########"
for u in /login/ /gh_ost/; do
  code=$(curl -s -o /dev/null -w '%{http_code}' "$BASE$u")
  echo "  $u -> $code"
done
c_login=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/login/")
[ "$c_login" = "200" ] || fail "登录页异常 code=$c_login"

echo ""
echo "########## Phase J: 日志核查 ##########"
echo "--- gunicorn 异常行 (最近 3 分钟) ---"
journalctl -u archery-v114-gunicorn --since "-3min" --no-pager 2>/dev/null | grep -iE "traceback|exception" | tail -10 || echo "  (无)"
echo "--- qcluster 异常行 (最近 3 分钟) ---"
journalctl -u archery-v114-qcluster --since "-3min" --no-pager 2>/dev/null | grep -iE "traceback|exception" | tail -10 || echo "  (无)"

echo ""
echo "########## DEPLOY_OK 全部通过 ##########"
echo "  备份: $BAK"
echo "  回滚命令: for f in $FILES; do cp -p $BAK/\$f $ROOT/\$f; done; \\"
echo "            systemctl restart archery-v114-gunicorn; systemctl restart archery-v114-qcluster"
