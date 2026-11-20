"""从 134 dev 拉演练证据文件到本地工作区。

用法: python scripts/_fetch_drill_evidence.py
"""
import os
import subprocess

HOST = "172.20.2.134"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEST = os.path.join(ROOT, "docs", "reports")

FILES = [
    ("/tmp/_doris_p1e_new.log", "2026-11-20_doris-sync-drill-new.log"),
    ("/tmp/_doris_p1e_old.log", "2026-11-20_doris-sync-drill-old.log"),
    ("/tmp/_doris_p1e_report_new.json", "2026-11-20_doris-sync-drill-report-new.json"),
    ("/tmp/_doris_p1e_report_old.json", "2026-11-20_doris-sync-drill-report-old.json"),
]

if not os.path.isdir(DEST):
    os.makedirs(DEST)

for remote, local in FILES:
    out = os.path.join(DEST, local)
    r = subprocess.run(
        ["scp", "-o", "StrictHostKeyChecking=no",
         "root@%s:%s" % (HOST, remote), out],
        capture_output=True, timeout=180,
    )
    if r.returncode != 0:
        print("FAIL %s -> %s: %s" % (remote, local, r.stderr.decode("utf-8", "replace")[:300]))
        continue
    size = os.path.getsize(out)
    print("OK   %-42s -> %s (%d bytes)" % (remote, local, size))
