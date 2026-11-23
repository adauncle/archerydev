# -*- coding: utf-8 -*-
"""110 prod 只读 —— E9 影响面量化（不传任何文件, 代码经 echo 管道进 manage.py shell）。

E9: 跨库同步块只展示「真的生成了镜像工单」的条目。
问: 现网有多少源工单详情页会因此变化?
  - 有镜像工单的源工单: 列表里少了 skipped 行
  - 一条镜像工单都没有的源工单: 整块隐藏
"""
import subprocess
import sys

HOST = "root@172.20.2.110"
ROOT = "/dbdata/archery_v114_c9236a0"

CODE = r'''
from collections import Counter
from sql.models import SqlWorkflow
from sql.extensions.ddl_sync.models import DdlSyncPair, DdlSyncHistory

hist = DdlSyncHistory.objects.all()
srcs = Counter(h.source_workflow_id for h in hist)

rows_total = hist.count()
rows_with_mirror = hist.exclude(target_workflow_id=None).count()
rows_no_mirror = hist.filter(target_workflow_id=None).count()

print("=== E9 影响面 (110 prod 只读) ===")
print("DdlSyncHistory 总行数:          %d" % rows_total)
print("  有镜像工单 (会展示):           %d" % rows_with_mirror)
print("  无镜像工单 (E9 后不再展示):    %d" % rows_no_mirror)
print("涉及源工单数:                    %d" % len(srcs))

no_mirror_src = []
mixed_src = []
for wf_id, n in srcs.items():
    m = DdlSyncHistory.objects.filter(source_workflow_id=wf_id).exclude(target_workflow_id=None).count()
    if m == 0:
        no_mirror_src.append(wf_id)
    elif m < n:
        mixed_src.append((wf_id, n, m))

print("源工单里「一条镜像工单都没有」(E9 后整块隐藏): %d 个 -> %s" % (len(no_mirror_src), sorted(no_mirror_src)))
print("源工单里「有镜像也有跳过」(E9 后列表变短):     %d 个 -> %s" % (len(mixed_src), sorted(mixed_src)))

print("")
print("=== 按库对拆 (无镜像工单的源工单分布) ===")
for wf_id in sorted(no_mirror_src):
    hs = DdlSyncHistory.objects.filter(source_workflow_id=wf_id)
    for h in hs:
        print("  wf#%s pair=%s(%s) status=%s table=%s" % (
            wf_id, h.pair_id, h.pair.name, h.sync_status, h.table_name))

print("")
print("=== 按库对拆 (全部 history 的 sync_status 分布) ===")
c = Counter((h.pair.name, h.sync_status) for h in hist)
for (pname, st), n in sorted(c.items()):
    print("  %-28s %-9s %d" % (pname, st, n))

print("")
print("=== 有镜像工单的源工单 (E9 后仍然显示, 行为不变) ===")
for wf_id in sorted(set(srcs) - set(no_mirror_src)):
    hs = DdlSyncHistory.objects.filter(source_workflow_id=wf_id)
    print("  wf#%s: history=%d 镜像工单=%s" % (
        wf_id, hs.count(),
        list(hs.exclude(target_workflow_id=None).values_list("target_workflow_id", flat=True))))
'''

# 远端 shell: 代码用单引号包住 ⇒ Python 代码里不能出现单引号 (已确认 CODE 只用双引号)
assert "'" not in CODE, "CODE 里不能出现单引号 (会被远端 shell 截断)"

remote = "cd %s && echo '%s' | PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell" % (ROOT, CODE)

r = subprocess.run(
    ["ssh", "-o", "StrictHostKeyChecking=no", HOST, remote],
    capture_output=True, timeout=300,
)
sys.stdout.write(r.stdout.decode("utf-8", errors="replace"))
err = r.stderr.decode("utf-8", errors="replace")
if err.strip():
    sys.stderr.write(err[:3000])
print("__RC__=%d" % r.returncode)
