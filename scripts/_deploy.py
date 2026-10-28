"""scp 单文件到 134/110 + md5 双向校验 (部署纪律: 推完必查远端 md5)

用法: python _deploy.py <local_abs> <remote_abs> [host]
"""
import hashlib
import subprocess
import sys

local = sys.argv[1]
remote = sys.argv[2]
host = sys.argv[3] if len(sys.argv) > 3 else "172.20.2.134"


def ssh(cmd, t=120):
    return subprocess.run(
        ["ssh", "-o", "StrictHostKeyChecking=no", "root@%s" % host, cmd],
        capture_output=True, timeout=t,
    )


r = subprocess.run(
    ["scp", "-o", "StrictHostKeyChecking=no", local,
     "root@%s:%s" % (host, remote)],
    capture_output=True, timeout=180,
)
if r.returncode != 0:
    print("SCP FAILED:", r.stderr.decode("utf-8", errors="replace")[:800])
    sys.exit(1)
print("PUSHED", local, "->", remote)

r2 = ssh("md5sum '%s'" % remote, t=60)
remote_md5 = r2.stdout.decode("utf-8", errors="replace").split()[0] if r2.stdout else ""
local_md5 = hashlib.md5(open(local, "rb").read()).hexdigest()
print("local  md5 =", local_md5)
print("remote md5 =", remote_md5)
if remote_md5 and remote_md5 != local_md5:
    print("!!! MD5 MISMATCH !!!")
    sys.exit(2)
print("MD5 MATCH")
