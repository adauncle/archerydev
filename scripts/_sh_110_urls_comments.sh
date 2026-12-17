#!/bin/bash
# 110 prod: 补齐 archery/urls.py 的 3 行注释漂移 —— 部署前备份 + 部署后自检
# 仅注释变更, 不改任何代码路径。
set -u

APP=/dbdata/archery_v114_c9236a0
BAK=$APP/_bak_urls_comments_20261217
mkdir -p "$BAK"

echo "========== [1] 部署前备份 =========="
if [ ! -f "$BAK/urls.py" ]; then
    cp -a "$APP/archery/urls.py" "$BAK/urls.py"
    echo "备份完成: $BAK/urls.py"
else
    echo "备份已存在, 保持不动: $BAK/urls.py"
fi
ls -l "$BAK"

echo
echo "========== [2] 部署前 md5 =========="
md5sum "$APP/archery/urls.py"
echo "--- 属主/权限 ---"
ls -l "$APP/archery/urls.py"

echo
echo "========== [3] 部署后 md5 (由调用方推完再跑本校验) =========="
md5sum "$APP/archery/urls.py"

echo
echo "========== [4] 关键行是否到位 =========="
grep -n "CUSTOM-MODIFIED: DDL 跨库同步 二次开发" "$APP/archery/urls.py" || echo "[X] 注释缺失!"
grep -n "CUSTOM_DDL_SYNC_ENABLED" "$APP/archery/urls.py" || echo "[X] 代码行缺失!"
echo "--- sql_inspect 残留应为 0 ---"
grep -c "sql_inspect" "$APP/archery/urls.py" || true

echo
echo "========== [5] 语法检查 =========="
"$APP/venv/bin/python" -c "import ast,io; s=io.open('$APP/archery/urls.py',encoding='utf-8').read(); ast.parse(s); print('[OK] archery/urls.py 语法正确, 行数=', len(s.splitlines()))"

echo
echo "========== [6] 文件特征 (应为 LF / 无 BOM) =========="
"$APP/venv/bin/python" -c "
import hashlib
b=open('$APP/archery/urls.py','rb').read()
print('md5 =', hashlib.md5(b).hexdigest())
print('bytes =', len(b), ' crlf =', b.count(b'\r\n'), ' bom =', b[:3]==b'\xef\xbb\xbf')
"
