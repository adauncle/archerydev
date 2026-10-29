"""134 dev: 扩展代码与本地仓库逐文件 md5 比对 (确认部署的就是仓库里的那份)。"""
import hashlib
import os
import subprocess

REMOTE = "/opt/archery/prod"
APP = "sql/extensions/sql_inspect"

local_root = os.path.join(os.getcwd(), APP)
local = {}
for base, dirs, files in os.walk(local_root):
    dirs[:] = [d for d in dirs if d not in ("__pycache__",)]
    for fn in files:
        if fn.endswith(".pyc"):
            continue
        full = os.path.join(base, fn)
        rel = os.path.relpath(full, local_root).replace("\\", "/")
        local[rel] = hashlib.md5(open(full, "rb").read()).hexdigest()

print("本地扩展文件: %d 个" % len(local))

# 远端一次性算出所有文件的 md5
cmd = "find %s/%s -type f -not -path '*__pycache__*' -not -name '*.pyc' -exec md5sum {} \\;" % (
    REMOTE, APP)
r = subprocess.run(["ssh", "-o", "StrictHostKeyChecking=no", "root@172.20.2.134", cmd],
                   capture_output=True, timeout=180)
remote = {}
for line in r.stdout.decode("utf-8", "replace").splitlines():
    if "  " not in line:
        continue
    h, p = line.split("  ", 1)
    p = p.strip()
    if p.startswith(REMOTE + "/"):
        p = p[len(REMOTE) + 1:]
    remote[p.replace(APP + "/", "")] = h.strip()

print("远端扩展文件: %d 个" % len(remote))

bad = []
for rel, h in sorted(local.items()):
    rh = remote.get(rel)
    if rh != h:
        bad.append((rel, h, rh))
        print("  MISMATCH %-46s local=%s remote=%s" % (rel, h, rh))
extra = set(remote) - set(local)
if extra:
    print("  远端多出的文件: %s" % sorted(extra))

if bad:
    print("!!! %d 个文件不一致" % len(bad))
    raise SystemExit(1)
print("MD5 全部一致 (%d files)" % len(local))
