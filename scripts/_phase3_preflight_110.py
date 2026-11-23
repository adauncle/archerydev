# -*- coding: utf-8 -*-
"""110 prod 只读预检 —— 静态清单 vs 生产现场 Doris, 逐前缀 md5 对账。

**不传任何文件**: 代码经 echo 管道进 manage.py shell, 不写文件、不写库。

为什么要这一步:
    清单 (scripts/_phase3_manifest.py) 是 2026-11-23 从生产 Doris 扫出来的**快照**。
    真要写生产之前, 必须确认「现场还是不是这样」——
    逐前缀把现场反解出的源表名排序取 md5, 跟本地清单算出的 md5 比对,
    一致 = 清单与现场逐字节相同, 可以直接写。

顺带复核:
    - 生产 13 个前缀的表数分布 (跟 changelog §2.2 对照)
    - 已配的 pair 22 / 23 的白名单是否仍等于现场反解结果 (没被人手改过)
    - 库对总数 / Doris 实例 / 目标库
"""
import hashlib
import json
import os
import subprocess
import sys

HOST = "root@172.20.2.110"
ROOT = "/dbdata/archery_v114_c9236a0"
HERE = os.path.dirname(os.path.abspath(__file__))

# 注意: 远端代码会被包在单引号里 echo 过去, 代码里**不能出现单引号**
CODE = r'''
import hashlib
from sql.extensions.ddl_sync.models import DdlSyncPair, DdlSyncTable
from sql.extensions.ddl_sync.services import compute_diff as CD

pairs = list(DdlSyncPair.objects.select_related(
    "source_instance", "target_instance").order_by("id"))
doris_pairs = [p for p in pairs if p.target_instance.db_type == "doris"]
dp = doris_pairs[0]
inst = dp.target_instance
tables = CD._fetch_tables(inst, dp.target_db)

suffixes = []
for p in doris_pairs:
    for s in (p.target_table_suffixes or "").split(","):
        s = s.strip()
        if s and s not in suffixes:
            suffixes.append(s)

by = {}
odd = []
for t in sorted(tables):
    if not t.startswith("ods_"):
        odd.append(t)
        continue
    body = t[4:]
    for s in suffixes:
        if body.endswith("_" + s):
            body = body[: -(len(s) + 1)]
            break
    if "_" not in body:
        odd.append(t)
        continue
    pref, src = body.split("_", 1)
    by.setdefault(pref, []).append(src)

print("__PREFIX_MD5__")
for pref in sorted(by):
    srcs = sorted(by[pref])
    h = hashlib.md5("\n".join(srcs).encode("utf-8")).hexdigest()
    print("%s\t%d\t%s" % (pref, len(srcs), h))
print("__END__")
print("__MISC__")
print("total_tables\t%d" % len(tables))
print("odd_tables\t%s" % ",".join(odd))
print("suffixes\t%s" % ",".join(suffixes))
print("pair_total\t%d" % len(pairs))
print("doris_instance\t%s\t%s\t%s\t%s" % (
    inst.id, inst.instance_name, inst.host, inst.port))
print("target_db\t%s" % dp.target_db)
for p in doris_pairs:
    live = set(by.get(p.target_table_prefix, []))
    wl = set(DdlSyncTable.objects.filter(
        pair=p, sync_type="whitelist").values_list("table_name", flat=True))
    bl = set(DdlSyncTable.objects.filter(
        pair=p, sync_type="blacklist").values_list("table_name", flat=True))
    print("pair\t%s\t%s\t%s\tprefix=%s\tsuffixes=%s\tmode=%s\tenabled=%s\tgrp=%s\twl=%d\tbl=%d\twl_eq_live=%s" % (
        p.id, p.name, p.source_db, p.target_table_prefix, p.target_table_suffixes,
        p.sync_mode, p.enabled, p.target_group_id, len(wl), len(bl), wl == live))
print("__END2__")
'''

assert "'" not in CODE, "CODE 里不能出现单引号"

# ---------- 本地: 从静态清单算 md5 ----------
import importlib.util

spec = importlib.util.spec_from_file_location(
    "phase3_manifest", os.path.join(HERE, "_phase3_manifest.py"))
M = importlib.util.module_from_spec(spec)
spec.loader.exec_module(M)

local = {}
for pref, wl in M.WHITELIST.items():
    srcs = sorted(wl.keys())
    local[pref] = (len(srcs), hashlib.md5("\n".join(srcs).encode("utf-8")).hexdigest())

# ---------- 远端 ----------
remote = "cd %s && echo '%s' | PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell" % (ROOT, CODE)
r = subprocess.run(
    ["ssh", "-o", "StrictHostKeyChecking=no", HOST, remote],
    capture_output=True, timeout=600,
)
out = r.stdout.decode("utf-8", errors="replace")
err = r.stderr.decode("utf-8", errors="replace")
if "__PREFIX_MD5__" not in out:
    sys.stdout.write(out)
    sys.stderr.write(err[:3000])
    print("__RC__=%d" % r.returncode)
    sys.exit(1)

live = {}
for line in out.split("__PREFIX_MD5__", 1)[1].split("__END__", 1)[0].strip().splitlines():
    pref, n, h = line.split("\t")
    live[pref] = (int(n), h)

misc = out.split("__MISC__", 1)[1].split("__END2__", 1)[0].strip()

print("=== 生产 Doris ods 现场 (13 个前缀) ===")
print("%-9s %-7s %-7s %s" % ("前缀", "现场", "清单", "md5 是否一致"))
ok = True
for pref in sorted(live, key=lambda k: -live[k][0]):
    ln, lh = local.get(pref, (None, None))
    same = (lh == live[pref][1]) and (ln == live[pref][0])
    if pref in M.NEW_PREFIXES and not same:
        ok = False
    print("%-9s %-7s %-7s %s" % (
        pref, live[pref][0], ln if ln is not None else "-",
        "一致" if same else ("清单外" if ln is None else "★不一致")))
print("")
print("=== 11 个新前缀逐个 md5 对账 ===")
for pref in sorted(M.NEW_PREFIXES):
    ln, lh = local[pref]
    ln2, lh2 = live.get(pref, (0, ""))
    same = (ln == ln2 and lh == lh2)
    ok = ok and same
    print("  %-8s 清单 %3d 行 / 现场 %3d 行  %s" % (
        pref, ln, ln2, "一致" if same else "★不一致"))
print("")
print("=== 现场其它信息 ===")
print(misc)
print("")
print("预检结论: %s" % ("通过 —— 清单与生产现场逐字节一致, 可进入 apply" if ok else "★不通过, 禁止写生产"))
print("__PREFLIGHT__ result=%s" % ("OK" if ok else "FAIL"))
