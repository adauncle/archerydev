"""134 dev 上跑 pytest (带 --no-migrations), 输出完整日志

用法: python _pytest134.py <test_path_rel> [extra pytest args...]
"""
import subprocess
import sys

HOST = "172.20.2.134"
APP = "/opt/archery/prod"
PY = APP + "/venv/bin/python"

target = sys.argv[1]
extra = sys.argv[2:]


def ssh(cmd, t=900):
    return subprocess.run(
        ["ssh", "-o", "StrictHostKeyChecking=no", "root@%s" % HOST, cmd],
        capture_output=True, timeout=t,
    )


cmd = (
    "cd {app} && PYTHONIOENCODING=utf-8 {py} -m pytest {t} {extra} --no-migrations -v "
    "2>&1; echo __RC__=$?"
).format(app=APP, py=PY, t=target, extra=" ".join(extra))

r = ssh(cmd, t=1800)
sys.stdout.buffer.write(r.stdout)
sys.stdout.flush()
sys.stderr.buffer.write(r.stderr[:2000])
