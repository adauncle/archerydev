#!/bin/bash
# 把 RaccoonX 的 5003 端口限制为**只监听回环** (RaccoonX 硬编码 host='0.0.0.0',
# 且项目约束"不改 RaccoonX 上游任何文件" → 只能从网络层兜)
#
# 用法: bash _loopback_only.sh [host]      host: 134 (默认) / 110
#
# 原理: iptables INPUT 链 —— 到 5003 的包若不是从 lo 进来 (即来自网卡) 一律 DROP。
#   · Archery 在本机走 127.0.0.1 → 走 lo → 放行 ✓
#   · 外部主机连本机 IP:5003 → 从 eth0 进来 → DROP ✓
#
# ⚠️ 验证要点: **必须从另一台主机验证**!
#    本机连自己的非回环 IP 走 OUTPUT 链, 不经过 INPUT → 测不出效果, 会误判"规则没生效"。
set +e
HOST_KEY="${1:-134}"
case "$HOST_KEY" in
  134) HOST=172.20.2.134 ;;
  110) HOST=172.20.2.110 ;;
  *)   echo "用法: bash _loopback_only.sh [134|110]"; exit 2 ;;
esac

echo "===== 目标主机: $HOST ($HOST_KEY) ====="
echo "===== 1. 改之前 ====="
ss -lntp 2>/dev/null | grep 5003 || echo "  (5003 未监听)"

echo
echo "===== 2. 插入 iptables 规则 ====="
if iptables -C INPUT -p tcp --dport 5003 ! -i lo -j DROP 2>/dev/null; then
  echo "  规则已存在, 不重复添加"
else
  iptables -I INPUT 1 -p tcp --dport 5003 ! -i lo -j DROP && echo "  已插入"
fi
iptables -S INPUT | head -5
echo "  INPUT 规则总数: $(iptables -S INPUT | grep -c '^-A')"

echo
echo "===== 3. 持久化 (firewalld 必须 disabled, 否则它启动会清空规则) ====="
echo "  firewalld 状态: $(systemctl is-active firewalld 2>/dev/null) / $(systemctl is-enabled firewalld 2>/dev/null)"
if [ -x /usr/sbin/iptables-save ]; then
  mkdir -p /etc/sysconfig
  /usr/sbin/iptables-save > /etc/sysconfig/iptables && echo "  已写 /etc/sysconfig/iptables"
fi
if systemctl list-unit-files 2>/dev/null | grep -q "^iptables.service"; then
  systemctl enable iptables >/dev/null 2>&1 && echo "  iptables 服务已 enable (重启后自动恢复)"
else
  echo "  ⚠️ 本机没有 iptables.service → 重启后规则会丢!"
  echo "     CentOS 7 上安装: yum install -y iptables-services && systemctl enable iptables"
fi

echo
echo "===== 4. 回环必须仍然可用 ====="
curl -s -m 10 -o /dev/null -w "  127.0.0.1:5003 -> code=%{http_code} (必须是 200)\n" http://127.0.0.1:5003/api/reports

echo
echo "===== 5. 从外部主机验证 (在另一台机器上执行) ====="
echo "  curl -s -m 5 -o /dev/null -w '%{http_code}' http://$HOST:5003/api/reports"
echo "  → 期望: 连接超时/失败 (不是 200)"
