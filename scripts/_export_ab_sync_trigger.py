# -*- coding: utf-8 -*-
"""导出历史版 sync_trigger.py 供 A/B 用 (字节精确, 不用 PowerShell 管道)。

产出:
    scripts/_ab_sync_trigger_A0.py   = 809e565^ (2026-12-14 改动**前**)
    scripts/_ab_sync_trigger_B_prod.py = 809e565 (2026-12-14 改动**后** = 当前生产版)
"""
import subprocess

PAIRS = [
    ("809e565^", "scripts/_ab_sync_trigger_A0.py"),
    ("809e565", "scripts/_ab_sync_trigger_B_prod.py"),
]

for rev, out in PAIRS:
    p = subprocess.run(
        ["git", "cat-file", "blob", "%s:sql/extensions/ddl_sync/services/sync_trigger.py" % rev],
        capture_output=True,
    )
    if p.returncode != 0:
        raise SystemExit("取 blob 失败: %s" % rev)
    data = p.stdout
    with open(out, "wb") as f:
        f.write(data)
    print("%s -> %s  %d bytes  CRLF=%d 裸LF=%d BOM=%s"
          % (rev, out, len(data),
             data.count(b"\r\n"), data.count(b"\n") - data.count(b"\r\n"),
             data[:3] == b"\xef\xbb\xbf"))
