"""Phase 3 部署核对 —— 本地 vs 134 dev 逐文件 md5 比对

用法: python _p3_md5_check.py [host]
退出码: 0 = 全对; 1 = 有不一致
"""
import hashlib
import subprocess
import sys

HOST = sys.argv[1] if len(sys.argv) > 1 else "172.20.2.134"
ROOT_LOCAL = r"G:\MiniMax工作空间\archery_dev"
ROOT_REMOTE = "/opt/archery/prod"

FILES = [
    "archery/settings.py",
    "sql/extensions/sql_inspect/services/trend.py",
    "sql/extensions/sql_inspect/services/charts.py",
    "sql/extensions/sql_inspect/services/scheduler.py",
    "sql/extensions/sql_inspect/tasks.py",
    "sql/extensions/sql_inspect/views.py",
    "sql/extensions/sql_inspect/templates/sql_inspect/trend.html",
    "tests/test_sql_inspect_phase3.py",
]


def ssh(cmd, t=120):
    return subprocess.run(
        ["ssh", "-o", "StrictHostKeyChecking=no", "root@%s" % HOST, cmd],
        capture_output=True, timeout=t,
    )


remote_cmd = "md5sum " + " ".join("%s/%s" % (ROOT_REMOTE, f) for f in FILES)
r = ssh(remote_cmd, t=120)
if r.returncode != 0:
    print("SSH/MD5SUM FAILED:", r.stderr.decode("utf-8", errors="replace")[:800])
    sys.exit(1)

remote = {}
for line in r.stdout.decode("utf-8", errors="replace").splitlines():
    parts = line.split()
    if len(parts) == 2:
        remote[parts[1]] = parts[0]

bad = 0
for f in FILES:
    local_md5 = hashlib.md5(open("%s\\%s" % (ROOT_LOCAL, f.replace("/", "\\")), "rb").read()).hexdigest()
    remote_md5 = remote.get("%s/%s" % (ROOT_REMOTE, f), "<missing>")
    ok = (local_md5 == remote_md5)
    if not ok:
        bad += 1
    print("%s %-70s local=%s remote=%s" % ("OK " if ok else "!!!", f, local_md5, remote_md5))

print("---")
if bad:
    print("MISMATCH COUNT =", bad)
    sys.exit(1)
print("ALL %d FILES MATCH" % len(FILES))
