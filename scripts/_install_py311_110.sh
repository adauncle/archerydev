#!/bin/bash
# 110 prod: 装便携版 Python 3.11 (python-build-standalone, manylinux2014 + 自带 OpenSSL)
# ⚠️ 红线: 不碰系统 python3 / python3.9, 绝不替换任何软链, 只往 /dbdata/raccoonx 里放
set -e
BASE=/dbdata/raccoonx
URL='https://github.com/astral-sh/python-build-standalone/releases/download/20261026/cpython-3.11.18%2B20261026-x86_64-unknown-linux-gnu-install_only.tar.gz'
TAR=/root/py311.tar.gz

mkdir -p "$BASE"

echo "===== 1. 下载 (带重试 + 断点续传) ====="
if [ ! -s "$TAR" ]; then
  for i in 1 2 3 4 5; do
    echo "--- 第 $i 次尝试 ---"
    timeout 600 curl -L --retry 2 --retry-delay 5 -C - -m 580 \
      -o "$TAR" -w 'code=%{http_code} got=%{size_download} speed=%{speed_download}\n' "$URL" || true
    # 完整性校验: 期望 49036443 字节
    SZ=$(stat -c %s "$TAR" 2>/dev/null || echo 0)
    echo "当前大小: $SZ / 期望 49036443"
    if [ "$SZ" -eq 49036443 ]; then echo "下载完整"; break; fi
    sleep 5
  done
fi
SZ=$(stat -c %s "$TAR")
if [ "$SZ" -ne 49036443 ]; then echo "!! 下载不完整: $SZ"; exit 1; fi
md5sum "$TAR"

echo
echo "===== 2. 解压到 $BASE/python3.11 ====="
rm -rf /root/_py311_x
mkdir -p /root/_py311_x
tar xzf "$TAR" -C /root/_py311_x
ls /root/_py311_x
rm -rf "$BASE/python3.11"
mv /root/_py311_x/python "$BASE/python3.11"
rm -rf /root/_py311_x
ls -la "$BASE/python3.11/bin" | head -12

echo
echo "===== 3. 验证: 版本 / glibc 需求 / ssl / sqlite3 ====="
PY="$BASE/python3.11/bin/python3.11"
"$PY" -V
echo "--- 最高 glibc 需求 (必须 <= 2.17 = CentOS 7) ---"
objdump -T "$PY" 2>/dev/null | grep -o 'GLIBC_[0-9.]*' | sort -V -u | tail -5
echo "--- 模块自检 ---"
cat > /root/_mt.py <<'PYEOF'
import importlib
for m in ["ssl", "sqlite3", "hashlib", "zlib", "lzma", "bz2", "ctypes", "curses",
          "decimal", "uuid", "socket", "select", "multiprocessing", "readline"]:
    try:
        importlib.import_module(m)
        print("  OK    %s" % m)
    except Exception as e:
        print("  FAIL  %-14s -> %s" % (m, e))
import ssl, sqlite3
print("ssl:", ssl.OPENSSL_VERSION)
print("sqlite3:", sqlite3.sqlite_version)
PYEOF
"$PY" /root/_mt.py

echo
echo "===== 4. pip 自检 ====="
"$PY" -m pip -V 2>&1 | tail -2
echo "--- ensurepip ---"
"$PY" -m ensurepip --version 2>&1 | tail -2
