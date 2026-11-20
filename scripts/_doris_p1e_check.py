"""Phase 1-E1: 核验 134 dev 上 Doris 同步相关 7 个文件与本地 md5 一致 + 迁移状态。

用法: python scripts/_doris_p1e_check.py
"""
import hashlib
import os
import subprocess
import sys

LOCAL_ROOT = r"G:\MiniMax工作空间\archery_dev"
REMOTE_ROOT = "/opt/archery/prod"

FILES = [
    "sql/extensions/ddl_sync/models.py",
    "sql/extensions/ddl_sync/forms.py",
    "sql/extensions/ddl_sync/services/sync_trigger.py",
    "sql/extensions/ddl_sync/templates/ddl_sync/pair_form.html",
    "sql/extensions/ddl_sync/templates/ddl_sync/pair_detail.html",
    "sql/extensions/ddl_sync/migrations/0005_ddlsyncpair_target_table_prefix_and_more.py",
    "tests/test_ddl_sync_doris.py",
]


def ssh(cmd, t=180):
    r = subprocess.run(
        ["ssh", "-o", "StrictHostKeyChecking=no", "root@172.20.2.134", cmd],
        capture_output=True, timeout=t,
    )
    return r.stdout.decode("utf-8", errors="replace"), r.stderr.decode("utf-8", errors="replace"), r.returncode


def md5_file(path):
    with open(path, "rb") as f:
        return hashlib.md5(f.read()).hexdigest()


def main():
    # 远端一次性算所有 md5
    remote_paths = " ".join("'%s/%s'" % (REMOTE_ROOT, f) for f in FILES)
    out, err, rc = ssh("md5sum %s 2>&1" % remote_paths)
    if rc != 0:
        print("SSH/md5 FAILED rc=%s" % rc)
        print(err[:2000])
        sys.exit(1)
    remote_md5 = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 2:
            remote_md5[parts[1].strip("'")] = parts[0]

    all_ok = True
    print("=== md5 双向校验 (7 文件) ===")
    for rel in FILES:
        lp = os.path.join(LOCAL_ROOT, rel.replace("/", os.sep))
        if not os.path.exists(lp):
            print("SKIP  %-75s (本地不存在)" % rel)
            continue
        lm = md5_file(lp)
        rm = remote_md5.get("%s/%s" % (REMOTE_ROOT, rel))
        if rm is None:
            print("MISS  %-75s (远端不存在)" % rel)
            all_ok = False
        elif rm != lm:
            print("DIFF  %-75s local=%s remote=%s" % (rel, lm, rm))
            all_ok = False
        else:
            print("OK    %-75s %s" % (rel, lm))

    print()
    print("=== 迁移状态 ===")
    out, err, rc = ssh(
        "cd %s && PYTHONIOENCODING=utf-8 venv/bin/python manage.py showmigrations ddl_sync 2>&1 | tail -12"
        % REMOTE_ROOT
    )
    print(out.strip() or err.strip()[:1500])

    print()
    print("=== makemigrations --check ===")
    out, err, rc = ssh(
        "cd %s && PYTHONIOENCODING=utf-8 venv/bin/python manage.py makemigrations --check --dry-run ddl_sync 2>&1 | tail -5"
        % REMOTE_ROOT
    )
    print(out.strip() or err.strip()[:800])

    print()
    print("=== 服务状态 ===")
    out, err, rc = ssh(
        "systemctl is-active archery-prod-gunicorn; systemctl is-active archery-prod-qcluster; "
        "systemctl show archery-prod-gunicorn -p ActiveEnterTimestamp"
    )
    print(out.strip())

    print()
    print("RESULT:", "ALL_MD5_OK" if all_ok else "MD5_PROBLEM")
    sys.exit(0 if all_ok else 2)


if __name__ == "__main__":
    main()
