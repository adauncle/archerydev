# -*- coding: utf-8 -*-
"""110 prod 发布前体检: 算清三个 md5 (本地 HEAD / 改动前基线 / 线上现状)。

用法:
    python scripts/_prep_110_publish.py local
    python scripts/_prep_110_publish.py remote
"""
import hashlib
import subprocess
import sys

BASE_REV = "3d2956b"   # 本次改动 (f9249d9) 的父提交
HEAD_REV = "HEAD"

FILES = [
    "sql/extensions/ddl_gh_ost/views.py",
    "sql/extensions/ddl_gh_ost/urls.py",
    "sql/extensions/ddl_gh_ost/templates/ddl_gh_ost/rebuild_select.html",
    "sql/extensions/ddl_gh_ost/templates/ddl_gh_ost/progress_rebuild.html",
    "sql/extensions/ddl_gh_ost/templates/ddl_gh_ost/task_list.html",
    "sql/extensions/ddl_gh_ost/templates/ddl_gh_ost/progress_rebuild_pending.html",
]

REMOTE_ROOT = "/dbdata/archery_v114_c9236a0"


def md5_bytes(b):
    return hashlib.md5(b).hexdigest()


def git_blob(rev, path):
    """取 git 对象原始字节 (不经管道, 不改行尾)。"""
    p = subprocess.run(
        ["git", "cat-file", "blob", "%s:%s" % (rev, path)],
        capture_output=True,
    )
    if p.returncode != 0:
        return None
    return p.stdout


def local():
    for f in FILES:
        head = git_blob(HEAD_REV, f)
        base = git_blob(BASE_REV, f)
        head_md5 = md5_bytes(head) if head else "(新文件)"
        base_md5 = md5_bytes(base) if base else "(新文件)"
        print("%s\n   HEAD(%s) = %s\n   BASE(%s) = %s"
              % (f, HEAD_REV[:7], head_md5, BASE_REV, base_md5))


def remote():
    for f in FILES:
        cmd = "md5sum %s/%s 2>/dev/null || echo '(不存在)'" % (REMOTE_ROOT, f)
        r = subprocess.run(
            ["ssh", "-o", "StrictHostKeyChecking=no", "root@172.20.2.110", cmd],
            capture_output=True, timeout=60,
        )
        out = r.stdout.decode("utf-8", errors="replace").strip()
        if out.startswith("(不存在)") or not out:
            print("%s\n   REMOTE = (线上无此文件)" % f)
        else:
            print("%s\n   REMOTE = %s" % (f, out.split()[0]))


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "local"
    if mode == "local":
        local()
    else:
        remote()
