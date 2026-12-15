# -*- coding: utf-8 -*-
"""从 git 导出指定 commit 的 sync_trigger.py 原始字节 (不经管道, 不改行尾)。"""
import subprocess
import sys

commit = sys.argv[1]
out = sys.argv[2]
path = "sql/extensions/ddl_sync/services/sync_trigger.py"

r = subprocess.run(["git", "cat-file", "blob", "%s:%s" % (commit, path)],
                   capture_output=True)
if r.returncode != 0:
    print("cat-file 失败:", r.stderr.decode("utf-8", errors="replace")[:400])
    sys.exit(1)

with open(out, "wb") as f:
    f.write(r.stdout)

b = open(out, "rb").read()
print("导出 %s <- %s: bytes=%d CRLF=%d bareLF=%d"
      % (out, commit, len(b), b.count(b"\r\n"), b.count(b"\n") - b.count(b"\r\n")))
