#!/bin/bash
# 110 prod 部署 —— DDL 跨库同步增加 Doris 目标库支持 (Phase 2 · 只发代码)
# 授权: 产品负责人 2026-11-20 当轮明确点头 —— 「只发代码到 110 prod：应用 migration 0005
#       + 重启服务，不建库对、不接生产流量」
#
# 本次发布范围 (严格限定):
#   - 替换 5 个 ddl_sync 代码/模板文件 + 新增 1 个 migration 文件
#   - 应用 migration ddl_sync 0005 (3 个 AddField, 带默认值, 纯增量)
#   - 重启 gunicorn + qcluster
#   - **不创建任何 DdlSyncPair** / **不接生产流量** / 不碰任何真实业务库
#
# 流程: 环境快照 -> 暂存校验 -> Py3.9 预检 -> 基线 django check -> 基线 md5 核对
#       -> 备份 -> 原子替换 -> django check -> makemigrations --check -> migrate
#       -> 只读验证 -> 重启 -> HTTP -> 日志
#
# 失败自动回滚: 还原 5 个文件 + 反向 migrate 回 0004 + 删掉新 migration 文件 + 重启
set -u

ROOT=/dbdata/archery_v114_c9236a0
STAGE=/tmp/_doris_p2_stage_20261120
BAK=$ROOT/_bak_doris_sync_pre_push_20261120
PY=$ROOT/venv/bin/python
VER=/tmp/_doris_p2_verify_110.py
BASE=http://127.0.0.1:9123
MIG=sql/extensions/ddl_sync/migrations/0005_ddlsyncpair_target_table_prefix_and_more.py

# 要替换的 5 个现有文件 + 1 个新增 migration
CODE_FILES="sql/extensions/ddl_sync/models.py sql/extensions/ddl_sync/forms.py sql/extensions/ddl_sync/services/sync_trigger.py sql/extensions/ddl_sync/templates/ddl_sync/pair_form.html sql/extensions/ddl_sync/templates/ddl_sync/pair_detail.html"
ALL_FILES="$CODE_FILES $MIG"

# 新版 md5 (本地 git 9af929d)
want_md5() {
  case "$1" in
    sql/extensions/ddl_sync/models.py)                             echo 40246481e27bfc29d06715907fbc1369 ;;
    sql/extensions/ddl_sync/forms.py)                              echo 7400fe21f8ebe47bb1096226cca201b4 ;;
    sql/extensions/ddl_sync/services/sync_trigger.py)              echo 479e8327af72d6fe978c44f63d272a1b ;;
    sql/extensions/ddl_sync/templates/ddl_sync/pair_form.html)     echo 230341028f06b8a803aa968d28a08bfb ;;
    sql/extensions/ddl_sync/templates/ddl_sync/pair_detail.html)   echo b09a71611be08d3c1f09e09531f7ca20 ;;
    $MIG)                                                         echo 268e46fbcd440a1cfa1c711c8de7322d ;;
    *) echo "" ;;
  esac
}

# 现网基线 md5 (= 本地 git c61ce0d, 发布前已逐字节核对过)
base_md5() {
  case "$1" in
    sql/extensions/ddl_sync/models.py)                             echo eb79010153651fe5c7508feb7ba2f4a8 ;;
    sql/extensions/ddl_sync/forms.py)                              echo 259a995bbd92e761ce4897d0dad5819c ;;
    sql/extensions/ddl_sync/services/sync_trigger.py)              echo f9a8d70626003078614e1e2bb067f462 ;;
    sql/extensions/ddl_sync/templates/ddl_sync/pair_form.html)     echo 3597419fcb0125a5d1db8aa4f8e2f435 ;;
    sql/extensions/ddl_sync/templates/ddl_sync/pair_detail.html)   echo 9fc37e1b3d30a9e0765f0683978255f9 ;;
    *) echo "" ;;
  esac
}

fail() { echo ""; echo "########## !!! FAIL: $* ##########"; echo ""; exit 1; }

