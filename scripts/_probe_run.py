"""把本地 python 脚本 base64 后, 通过 ssh 管道喂给远端 manage.py shell 执行 (只读探查用)。

用法:
    python scripts/_probe_run.py 110 scripts/_probe_wf5156.py 300

约定:
- base64 编码后不含单引号, 远端 echo '...' 不会被截断
- 远端工作目录固定 /dbdata/archery_v114_c9236a0 (110 prod) 与 /opt/archery/prod (134 dev)
- 只跑读代码, 不写文件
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
    host_key = sys.argv[1]
    local_py = sys.argv[2]
    timeout = int(sys.argv[3]) if len(sys.argv) > 3 else 300
    if host_key not in HOSTS:
        print("未知主机: %s" % host_key)
        sys.exit(2)
    host, workdir = HOSTS[host_key]
    with open(local_py, "rb") as f:
        b64 = base64.b64encode(f.read()).decode()
    cmd = (
        "cd %s && echo '%s' | base64 -d | PYTHONIOENCODING=utf-8 "
        "venv/bin/python manage.py shell" % (workdir, b64)
    )
    r = subprocess.run(
        ["ssh", "-o", "StrictHostKeyChecking=no", "root@%s" % host, cmd],
        capture_output=True, timeout=timeout,
    )
    sys.stdout.buffer.write(r.stdout)
    sys.stdout.flush()
    sys.stderr.buffer.write(r.stderr[:4000])
    sys.exit(r.returncode)


if __name__ == "__main__":
    main()
