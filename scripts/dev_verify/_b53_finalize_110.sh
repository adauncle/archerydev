#!/bin/bash
# 110 prod 发布后收尾：清理暂存 + 最终核对 + 打印回滚命令
set -u
ROOT=/dbdata/archery_v114_c9236a0
BAK=$ROOT/_bak_bug53_pre_push_20261102

echo "########## 清理暂存区 ##########"
rm -rf /tmp/_b53_push_20261102
rm -f /tmp/_b53_push_110.sh /tmp/_b53_verify_110.py
ls -d /tmp/_b53* 2>/dev/null && echo "!! /tmp 仍有残留" || echo "  /tmp 暂存已清空"

echo ""
echo "########## 最终核对: 现网文件 md5 (应为修复版) ##########"
cd "$ROOT" || exit 1
md5sum sql/utils/sql_export.py sql/views.py sql/urls.py \
       sql/templates/sqlexportsubmit_v0.html sql/templates/sqlexportworkflow_detail.html
echo "--- 备份目录 (回滚源) ---"
ls -la "$BAK/sql" "$BAK/sql/utils" "$BAK/sql/templates" 2>/dev/null | grep -E "sql_export|views.py|urls.py|sqlexport" || true

echo ""
echo "########## 服务状态 ##########"
systemctl is-active archery-v114-gunicorn archery-v114-qcluster
echo "--- 监听 ---"
(ss -lntp 2>/dev/null || netstat -lntp 2>/dev/null) | grep 9123 | head -3

echo ""
echo "########## 只读 HTTP 复查 ##########"
for u in /login/ /sqlexportsubmit_v0/ /sqlexportsubmit_groups/; do
  echo "  $u -> $(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:9123$u)"
done

echo ""
echo "########## 发布后异常日志复查 (最近 2 分钟) ##########"
journalctl -u archery-v114-gunicorn --since "-2min" --no-pager 2>/dev/null | grep -iE "traceback|Internal Server Error|Exception" | tail -10
echo "  (以上为空 = 无 500/Traceback)"

echo ""
echo "########## 回滚命令 (备用, 仅在需要时人工执行) ##########"
cat <<'EOF'
cd /dbdata/archery_v114_c9236a0
cp -p _bak_bug53_pre_push_20261102/sql/utils/sql_export.py        sql/utils/sql_export.py
cp -p _bak_bug53_pre_push_20261102/sql/views.py                    sql/views.py
cp -p _bak_bug53_pre_push_20261102/sql/urls.py                     sql/urls.py
cp -p _bak_bug53_pre_push_20261102/sql/templates/sqlexportsubmit_v0.html        sql/templates/sqlexportsubmit_v0.html
cp -p _bak_bug53_pre_push_20261102/sql/templates/sqlexportworkflow_detail.html sql/templates/sqlexportworkflow_detail.html
chown archery:archery sql/utils/sql_export.py sql/views.py sql/urls.py sql/templates/sqlexportsubmit_v0.html sql/templates/sqlexportworkflow_detail.html
chmod 664 sql/utils/sql_export.py sql/views.py sql/urls.py sql/templates/sqlexportsubmit_v0.html sql/templates/sqlexportworkflow_detail.html
systemctl restart archery-v114-gunicorn archery-v114-qcluster
EOF
echo ""
echo "########## FINALIZE_OK ##########"
