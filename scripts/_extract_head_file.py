# -*- coding: utf-8 -*-
"""从 git HEAD 取一个文件的原始字节 (二进制安全, 不走 PowerShell 重定向)。"""
import subprocess
import sys

rel = sys.argv[1]
out = sys.argv[2]
data = subprocess.run(["git", "show", "HEAD:" + rel], capture_output=True, check=True).stdout
with open(out, "wb") as f:
    f.write(data)
print("wrote %s (%d bytes)" % (out, len(data)))
