#!/bin/bash
# Phase 0 · 步骤 0.5 —— RaccoonX 4 个 API 端点契约实测
#
# 用法: bash raccoonx_api_probe.sh <api_key> [host:port] [outdir]
#   api_key    RaccoonX 的 API Key (X-API-Key)
#   host:port  RaccoonX 地址, 默认 127.0.0.1:5003
#   outdir     输出目录, 默认 /tmp/raccoonx_api_probe
#
# 产出: 每个端点一个 .json (原始响应) + 一个 _summary.txt
# 只读: 不触发任何写操作, POST /inspect 也只用于探 payload 结构(缺凭据会被 400 挡掉)
set -u

API_KEY="${1:-}"
HOSTPORT="${2:-127.0.0.1:5003}"
OUTDIR="${3:-/tmp/raccoonx_api_probe}"
BASE="http://${HOSTPORT}"

if [ -z "$API_KEY" ]; then
  echo "用法: bash $0 <api_key> [host:port] [outdir]" >&2
  exit 2
fi

mkdir -p "$OUTDIR"
export OUTDIR
H=(-H "X-API-Key: ${API_KEY}" -H "Content-Type: application/json")

echo "=== RaccoonX API 契约实测 ==="
echo "target: ${BASE}"
echo "outdir: ${OUTDIR}"
echo

# ---------- 1. health ----------
echo "[1/4] GET /api/v1/health"
curl -sS -m 30 "${H[@]}" "${BASE}/api/v1/health" \
  -o "${OUTDIR}/1_health.json" -w "  http=%{http_code} bytes=%{size_download}\n"

# ---------- 2. inspect 触发 (故意不带凭据, 看它要什么字段) ----------
echo "[2/4] POST /api/v1/inspect  (故意不带凭据, 看返回要求哪些字段)"
curl -sS -m 30 "${H[@]}" -X POST "${BASE}/api/v1/inspect" \
  -d '{}' \
  -o "${OUTDIR}/2_inspect_empty.json" -w "  http=%{http_code} bytes=%{size_download}\n"

# ---------- 3. inspect 结果 (拿一个 task_id) ----------
TASK_ID="$(python3 - <<'PY' 2>/dev/null || true
import json, os, re
d = os.environ.get("OUTDIR", "/tmp/raccoonx_api_probe")
for f in ("2_inspect_empty.json",):
    p = os.path.join(d, f)
    if not os.path.exists(p):
        continue
    try:
        j = json.load(open(p, encoding="utf-8"))
    except Exception:
        continue
    if isinstance(j, dict):
        for k in ("task_id", "id", "data"):
            if k in j and isinstance(j[k], (str, int)):
                print(j[k]); raise SystemExit
print("")
PY
)"
if [ -n "$TASK_ID" ]; then
  echo "[3/4] GET /api/v1/inspect/${TASK_ID}  (task_id 从上一步响应里取的)"
  curl -sS -m 30 "${H[@]}" "${BASE}/api/v1/inspect/${TASK_ID}" \
    -o "${OUTDIR}/3_inspect_result.json" -w "  http=%{http_code} bytes=%{size_download}\n"
else
  echo "[3/4] GET /api/v1/inspect/{task_id}  跳过 (上一步没返回 task_id)"
  echo '{"_note":"no task_id available; fill this after a real inspect run"}' \
    > "${OUTDIR}/3_inspect_result.json"
fi

# ---------- 4. inspects 列表 ----------
echo "[4/4] GET /api/v1/inspects"
curl -sS -m 30 "${H[@]}" "${BASE}/api/v1/inspects" \
  -o "${OUTDIR}/4_inspects_list.json" -w "  http=%{http_code} bytes=%{size_download}\n"

# ---------- 摘要 ----------
{
  echo "# RaccoonX API 实测摘要"
  echo "date: $(date '+%Y-%m-%d %H:%M:%S %Z')"
  echo "target: ${BASE}"
  echo
  for f in 1_health 2_inspect_empty 3_inspect_result 4_inspects_list; do
    p="${OUTDIR}/${f}.json"
    echo "--- ${f}.json ($(wc -c < "$p" 2>/dev/null || echo 0) bytes) ---"
    head -c 3000 "$p" 2>/dev/null
    echo; echo
  done
  echo "--- 需要人工确认的点 ---"
  echo "1. inspect 的 payload 到底要哪些字段? (看 2_inspect_empty.json 的报错)"
  echo "2. db_name / database / schema 字段到底叫什么?"
  echo "3. finding 的 severity / 修复SQL 字段真实名字? (看 3_inspect_result.json)"
  echo "4. health_score 到底存不存在?"
  echo "5. 一次 inspect 能不能覆盖多个库?"
} > "${OUTDIR}/_summary.txt"

echo
echo "=== 完成 ==="
echo "原始响应: ${OUTDIR}/"
ls -l "${OUTDIR}" | awk '{print "  " $5 "  " $9}'
echo
echo "摘要: ${OUTDIR}/_summary.txt"
echo "下一步: 人工读 _summary.txt, 抄进 docs/designs/2026-10-28_raccoonx-api-probe.md"
