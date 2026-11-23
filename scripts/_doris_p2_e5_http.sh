#!/bin/bash
# 110 prod —— 真实 HTTP 打运行中的 gunicorn, 验新 UI (Doris 文案 + 二次确认 + 真实张数)
set -uo pipefail

SESS_FILE=/tmp/_doris_p2_e5_sess.txt
BASE=http://127.0.0.1:9123
FAILED=0

if [ ! -f "$SESS_FILE" ]; then
    echo "!! 没有会话 cookie 文件, 跳过 HTTP 验证"
    exit 2
fi
COOKIE=$(cat "$SESS_FILE")
shred -u "$SESS_FILE" 2>/dev/null || rm -f "$SESS_FILE"

echo "=== 运行中的 gunicorn 真实 HTTP 验证 (一键配新 UI) ==="

check_page () {
    local path="$1"; local needle="$2"; local label="$3"
    local out
    out=$(curl -s -o /tmp/_e5_body.html -w '%{http_code}' \
          -H "Cookie: $COOKIE" -H 'User-Agent: Mozilla/5.0 (E5-verify)' \
          "$BASE$path")
    local code="$out"
    local body; body=$(cat /tmp/_e5_body.html 2>/dev/null || echo "")
    local size=${#body}
    local hit="NO"
    if printf '%s' "$body" | grep -qF "$needle"; then hit="YES"; fi
    if [ "$code" = "200" ] && [ "$hit" = "YES" ]; then
        echo "  PASS  $label  (status=$code, ${size}B)"
    else
        echo "  FAIL  $label  (status=$code, ${size}B, 命中 '$needle'=$hit)"
        FAILED=1
    fi
}

# Doris 库对详情页: 新文案 + data-existing-count + 一键配按钮
check_page "/ddl_sync/pair/22/" "按 Doris 目标表"        "Doris 库对详情页含新 modal 标题"
check_page "/ddl_sync/pair/22/" "Doris 有对应表"        "白名单标签改成「Doris 有对应表」"
check_page "/ddl_sync/pair/22/" "Doris 无对应表"        "黑名单标签改成「Doris 无对应表」"
check_page "/ddl_sync/pair/22/" "one-click-hint"        "新增 hint 提示位"
check_page "/ddl_sync/pair/22/" 'data-existing-count="144"' "一键配按钮带上现有配置条数 144"
check_page "/ddl_sync/pair/23/" 'data-existing-count="106"' "id=23 一键配按钮带上现有配置条数 106"

# MySQL 库对详情页: 文案必须还是老的 (不能被 Doris 条件串改)
check_page "/ddl_sync/pair/1/"  "按历史库"              "MySQL 库对详情页标题仍是「按历史库」"
check_page "/ddl_sync/pair/1/"  "白名单 (业务库 ∩ 历史库)" "MySQL 库对白名单标签没被改"

# 静态 JS 是新版本 (含 mode + 二次确认)
out=$(curl -s -o /tmp/_e5_js.js -w '%{http_code}' \
      -H 'User-Agent: Mozilla/5.0 (E5-verify)' \
      "$BASE/static/ddl_sync/pair_detail.js")
if [ "$out" = "200" ] && grep -q "confirm_overwrite" /tmp/_e5_js.js \
   && grep -q "mode: mode" /tmp/_e5_js.js; then
    echo "  PASS  静态 JS 是新版本 (含 mode + confirm_overwrite + 二次确认弹框) (status=200)"
else
    echo "  FAIL  静态 JS 不是新版本 (status=$out)"
    FAILED=1
fi

rm -f /tmp/_e5_body.html /tmp/_e5_js.js
echo ""
if [ "$FAILED" = "0" ]; then
    echo "E5_HTTP_OK —— 运行中的 gunicorn 新 UI 全部正常"
    exit 0
fi
echo "E5_HTTP_FAILED"
exit 2