rollback() {
  echo ""
  echo "### >>> 自动回滚 <<<"
  # 1) 还原 5 个被替换的文件
  for f in $CODE_FILES; do
    if [ -f "$BAK/$f" ]; then
      cp -p "$BAK/$f" "$ROOT/$f" && chown archery:archery "$ROOT/$f" && chmod 664 "$ROOT/$f"
      echo "    restored $f  ($(md5sum "$ROOT/$f" | cut -d' ' -f1))"
    else
      echo "    !!! 备份缺失, 无法还原 $f"
    fi
  done
  # 2) 反向 migration (把 0005 撤掉, 只影响 Archery 元库的 ddl_sync 扩展表)
  cd "$ROOT" || return
  PYTHONIOENCODING=utf-8 "$PY" manage.py migrate ddl_sync 0004 2>&1 | tail -6
  # 3) 删掉新增的 migration 文件
  rm -f "$ROOT/$MIG"
  find "$ROOT/sql/extensions/ddl_sync/migrations/__pycache__" -name "0005_*" -delete 2>/dev/null || true
  # 4) 重启
  systemctl restart archery-v114-gunicorn >/dev/null 2>&1
  systemctl restart archery-v114-qcluster  >/dev/null 2>&1
  sleep 6
  echo "### >>> 回滚完成, 服务已重启 <<<"
  echo "  gunicorn = $(systemctl is-active archery-v114-gunicorn)"
  echo "  qcluster = $(systemctl is-active archery-v114-qcluster)"
  echo ""
}

echo "########## Phase 0: 环境快照 ##########"
echo "  root   = $ROOT"
echo "  python = $("$PY" -V 2>&1)"
echo "  django = $("$PY" -c 'import django;print(django.get_version())' 2>&1 | tail -1)"
echo "  gunicorn = $(systemctl is-active archery-v114-gunicorn)"
echo "  qcluster = $(systemctl is-active archery-v114-qcluster)"
cd "$ROOT" || fail "cd $ROOT"

# 发布前的同步历史条数 (发布后要比对没新增)
HIST_BEFORE=$(PYTHONIOENCODING=utf-8 "$PY" manage.py shell 2>/dev/null <<'PYEOF' | grep '^HISTCOUNT ' | awk '{print $2}'
from sql.extensions.ddl_sync.models import DdlSyncHistory
print("HISTCOUNT", DdlSyncHistory.objects.count())
PYEOF
)
echo "  DdlSyncHistory 发布前条数 = ${HIST_BEFORE:-未知}"
[ -n "${HIST_BEFORE:-}" ] || fail "取不到发布前 history 条数"

echo ""
echo "########## Phase A: 暂存区 md5 校验 ##########"
for f in $ALL_FILES; do
  [ -f "$STAGE/$f" ] || fail "暂存区缺文件 $f"
  got=$(md5sum "$STAGE/$f" | cut -d' ' -f1)
  want=$(want_md5 "$f")
  [ "$got" = "$want" ] || fail "$f 暂存区 md5 不符 got=$got want=$want"
  echo "  OK  $got  $f"
done

echo ""
echo "########## Phase B: Python 3.9 语法预检 (110 prod 解释器) ##########"
for f in $CODE_FILES "$MIG"; do
  case "$f" in
    *.py)
      if "$PY" -m py_compile "$STAGE/$f" 2>&1; then
        echo "  OK  py_compile $f"
      else
        fail "py_compile 失败 $f"
      fi
      ;;
  esac
done

echo ""
echo "########## Phase C: 基线 django check (旧代码, 确认环境本身干净) ##########"
out=$("$PY" manage.py check 2>&1); rc=$?
echo "$out" | tail -6
[ $rc -eq 0 ] || fail "基线 django check 失败 rc=$rc"

echo ""
echo "########## Phase D: 现网基线 md5 核对 (防覆盖别人的改动) ##########"
for f in $CODE_FILES; do
  got=$(md5sum "$ROOT/$f" | cut -d' ' -f1)
  want=$(base_md5 "$f")
  if [ "$got" != "$want" ]; then
    fail "$f 现网版本与预期基线不符 got=$got want=$want —— 有人改过, 中止"
  fi
  echo "  OK  $got  $f"
done
if [ -f "$ROOT/$MIG" ]; then
  fail "migration 0005 已存在 —— 可能已发过, 中止 (不要重复应用)"
fi
echo "  OK  migration 0005 现网不存在 (可安全新增)"

echo ""
echo "########## Phase E: 备份现网文件 ##########"
rm -rf "$BAK"
for f in $CODE_FILES; do
  mkdir -p "$BAK/$(dirname "$f")"
  cp -p "$ROOT/$f" "$BAK/$f" || fail "备份失败 $f"
  cmp -s "$ROOT/$f" "$BAK/$f" || fail "备份内容不一致 $f"
  echo "  备份 $(md5sum "$BAK/$f" | cut -d' ' -f1)  $f"
done
chown -R archery:archery "$BAK"
echo "  备份目录: $BAK"

