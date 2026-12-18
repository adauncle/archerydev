# -*- coding: utf-8 -*-
"""比对 110 prod 的 settings.py 与仓库某版本, 找差异 (发布前必做)。

用法: python scripts/_diff_prod_settings.py <本地拉下来的prod文件> [git版本]
"""
import difflib
import io
import os
import subprocess
import sys

local = sys.argv[1]
rev = sys.argv[2] if len(sys.argv) > 2 else "HEAD~1"

a = io.open(local, encoding="utf-8").read().splitlines()
b = subprocess.run(["git", "show", "%s:archery/settings.py" % rev],
                   capture_output=True, check=True).stdout.decode("utf-8").splitlines()

d = list(difflib.unified_diff(a, b, "prod_before", "repo_%s" % rev, lineterm="", n=2))
print("\n".join(d) if d else "(完全一致)")
print("--- diff 行数: %d" % len(d))
print("prod 行数=%d  repo 行数=%d" % (len(a), len(b)))
