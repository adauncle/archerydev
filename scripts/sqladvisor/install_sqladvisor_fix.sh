#!/bin/bash
# SQLAdvisor connect-attribute 缺陷补丁：安装 / 校验 / 回滚
#
# 用法:
#   install_sqladvisor_fix.sh install  [工具路径]
#   install_sqladvisor_fix.sh verify   [工具路径]
#   install_sqladvisor_fix.sh rollback [工具路径]
#
# 默认工具路径 /opt/archery/bin/sqladvisor（平台 sql_config 里配置的就是这个路径）
#
# install 做了什么:
#   1. 编译补丁库到 <工具目录>/../lib/libsqladvisor_connect_attrs_fix.so
#   2. 备份原二进制到 <工具目录>/_bak_sqladvisor_fix_<时间戳>/sqladvisor.orig
#   3. 原二进制改名为 sqladvisor.real，同位置放 wrapper（wrapper 负责注入 LD_PRELOAD）
#   4. smoke 自检：故意连一个不通的端口，期望报「连不上」而不是 Invalid parameter number
#
# rollback: 还原原二进制、删除 wrapper 与补丁库（不动备份目录，便于回溯）
#
# 幂等：重复执行 install 不会重复备份 / 不会二次改名。
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ACTION="${1:-}"
TOOL="${2:-/opt/archery/bin/sqladvisor}"

BINDIR="$(dirname "${TOOL}")"
REAL_BIN="${BINDIR}/sqladvisor.real"
FIX_LIB="${BINDIR}/../lib/libsqladvisor_connect_attrs_fix.so"
FIX_SRC="${HERE}/libsqladvisor_connect_attrs_fix.c"
WRAPPER_SRC="${HERE}/sqladvisor_wrapper.sh"

TS="$(date +%Y%m%d_%H%M%S)"
BAK_DIR="${BINDIR}/_bak_sqladvisor_fix_${TS}"

log() { echo "[$(date '+%F %T')] $*"; }
die() { echo "[$(date '+%F %T')] ERROR: $*" >&2; exit 1; }

# smoke：连一个不通的端口 + 带 FROM 的 SQL（强制走取索引元数据那条路）
smoke() {
    local bin="$1" out
    out="$("${bin}" -h 127.0.0.1 -P 1 -u smoke -p smoke -d smoke -v 1 \
              -q "SELECT id FROM smoke_table WHERE id = 1" 2>&1)"
    if echo "${out}" | grep -q "Invalid parameter number"; then
        echo "${out}" | tail -3
        return 1
    fi
    echo "${out}" | tail -3
    return 0
}

case "${ACTION}" in
install)
    [ -x "${TOOL}" ] || die "工具不存在或不可执行: ${TOOL}"
    [ -f "${FIX_SRC}" ] || die "补丁源码缺失: ${FIX_SRC}"
    command -v gcc >/dev/null 2>&1 || die "缺少 gcc，无法现场编译补丁库"

    mkdir -p "$(dirname "${FIX_LIB}")"
    gcc -shared -fPIC -O2 -o "${FIX_LIB}.tmp" "${FIX_SRC}" -ldl || die "补丁库编译失败"
    mv -f "${FIX_LIB}.tmp" "${FIX_LIB}"
    log "补丁库已生成: ${FIX_LIB}"

    if [ -e "${REAL_BIN}" ]; then
        log "已是 wrapper 形态（存在 ${REAL_BIN}），跳过二进制替换"
    else
        mkdir -p "${BAK_DIR}"
        cp -p "${TOOL}" "${BAK_DIR}/sqladvisor.orig"
        log "原二进制已备份: ${BAK_DIR}/sqladvisor.orig"
        mv "${TOOL}" "${REAL_BIN}"
        cp "${WRAPPER_SRC}" "${TOOL}"
        chmod 755 "${TOOL}" "${REAL_BIN}"
        # 属主/属组与原二进制保持一致
        OWNER="$(stat -c '%U:%G' "${REAL_BIN}")"
        chown "${OWNER}" "${TOOL}" "${REAL_BIN}" 2>/dev/null || true
        chown "${OWNER}" "${FIX_LIB}" 2>/dev/null || true
        chmod 644 "${FIX_LIB}"
        log "wrapper 已就位: ${TOOL}（真二进制 ${REAL_BIN}）"
    fi

    log "=== smoke 自检（期望：报连不上，而不是 Invalid parameter number） ==="
    if smoke "${TOOL}"; then
        log "smoke 通过：补丁生效"
    else
        die "smoke 失败：补丁未生效"
    fi
    ;;

verify)
    [ -e "${TOOL}" ] || die "工具不存在: ${TOOL}"
    echo "=== 当前状态 ==="
    if [ -e "${REAL_BIN}" ]; then
        echo "形态          : wrapper（真二进制 ${REAL_BIN}）"
    else
        echo "形态          : 原始二进制（未打补丁）"
    fi
    if [ -f "${FIX_LIB}" ]; then
        echo "补丁库        : ${FIX_LIB} ($(stat -c '%s' "${FIX_LIB}") 字节)"
    else
        echo "补丁库        : 缺失"
    fi
    echo "=== smoke 自检 ==="
    if smoke "${TOOL}"; then
        echo "结论          : 补丁生效"
    else
        echo "结论          : 补丁未生效（仍会报 Invalid parameter number）"
    fi
    ;;

rollback)
    if [ -e "${REAL_BIN}" ]; then
        mv -f "${REAL_BIN}" "${TOOL}"
        log "已还原原始二进制: ${TOOL}"
    else
        log "未处于 wrapper 形态，无需还原"
    fi
    rm -f "${FIX_LIB}"
    log "已删除补丁库: ${FIX_LIB}"
    ;;

*)
    echo "用法: $0 {install|verify|rollback} [工具路径]" >&2
    exit 2
    ;;
esac
