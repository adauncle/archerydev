"""把本地 shell 脚本 base64 后通过 ssh 在远端执行（避免 PowerShell 吃引号）。

用法:
    python scripts/_ssh_run.py 110 scripts/_sh_admin_log.sh
"""
import base64
import subprocess
import sys

HOSTS = {
    "134": ("172.20.2.134", "/opt/archery/prod"),
    "110": ("172.20.2.110", "/dbdata/archery_v114_c9236a0"),
}


def main():
    if len(sys.argv) < 3:
        print(__doc__)
        sys.exit(2)
    host_key, local_sh = sys.argv[1], sys.argv[2]
    host, workdir = HOSTS[host_key]
    with open(local_sh, "rb") as f:
        b64 = base64.b64encode(f.read()).decode()
    cmd = "echo '%s' | base64 -d | bash" % b64
    r = subprocess.run(
        ["ssh", "-o", "StrictHostKeyChecking=no", "root@%s" % host, cmd],
        capture_output=True, timeout=600,
    )
    sys.stdout.buffer.write(r.stdout)
    sys.stdout.flush()
    sys.stderr.buffer.write(r.stderr[:4000])
    sys.exit(r.returncode)


if __name__ == "__main__":
    main()