echo ""
echo "########## Phase F: 原子替换 ##########"
for f in $ALL_FILES; do
  mkdir -p "$ROOT/$(dirname "$f")"
  cp "$STAGE/$f" "$ROOT/$f.dorisnew" || fail "拷贝失败 $f"
  chown archery:archery "$ROOT/$f.dorisnew"
  chmod 664 "$ROOT/$f.dorisnew"
  mv "$ROOT/$f.dorisnew" "$ROOT/$f" || fail "替换失败 $f"
  got=$(md5sum "$ROOT/$f" | cut -d' ' -f1)
  want=$(want_md5 "$f")
  [ "$got" = "$want" ] || { rollback; fail "$f 落盘后 md5 不符 got=$got want=$want"; }
  echo "  OK  $got  $f"
done

echo ""
echo "########## Phase G: 修复后 django check ##########"
out=$("$PY" manage.py check 2>&1); rc=$?
echo "$out" | tail -6
if [ $rc -ne 0 ]; then
  rollback
  fail "修复后 django check 失败 rc=$rc"
fi

echo ""
echo "########## Phase H: makemigrations --check (migration 必须与 models 完全一致) ##########"
out=$("$PY" manage.py makemigrations --check --dry-run ddl_sync 2>&1); rc=$?
echo "$out" | tail -6
if [ $rc -ne 0 ] || ! echo "$out" | grep -q "No changes detected"; then
  rollback
  fail "makemigrations --check 未通过 (migration 与 models 不一致)"
fi

echo ""
echo "########## Phase I: 应用 migration ddl_sync 0005 ##########"
out=$("$PY" manage.py migrate ddl_sync 2>&1); rc=$?
echo "$out" | tail -12
if [ $rc -ne 0 ]; then
  rollback
  fail "migrate 失败 rc=$rc"
fi
echo "--- 迁移后状态 ---"
"$PY" manage.py showmigrations ddl_sync 2>&1 | tail -8
if ! "$PY" manage.py showmigrations ddl_sync 2>&1 | grep -q "\[X\] 0005"; then
  rollback
  fail "migration 0005 未生效"
fi

echo ""
echo "########## Phase J: Django 层只读验证 (不建库对 / 不写任何业务数据) ##########"
out=$(HIST_BEFORE=$HIST_BEFORE PYTHONIOENCODING=utf-8 "$PY" manage.py shell < "$VER" 2>&1)
echo "$out"
if ! echo "$out" | grep -q "VERIFY_ALL_PASS"; then
  rollback
  fail "Django 层验证未全过, 已回滚"
fi

echo ""
echo "########## Phase K: 重启 gunicorn + qcluster ##########"
systemctl restart archery-v114-gunicorn || fail "gunicorn 重启失败"
systemctl restart archery-v114-qcluster  || fail "qcluster 重启失败"
sleep 8
echo "  gunicorn = $(systemctl is-active archery-v114-gunicorn)"
echo "  qcluster = $(systemctl is-active archery-v114-qcluster)"
[ "$(systemctl is-active archery-v114-gunicorn)" = "active" ] || { rollback; fail "gunicorn 未起来"; }
[ "$(systemctl is-active archery-v114-qcluster)"  = "active" ] || { rollback; fail "qcluster 未起来"; }

echo ""
echo "########## Phase L: HTTP 层只读验证 ##########"
for u in /login/ /gh_ost/ /__zzz_not_a_real_path_zzz/; do
  code=$(curl -s -o /dev/null -w '%{http_code}' "$BASE$u")
  echo "  $u -> $code"
done
c_login=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/login/")
[ "$c_login" = "200" ] || { rollback; fail "登录页异常 code=$c_login"; }

echo ""
echo "########## Phase M: 日志核查 ##########"
echo "--- gunicorn 异常行 (最近 3 分钟) ---"
journalctl -u archery-v114-gunicorn --since "-3min" --no-pager 2>/dev/null | grep -iE "traceback|error|exception" | tail -15 || echo "  (无)"
echo "--- qcluster 异常行 (最近 3 分钟) ---"
journalctl -u archery-v114-qcluster --since "-3min" --no-pager 2>/dev/null | grep -iE "traceback|error|exception" | tail -15 || echo "  (无)"

echo ""
echo "########## DEPLOY_OK 全部通过 ##########"
echo "  备份: $BAK"
echo "  回滚命令: for f in $CODE_FILES; do cp -p $BAK/\$f $ROOT/\$f; done; \\"
echo "            cd $ROOT && venv/bin/python manage.py migrate ddl_sync 0004; \\"
echo "            rm -f $ROOT/$MIG; systemctl restart archery-v114-gunicorn archery-v114-qcluster"
echo "  本次未做（授权范围外）: 未创建任何 DdlSyncPair, 未接生产流量"
