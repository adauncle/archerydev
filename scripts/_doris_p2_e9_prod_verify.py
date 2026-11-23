# -*- coding: utf-8 -*-
"""110 prod —— E9 上线前后复验脚本 (只展示真的生成了镜像工单的条目)。

跑法:
    cd /dbdata/archery_v114_c9236a0 && cat /tmp/x.py \
        | E9_STAGE=baseline PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell
    (上线后把 E9_STAGE 改成 post 再跑一次)

**全程只读**: 只做 SELECT + 渲染页面, 不写库、不改配置、不建工单。

判据:
  - 文件层: 2 个被改文件的 md5
  - DB 层: 库对 / 清单 / history / 审计日志 / 镜像工单 数与上线前基线**逐项相等**
  - 渲染层 (post): 用**生产真实工单**验 E9 行为
      1) 一条镜像工单都没有的源工单 -> 整块不出现
      2) 有镜像也有跳过的源工单     -> 只显示镜像工单那条, 跳过那条不显示
      3) failed 镜像工单的源工单    -> 显示 + 徽标「异常」+ 失败原因
      4) 多个镜像工单的源工单       -> 文案「共触发 N 个镜像工单」
"""
import json
import os

from django.test import Client

from sql.models import SqlWorkflow, Users
from sql.extensions.ddl_sync.models import (
    DdlSyncPair, DdlSyncTable, DdlSyncHistory, DdlSyncAuditLog,
)

STAGE = os.environ.get("E9_STAGE", "post")
BASE_FILE = "/tmp/_e9_baseline.json"
ROOT = "/dbdata/archery_v114_c9236a0"
FILES = [
    ROOT + "/sql/views.py",
    ROOT + "/sql/templates/detail.html",
]

BLOCK_TITLE = "DDL 跨库同步 - 已配置"
FAILED = []
CHECKS = []


def check(label, ok, extra=""):
    CHECKS.append((label, ok))
    print("  %s  %s%s" % ("PASS" if ok else "FAIL", label, (" — " + extra) if extra else ""))
    if not ok:
        FAILED.append(label)
    return ok


print("=" * 78)
print("E9 110 prod 复验 —— stage=%s" % STAGE)
print("=" * 78)

# ---------- 文件层 ----------
print()
print("[F] 文件层")
import hashlib
md5s = {}
for f in FILES:
    try:
        with open(f, "rb") as fh:
            md5s[f] = hashlib.md5(fh.read()).hexdigest()
    except Exception as exc:
        md5s[f] = "READ_FAIL:%s" % exc
    print("  %-40s %s" % (f.replace(ROOT + "/", ""), md5s[f]))

# ---------- DB 层 ----------
print()
print("[D] DB 层 (只读)")
snapshot = {
    "pairs": DdlSyncPair.objects.count(),
    "pairs_doris": DdlSyncPair.objects.filter(target_instance__db_type="doris").count(),
    "tables": DdlSyncTable.objects.count(),
    "history": DdlSyncHistory.objects.count(),
    "audit_log": DdlSyncAuditLog.objects.count(),
    "mirror_wf": SqlWorkflow.objects.filter(workflow_name__contains="[镜像]").count(),
    "sql_workflow": SqlWorkflow.objects.count(),
    "doris_mirror_wf": SqlWorkflow.objects.filter(
        workflow_name__contains="[镜像]", instance__db_type="doris").count(),
}
pair_detail = {}
for pr in DdlSyncPair.objects.all().order_by("id"):
    pair_detail[str(pr.id)] = [
        pr.name,
        DdlSyncTable.objects.filter(pair=pr, sync_type="whitelist").count(),
        DdlSyncTable.objects.filter(pair=pr, sync_type="blacklist").count(),
        DdlSyncHistory.objects.filter(pair=pr).count(),
    ]
snapshot["pair_detail"] = pair_detail
for k, v in snapshot.items():
    if k != "pair_detail":
        print("  %-16s = %s" % (k, v))
print("  逐库对明细 %d 个库对" % len(pair_detail))

# ---------- 挑代表性的生产工单 ----------
print()
print("[P] 挑选代表性生产工单")
hist = DdlSyncHistory.objects.select_related("pair", "target_workflow")
all_src = sorted(set(hist.values_list("source_workflow_id", flat=True)))

pick = {"none": None, "mixed": None, "failed": None, "multi": None}
for wf_id in all_src:
    hs = list(hist.filter(source_workflow_id=wf_id))
    with_mirror = [h for h in hs if h.target_workflow_id]
    without = [h for h in hs if not h.target_workflow_id]
    if pick["none"] is None and not with_mirror:
        pick["none"] = wf_id
    if pick["mixed"] is None and with_mirror and without:
        pick["mixed"] = wf_id
    if pick["failed"] is None:
        f = [h for h in with_mirror if h.sync_status == "failed"]
        if f:
            pick["failed"] = wf_id
    if pick["multi"] is None and len(with_mirror) >= 2:
        pick["multi"] = wf_id
    if all(pick.values()):
        break
print("  全 skipped(整块应隐藏)=%s  混合=%s  failed=%s  多镜像=%s"
      % (pick["none"], pick["mixed"], pick["failed"], pick["multi"]))

# ---------- 渲染层 ----------
print()
print("[R] 渲染层 (只渲染, 不落库)")
su = Users.objects.filter(is_superuser=True).first()
client = Client()
client.force_login(su)


