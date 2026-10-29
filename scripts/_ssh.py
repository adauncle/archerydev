"""在远程机器上执行任意 shell 命令 (ssh only, 不 scp)。

用法:
    python scripts/_ssh.py 134 "systemctl is-active archery"
    python scripts/_ssh.py 110 "ls -la /dbdata" 300

约定:
- 只读/排障类命令用这个; 写操作走 scp + 远端脚本 (项目既有纪律: scp 与 ssh 分开执行)
- 输出 UTF-8 直出, 不做编码转换
- 退出码透传
"""
import subprocess
import sys

HOSTS = {
    "134": "172.20.2.134",
    "110": "172.20.2.110",
}


def main():
    if len(sys.argv) < 3:
        print(__doc__)
        sys.exit(2)
    host_key = sys.argv[1]
    cmd = sys.argv[2]
    timeout = int(sys.argv[3]) if len(sys.argv) > 3 else 120
    if host_key not in HOSTS:
        print("未知主机: %s (可选 134 / 110)" % host_key)
        sys.exit(2)
    host = HOSTS[host_key]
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
