"""目录级部署: 打包 → scp → 远端解包 → **逐文件** md5 双向校验。

用法:
    python scripts/_deploy_dir.py <本地目录绝对路径> <远端目录绝对路径> [host]

纪律 (照搬 bug51/bug52 实战经验):
- scp 与 ssh **分开执行** (ssh 失败不会掩盖 scp 的真实状态)
- 每个文件都比对 md5, 任何一个 MISMATCH 即整体失败 (退出码 2)
- 远端先备份同名目录 (后缀 _bak_<时间戳>), 部署失败可回滚

排除: __pycache__ / *.pyc / .git
"""
import hashlib
import os
import subprocess
import sys
import tarfile
import time


def ssh(host, cmd, t=300):
    return subprocess.run(
        ["ssh", "-o", "StrictHostKeyChecking=no", "root@%s" % host, cmd],
        capture_output=True, timeout=t,
    )


def iter_files(root):
    out = []
    for base, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in ("__pycache__", ".git")]
        for name in files:
            if name.endswith(".pyc"):
                continue
            full = os.path.join(base, name)
            rel = os.path.relpath(full, root).replace("\\", "/")
            out.append((rel, full))
    return sorted(out)


def main():
    if len(sys.argv) < 3:
        print(__doc__)
        sys.exit(2)
    local_dir = os.path.abspath(sys.argv[1])
    remote_dir = sys.argv[2].rstrip("/")
    host = sys.argv[3] if len(sys.argv) > 3 else "172.20.2.134"

    if not os.path.isdir(local_dir):
        print("本地目录不存在:", local_dir)
        sys.exit(2)

    files = iter_files(local_dir)
    if not files:
        print("本地目录没有文件:", local_dir)
        sys.exit(2)

    stamp = time.strftime("%Y%m%d_%H%M%S")
    tar_local = os.path.join(
        os.path.dirname(local_dir), "._deploy_%s.tar.gz" % stamp,
    )
    with tarfile.open(tar_local, "w:gz") as tf:
        for rel, full in files:
            tf.add(full, arcname=rel)

    # ---------- scp (单独执行) ----------
    remote_tar = "/tmp/_deploy_%s.tar.gz" % stamp
    r = subprocess.run(
        ["scp", "-o", "StrictHostKeyChecking=no", tar_local,
         "root@%s:%s" % (host, remote_tar)],
        capture_output=True, timeout=300,
    )
    if r.returncode != 0:
        print("SCP FAILED:", r.stderr.decode("utf-8", errors="replace")[:800])
        os.remove(tar_local)
        sys.exit(1)
    print("PUSHED tarball -> %s" % remote_tar)

    # ---------- 远端解包 + 备份 ----------
    cmd = (
        "set -e; "
        "if [ -d '{d}' ]; then cp -a '{d}' '{d}_bak_{s}' && echo BACKUP_OK; fi; "
        "mkdir -p '{d}'; "
        "tar xzf '{t}' -C '{d}' && echo EXTRACT_OK; "
        "find '{d}' -name '__pycache__' -type d -exec rm -rf {{}} + 2>/dev/null || true; "
        "echo DONE"
    ).format(d=remote_dir, t=remote_tar, s=stamp)
    r2 = ssh(host, cmd, t=300)
    out2 = r2.stdout.decode("utf-8", errors="replace")
    if "DONE" not in out2:
        print("远端解包失败:\n", out2)
        print(r2.stderr.decode("utf-8", errors="replace")[:800])
        os.remove(tar_local)
        sys.exit(1)
    print("EXTRACT_OK  (备份: %s_bak_%s)" % (remote_dir, stamp))

    # ---------- 逐文件 md5 比对 ----------
    mismatch = []
    for rel, full in files:
        local_md5 = hashlib.md5(open(full, "rb").read()).hexdigest()
        remote_file = "%s/%s" % (remote_dir, rel)
        r3 = ssh(host, "md5sum '%s' 2>/dev/null | cut -d' ' -f1" % remote_file, t=60)
        remote_md5 = r3.stdout.decode("utf-8", errors="replace").strip()
        if remote_md5 != local_md5:
            mismatch.append((rel, local_md5, remote_md5))
            print("  MISMATCH %-46s local=%s remote=%s" % (rel, local_md5, remote_md5))
        else:
            print("  OK       %-46s %s" % (rel, local_md5))

    ssh(host, "rm -f '%s'" % remote_tar, t=60)
    os.remove(tar_local)

    if mismatch:
        print("\n!!! %d 个文件 MD5 不一致 !!!" % len(mismatch))
        sys.exit(2)
    print("\nMD5 ALL MATCH (%d files)" % len(files))


if __name__ == "__main__":
    main()