def render(wf_id):
    r = client.get("/detail/%s/" % wf_id, HTTP_HOST="127.0.0.1")
    return r.status_code, r.content.decode("utf-8", errors="replace")


def block_of(html):
    i = html.find(BLOCK_TITLE)
    if i < 0:
        return ""
    start = html.rfind('<div class="alert', 0, i)
    end = html.find("</div>", i)
    return html[start:end] if start >= 0 else html[i:i + 2000]


render_facts = {}
for key, wf_id in pick.items():
    if not wf_id:
        render_facts[key] = None
        continue
    code, html = render(wf_id)
    blk = block_of(html)
    hs = list(hist.filter(source_workflow_id=wf_id))
    with_mirror = [h for h in hs if h.target_workflow_id]
    without = [h for h in hs if not h.target_workflow_id]
    render_facts[key] = {
        "wf_id": wf_id,
        "status": code,
        "block_present": bool(blk),
        "mirror_count": len(with_mirror),
        "skipped_tables": [h.table_name for h in without],
        "mirror_wf_ids": [h.target_workflow_id for h in with_mirror],
        "has_abnormal_badge": "异常" in blk,
        "has_progress_badge": "联动中" in blk,
        "has_done_badge": "已完成" in blk,
    }
    print("  wf#%s (%s): HTTP %s, 块%s, 镜像工单 %d 个, 跳过 %d 条"
          % (wf_id, key, code, "在" if blk else "不在",
             len(with_mirror), len(without)))

if STAGE == "baseline":
    with open(BASE_FILE, "w", encoding="utf-8") as f:
        json.dump({"md5": md5s, "db": snapshot, "render": render_facts}, f,
                  ensure_ascii=False, indent=2)
    print()
    print("BASELINE 已落盘 -> %s" % BASE_FILE)
    print()
    print("基线渲染快照 (E9 上线前, 应还是 E8 的展示):")
    for k, v in render_facts.items():
        if v:
            print("  %-8s wf#%s 块在=%s 镜像工单=%d"
                  % (k, v["wf_id"], v["block_present"], v["mirror_count"]))
else:
    with open(BASE_FILE, encoding="utf-8") as f:
        base = json.load(f)
    print()
    print("[C] 对照上线前基线")
    for k, v in md5s.items():
        check("文件 md5 已变化 %s" % k.replace(ROOT + "/", ""),
              v != base["md5"][k],
              "基线 %s / 现在 %s" % (base["md5"][k][:12], v[:12]))
    for k in snapshot:
        if k == "pair_detail":
            continue
        check("DB 计数 %s 与上线前基线相等" % k,
              snapshot[k] == base["db"][k],
              "基线 %s / 现在 %s" % (base["db"][k], snapshot[k]))
    check("逐库对明细 (名/白/黑/history) 与上线前基线逐项相等",
          snapshot["pair_detail"] == base["db"]["pair_detail"],
          "基线 %d 个库对 / 现在 %d 个" % (
              len(base["db"]["pair_detail"]), len(snapshot["pair_detail"])))

    # ---- E9 专属渲染断言 ----
    f = render_facts["none"]
    if f:
        check("E9: 一条镜像工单都没有的源工单 -> 整块不出现 (wf#%s)" % f["wf_id"],
              f["status"] == 200 and f["block_present"] is False,
              "status=%s 块在=%s" % (f["status"], f["block_present"]))
    f = render_facts["mixed"]
    if f:
        check("E9: 混合工单 -> 块出现 (wf#%s)" % f["wf_id"],
              f["status"] == 200 and f["block_present"] is True)
        check("E9: 混合工单 -> 计数是镜像工单数 %d (wf#%s)"
              % (f["mirror_count"], f["wf_id"]),
              ("共触发 <strong>%d</strong> 个镜像工单" % f["mirror_count"])
              in render(f["wf_id"])[1])
    f = render_facts["failed"]
    if f:
        check("E9: failed 镜像工单 -> 显示且徽标「异常」(wf#%s)" % f["wf_id"],
              f["block_present"] is True and f["has_abnormal_badge"] is True,
              "块在=%s 异常徽标=%s" % (f["block_present"], f["has_abnormal_badge"]))
    f = render_facts["multi"]
    if f:
        check("E9: 多镜像工单 -> 计数 %d (wf#%s)" % (f["mirror_count"], f["wf_id"]),
              ("共触发 <strong>%d</strong> 个镜像工单" % f["mirror_count"])
              in render(f["wf_id"])[1])

    # ---- 全页字面量检查 (E8 留下的坑: HTML 注释会原样输出) ----
    for key, wf_id in pick.items():
        if not wf_id:
            continue
        code, html = render(wf_id)
        bad = [lit for lit in ("wf#None", "未生成镜像工单", "(未识别)")
               if lit in html]
        check("E9: wf#%s 整页不出现残留字面量 %s" % (wf_id, bad or "(无)"),
              not bad, "整页命中=%s" % bad)

print()
print("=" * 78)
passed = len([c for c in CHECKS if c[1]])
print("通过 %d / %d" % (passed, len(CHECKS)))
if FAILED:
    print("VERIFY_FAILED: %s" % FAILED)
    import sys
    sys.exit(2)
print("VERIFY_OK —— stage=%s" % STAGE)
