# -*- coding: utf-8 -*-
"""字节级比对 110 prod 的 settings.py 与仓库某版本 (行级 diff 看不出时用)。

用法: python scripts/_diff_prod_settings_bytes.py <本地拉下来的prod文件> [git版本]
"""
import io
import subprocess
import sys

local = sys.argv[1]
rev = sys.argv[2] if len(sys.argv) > 2 else "HEAD~1"

prod = io.open(local, "rb").read()
blob = subprocess.run(["git", "cat-file", "blob", "%s:archery/settings.py" % rev],
                      capture_output=True, check=True).stdout

print("prod: %d bytes  crlf=%d lf=%d bom=%s" % (
    len(prod), prod.count(b"\r\n"), prod.count(b"\n"), prod[:3] == b"\xef\xbb\xbf"))
print("blob: %d bytes  crlf=%d lf=%d bom=%s" % (
    len(blob), blob.count(b"\r\n"), blob.count(b"\n"), blob[:3] == b"\xef\xbb\xbf"))

if prod == blob:
    print("=> 字节级完全一致")
    raise SystemExit(0)

# 找第一处不同
n = min(len(prod), len(blob))
i = 0
while i < n and prod[i] == blob[i]:
    i += 1
print("=> 第一处不同在第 %d 字节 (共 %d / %d)" % (i, len(prod), len(blob)))
print("prod 上下文: %r" % prod[max(0, i - 60):i + 60])
print("blob 上下文: %r" % blob[max(0, i - 60):i + 60])

# 尾部差异
if prod[-80:] != blob[-80:]:
    print("prod 尾部: %r" % prod[-80:])
    print("blob 尾部: %r" % blob[-80:])
