#!/bin/bash
# 110 prod 部署 —— 数据导出审批组修复 (DBA-bug 53, commit 43ec0fe)
# 授权: 产品负责人 2026-11-02 当轮明确点头
# 流程: 暂存校验 -> Py3.9 语法预检 -> 基线 check -> 备份 -> 替换 -> check -> 只读验证 -> 重启 -> HTTP -> 日志
set -u

ROOT=/dbdata/archery_v114_c9236a0
STAGE=/tmp/_b53_push_20261102
BAK=$ROOT/_bak_bug53_pre_push_20261102
PY=$ROOT/venv/bin/python
VER=/tmp/_b53_verify_110.py
BASE=http://127.0.0.1:9123

FILES="sql/utils/sql_export.py sql/views.py sql/urls.py sql/templates/sqlexportsubmit_v0.html sql/templates/sqlexportworkflow_detail.html"

want_md5() {
  case "$1" in
    sql/utils/sql_export.py)                  echo a67dc46c1b26e4aac2424a865e60148c ;;
    sql/views.py)                             echo fee7762c066925418ec9d9624da40e87 ;;
    sql/urls.py)                              echo 2d1d39155e883e5a6a3dd69670c8017c ;;
    sql/templates/sqlexportsubmit_v0.html)    echo 1c7bb76081c58ba64df204a4594c9bdb ;;
    sql/templates/sqlexportworkflow_detail.html) echo cd79c2649619eb132bae4be80cb322a6 ;;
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
      echo "    restored $f"
    fi
  done
  systemctl restart archery-v114-gunicorn >/dev/null 2>&1
  systemctl restart archery-v114-qcluster  >/dev/null 2>&1
  sleep 4
  echo "### >>> 回滚完成, 服务已重启 <<<"
  echo ""
}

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
"$PY" -V
for f in sql/utils/sql_export.py sql/views.py sql/urls.py; do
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
echo "########## Phase D: 备份现网文件 ##########"
rm -rf "$BAK"
mkdir -p "$BAK/sql/utils" "$BAK/sql/templates"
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
  cp "$STAGE/$f" "$ROOT/$f.b53new" || fail "拷贝失败 $f"
  chown archery:archery "$ROOT/$f.b53new"
  chmod 664 "$ROOT/$f.b53new"
  mv "$ROOT/$f.b53new" "$ROOT/$f" || fail "替换失败 $f"
  got=$(md5sum "$ROOT/$f" | cut -d' ' -f1)
  want=$(want_md5 "$f")
  [ "$got" = "$want" ] || { rollback; fail "$f 落盘后 md5 不符 got=$got want=$want"; }
  echo "  OK  $got  $f"
done

echo ""
echo "########## Phase F: 修复后 django check ##########"
out=$("$PY" manage.py check 2>&1); rc=$?
echo "$out" | tail -8
if [ $rc -ne 0 ]; then
  rollback
  fail "修复后 django check 失败 rc=$rc"
fi

echo ""
echo "########## Phase G: Django 层只读验证 (真实生产数据) ##########"
out=$(PYTHONIOENCODING=utf-8 "$PY" manage.py shell < "$VER" 2>&1)
echo "$out"
if ! echo "$out" | grep -q "VERIFY_ALL_PASS"; then
  rollback
  fail "Django 层验证未全过, 已回滚"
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
for u in /login/ /sqlexportsubmit_v0/ /sqlexportsubmit_groups/ /__zzz_not_a_real_path_zzz/; do
  code=$(curl -s -o /dev/null -w '%{http_code}' "$BASE$u")
  echo "  $u -> $code"
done
c_login=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/login/")
c_api=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/sqlexportsubmit_groups/")
c_fake=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/__zzz_not_a_real_path_zzz/")
[ "$c_login" = "200" ] || fail "登录页异常 code=$c_login"
if [ "$c_fake" = "404" ]; then
  [ "$c_api" = "302" ] || fail "新路由未生效 code=$c_api (期望 302)"
  echo "  路由判定: 新路由 302 vs 不存在路径 404 => 路由已注册"
else
  echo "  路由判定: 不存在路径返回 $c_fake (中间件统一重定向), HTTP 层不可区分;"
  echo "            但 Phase G 的 reverse() 已在 Django 层证明路由注册成功"
fi

echo ""
echo "########## Phase J: 日志核查 ##########"
echo "--- gunicorn (最近 3 分钟) ---"
journalctl -u archery-v114-gunicorn --since "-3min" --no-pager 2>/dev/null | tail -25
echo "--- gunicorn 异常行 ---"
journalctl -u archery-v114-gunicorn --since "-3min" --no-pager 2>/dev/null | grep -iE "traceback|error|exception" | tail -15 || echo "  (无)"
echo "--- qcluster (最近 3 分钟) ---"
journalctl -u archery-v114-qcluster --since "-3min" --no-pager 2>/dev/null | tail -15
echo "--- qcluster 异常行 ---"
journalctl -u archery-v114-qcluster --since "-3min" --no-pager 2>/dev/null | grep -iE "traceback|error|exception" | tail -15 || echo "  (无)"

echo ""
echo "########## DEPLOY_OK 全部通过 ##########"
