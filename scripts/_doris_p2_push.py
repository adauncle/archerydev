"""110 prod 精确推送: 只推 Doris 同步这 6 个文件到暂存区, 逐个 md5 双向校验。

用法: python scripts/_doris_p2_push.py <远端暂存根目录>
例:   python scripts/_doris_p2_push.py /tmp/_doris_p2_stage_20261120
"""
import hashlib
import os
import subprocess
import sys

HOST = "172.20.2.110"
ROOT = r"G:\MiniMax工作空间\archery_dev"

FILES = [
    "sql/extensions/ddl_sync/models.py",
    "sql/extensions/ddl_sync/forms.py",
    "sql/extensions/ddl_sync/services/sync_trigger.py",
    "sql/extensions/ddl_sync/templates/ddl_sync/pair_form.html",
    "sql/extensions/ddl_sync/templates/ddl_sync/pair_detail.html",
    "sql/extensions/ddl_sync/migrations/0005_ddlsyncpair_target_table_prefix_and_more.py",
]


def ssh(cmd, t=180):
    return subprocess.run(
        ["ssh", "-o", "StrictHostKeyChecking=no", "root@%s" % HOST, cmd],
        capture_output=True, timeout=t,
    )


def main():
    stage = sys.argv[1].rstrip("/")
    bad = 0
    for rel in FILES:
        local = os.path.join(ROOT, rel.replace("/", os.sep))
        remote = "%s/%s" % (stage, rel)
        local_md5 = hashlib.md5(open(local, "rb").read()).hexdigest()

        # 先建目录 (scp 与 ssh 分开执行, ssh 失败不掩盖 scp 状态)
        r = ssh("mkdir -p '%s'" % os.path.dirname(remote))
        if r.returncode != 0:
            print("MKDIR FAIL", os.path.dirname(remote), r.stderr.decode("utf-8", "replace")[:200])
            bad += 1
            continue

        r = subprocess.run(
            ["scp", "-o", "StrictHostKeyChecking=no", local,
             "root@%s:%s" % (HOST, remote)],
            capture_output=True, timeout=180,
        )
        if r.returncode != 0:
            print("SCP FAIL", rel, r.stderr.decode("utf-8", "replace")[:300])
            bad += 1
            continue

        r2 = ssh("md5sum '%s' 2>/dev/null | cut -d' ' -f1" % remote)
        remote_md5 = r2.stdout.decode("utf-8", "replace").strip()
        if remote_md5 != local_md5:
            print("MISMATCH %-62s local=%s remote=%s" % (rel, local_md5, remote_md5))
            bad += 1
        else:
            print("OK       %-62s %s" % (rel, local_md5))

    print()
    print("PUSH_ALL_OK" if bad == 0 else "PUSH_FAILED bad=%d" % bad)
    sys.exit(0 if bad == 0 else 2)


if __name__ == "__main__":
    main()
