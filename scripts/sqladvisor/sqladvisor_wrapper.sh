#!/bin/bash
# SQLAdvisor wrapper —— 为 sqladvisor 进程注入 connect-attribute 缺陷补丁
#
# 由 install_sqladvisor_fix.sh 安装到 <bindir>/sqladvisor，真二进制保留为
# <bindir>/sqladvisor.real。补丁缺失时静默跳过（退化为原始行为，不刷错误日志）。
set -u

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
FIX_LIB="${DIR}/../lib/libsqladvisor_connect_attrs_fix.so"
REAL_BIN="${DIR}/sqladvisor.real"

if [ -f "${FIX_LIB}" ]; then
    if [ -n "${LD_PRELOAD:-}" ]; then
        export LD_PRELOAD="${FIX_LIB}:${LD_PRELOAD}"
    else
        export LD_PRELOAD="${FIX_LIB}"
    fi
fi

exec "${REAL_BIN}" "$@"
