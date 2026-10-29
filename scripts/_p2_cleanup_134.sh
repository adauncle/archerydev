#!/bin/bash
# 清理 Phase 2 验收用的一次性 Cookie 桥 + 临时脚本
set -u

echo "=== 清理前 ==="
ps -ef | grep -E '_session_bridge_134' | grep -v grep || echo "  (无 bridge 进程)"

# 1) 杀 bridge 进程
pkill -f '_session_bridge_134.py' 2>/dev/null && echo "  bridge 进程已终止" || echo "  bridge 进程未在运行"

sleep 1

# 2) 删脚本与日志
rm -f /root/_session_bridge_134.py
rm -f /root/_session_bridge_134.log /tmp/_session_bridge_134.log
echo "  bridge 脚本/日志已删除"

# 3) 确认端口已释放
if ss -ltnp 2>/dev/null | grep -q ':9099'; then
  echo "  !! 9099 端口仍被占用:"
  ss -ltnp | grep ':9099'
else
  echo "  9099 端口已释放"
fi

# 4) 删临时探查脚本
rm -f /tmp/_probe_chart.py /tmp/_probe_status_case.py /tmp/_p2_check_query_state.sh
rm -f /tmp/_session_bridge_134.py
echo "  临时探查脚本已删除"

echo
echo "=== 清理后核对 ==="
ls -la /root/_session_bridge_134.py 2>/dev/null || echo "  /root/_session_bridge_134.py 不存在 ✅"
ps -ef | grep -E '_session_bridge_134' | grep -v grep || echo "  无 bridge 进程 ✅"
ss -ltnp 2>/dev/null | grep ':9099' || echo "  9099 未监听 ✅"

echo
echo "=== 三个业务服务仍在跑 ==="
systemctl is-active archery-prod-gunicorn archery-prod-qcluster raccoonx
