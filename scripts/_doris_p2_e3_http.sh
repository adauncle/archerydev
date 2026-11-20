#!/bin/bash
# Phase 2-E3 —— 真实 HTTP 打运行中的 gunicorn (证明线上进程加载的是新代码)
# 会话 cookie 从文件读, 用完立刻清掉 (不进对话、不落盘留存)
set -uo pipefail

SESS_FILE=/tmp/_doris_p2_e3_sess.txt
BASE=http://127.0.0.1:9123

if [ ! -f "$SESS_FILE" ]; then
    echo "!! 没有会话 cookie 文件, 跳过 HTTP 验证"
    exit 2
fi

COOKIE=$(cat "$SESS_FILE")
shred -u "$SESS_FILE" 2>/dev/null || rm -f "$SESS_FILE"

echo "=== 运行中的 gunicorn 真实 HTTP 验证 ==="

check_page () {
    local path="$1"
    local needle="$2"
    local label="$3"
    local out
    out=$(curl -s -o /tmp/_e3_body.html -w '%{http_code}' \
          -H "Cookie: $COOKIE" \
          -H 'User-Agent: Mozilla/5.0 (E3-verify)' \
          "$BASE$path")
    local code="$out"
    local body
    body=$(cat /tmp/_e3_body.html 2>/dev/null || echo "")
    local size=${#body}
    local hit="NO"
    if printf '%s' "$body" | grep -qF "$needle"; then hit="YES"; fi
    if [ "$code" = "200" ] && [ "$hit" = "YES" ]; then
        echo "  PASS  $label  (status=$code, ${size}B, 命中 '$needle')"
    else
        echo "  FAIL  $label  (status=$code, ${size}B, 命中 '$needle'=$hit)"
        FAILED=1
    fi
}

FAILED=0

check_page "/ddl_sync/pair/list/" "doris_ods_hly_accesscard" "库对列表页含试点库对"
check_page "/ddl_sync/pair/list/" "hly_accesscard" "库对列表页含现有库对"
check_page "/ddl_sync/pair/22/" "Doris 表名映射" "试点库对详情页显示 Doris 表名映射行"
check_page "/ddl_sync/pair/22/" "accard" "详情页显示库简称 accard"
check_page "/ddl_sync/pair/create/" "同一个业务库可以配多条路线" "新建页含新 help_text (新 forms.py 已生效)"

rm -f /tmp/_e3_body.html

echo ""
if [ "$FAILED" = "0" ]; then
    echo "E3_HTTP_OK —— 运行中的 gunicorn (新代码) 页面全部正常"
    exit 0
fi
echo "E3_HTTP_FAILED"
exit 2
