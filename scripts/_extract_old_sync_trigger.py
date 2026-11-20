"""提取修复前的 sync_trigger.py (git c61ce0d) 到工作区, 供 A/B 对照部署。

用法: python scripts/_extract_old_sync_trigger.py
"""
import hashlib
import os
import subprocess

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REL = "sql/extensions/ddl_sync/services/sync_trigger.py"
OUT = os.path.join(ROOT, "scripts", "_old_sync_trigger_c61ce0d.py")

r = subprocess.run(
    ["git", "-C", ROOT, "show", "c61ce0d:" + REL],
    capture_output=True,
)
if r.returncode != 0:
    raise SystemExit("git show failed: " + r.stderr.decode("utf-8", "replace")[:500])

data = r.stdout
with open(OUT, "wb") as f:
    f.write(data)

cur = open(os.path.join(ROOT, REL), "rb").read()


def stat(path, b):
    print("%-46s bytes=%-7d CRLF=%-5d LF=%-5d md5=%s" % (
        os.path.basename(path), len(b), b.count(b"\r\n"), b.count(b"\n"),
        hashlib.md5(b).hexdigest()))


print("修复前 (git c61ce0d):")
stat(OUT, data)
print("修复后 (工作区):")
stat(REL, cur)
print()
print("行尾一致:", (data.count(b"\r\n") == data.count(b"\n")) == (cur.count(b"\r\n") == cur.count(b"\n")))
print("差异行数:", len([
    1 for a, b in zip(data.splitlines(), cur.splitlines()) if a != b
]), "(粗略)")
