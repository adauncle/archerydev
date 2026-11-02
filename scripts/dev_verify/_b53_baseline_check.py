# -*- coding: utf-8 -*-
"""核对：110 prod 现状文件 == 仓库 HEAD~1（修复前）版本？
逐字节 md5 对比 + 忽略行尾差异的语义 diff。
"""
import hashlib
import subprocess
import sys
import os

REPO = r"G:\MiniMax工作空间\archery_dev"
FILES = [
    "sql/utils/sql_export.py",
    "sql/views.py",
    "sql/urls.py",
    "sql/templates/sqlexportsubmit_v0.html",
    "sql/templates/sqlexportworkflow_detail.html",
]
# 110 prod 现状 md5（刚才只读核对拿到的）
PROD_MD5 = {
    "sql/utils/sql_export.py": "9590cb5dea99fd66417a8af3072b7f3d",
    "sql/views.py": "dc7299ec1aace83b334c6c913db11097",
    "sql/urls.py": "ea3b89e9558bbc756503868d2fc6d362",
    "sql/templates/sqlexportsubmit_v0.html": "067531cafaaf0e7bcf9bf6bf63e30c34",
    "sql/templates/sqlexportworkflow_detail.html": "38bbbd98c9590d7b910f7c71878f4679",
}


def git_show(rev, path):
    out = subprocess.check_output(
        ["git", "-C", REPO, "show", "%s:%s" % (rev, path)]
    )
    return out


def md5(b):
    return hashlib.md5(b).hexdigest()


print("git config core.autocrlf =", subprocess.check_output(
    ["git", "-C", REPO, "config", "--get", "core.autocrlf"]).decode().strip() or "(unset)")
print()

ok = True
for f in FILES:
    head = git_show("HEAD", f)
    prev = git_show("HEAD~1", f)
    wt = open(os.path.join(REPO, f.replace("/", os.sep)), "rb").read()

    prod = PROD_MD5[f]
    head_m = md5(head)
    prev_m = md5(prev)
    wt_m = md5(wt)

    # 行尾归一后的 md5（消除 CRLF/LF 差异）
    def norm(b):
        return b.replace(b"\r\n", b"\n")
    prev_n = md5(norm(prev))
    head_n = md5(norm(head))
    wt_n = md5(norm(wt))

    tag = None
    if prod == prev_m:
        tag = "OK 逐字节 == HEAD~1"
    elif prod == prev_n:
        tag = "OK 仅行尾差异 == HEAD~1"
    elif prod == head_m or prod == head_n:
        tag = "!! 110 prod 已是修复版，无需发布"
        ok = False
    else:
        tag = "!! 不匹配 HEAD~1 —— 可能被别人改过，必须人工看差异"
        ok = False

    print("%-52s prod=%s" % (f, prod))
    print("    HEAD~1 raw=%s  norm=%s" % (prev_m, prev_n))
    print("    HEAD   raw=%s  norm=%s" % (head_m, head_n))
    print("    工作树  raw=%s  norm=%s" % (wt_m, wt_n))
    print("    => %s" % tag)
    print()

print("BASELINE_OK" if ok else "BASELINE_FAIL")
sys.exit(0 if ok else 2)
