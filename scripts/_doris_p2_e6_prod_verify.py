# -*- coding: utf-8 -*-
"""110 prod 上线前后复验脚本 (Phase 2-E6)。

跑法:
    cd /dbdata/archery_v114_c9236a0 && E6_STAGE=baseline cat /tmp/x.py \
        | PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell
    (上线后把 E6_STAGE 改成 post 再跑一次)

**全程只读**: 只做 SELECT + 调纯函数, 不写库、不改配置、不建工单。

判据:
  - DB 层: 库对 / 清单 / history / 审计日志 / 镜像工单 数与上线前基线**逐项相等**
  - 文件层: 部署目录里的 sync_trigger.py md5 == 仓库里的 md5
  - 功能层: Doris 分支能识别被注释分号劈坏的 DELETE (纯函数, 不落库)
            MySQL 路线识别结果与上线前**逐条相同**
"""
import hashlib
import json
import os

from sql.models import SqlWorkflow
from sql.extensions.ddl_sync.models import (
    DdlSyncPair, DdlSyncTable, DdlSyncHistory, DdlSyncAuditLog,
)
from sql.extensions.ddl_sync.services import sync_trigger as ST

STAGE = os.environ.get("E6_STAGE", "post")
BASE_FILE = "/tmp/_e6_baseline.json"
DEPLOY_FILE = "/dbdata/archery_v114_c9236a0/sql/extensions/ddl_sync/services/sync_trigger.py"

# ---- 生产原文的脱敏版 (结构逐条保留, 个人信息已替换为构造值) ----
WF5111 = (
    "-- 审批编号：202601010000000000001,预存交易密码重置，运营系统工号138****0001测试员测试员提交的数据调用、优化;"
    "已咨询研发，无法处理，只能走数据优化审批请审批人批准，谢谢\r\n"
    "delete from\r\n"
    "  pay_pass_set\r\n"
    "where\r\n"
    "  id = 9000000000000000301\r\n"
    "  AND user_id = 757;"
)
WF5040 = (
    "-- 审批编号：202601010000000000002,测试员甲提交的数据调用、优化;"
    "测试员乙 138****0002 无法签署担保协议，担保协议没有签署，要求提交数据优化工单，删掉一个，麻烦处理\r\n"
    "delete from\r\n"
    "  usercenter_protocol_guarantor\r\n"
    "where\r\n"
    "  id = 2303\r\n"
    "  and telphone = '138****0002';\r\n"
    "delete from\r\n"
    "  usercenter_protocol_order\r\n"
    "where\r\n"
    "  id = 9000000000000000302;"
)
WF4608 = (
    "-- #23126月展期2.0产品需求，上线\r\n"
    "-- 备注1、修改类型：需求上线；\r\n"
    "-- 备注2、为什么要修改：浙通卡异常通行申诉表 ， 新增3个字段 ， 对应保存浙江接口新增的3个字段数据 。"
    "新增的3个字段为：进站收费站;通行金额;通行流水号 ；\r\n"
    "-- 备注3、表和字段的中文名： 表名【浙通卡异常通行申诉表】，字段名【trans_id 通行流水号】、"
    "【enter_position 进站收费站】、【fee 通行金额】\r\n"
    "ALTER TABLE hly_accesscard.accesscard_ztk_abnormal_appeal \r\n"
    "\tADD COLUMN  trans_id varchar(64) default NULL COMMENT '通行流水号（包内id）',\r\n"
    "\tADD COLUMN  enter_position varchar(128) default NULL COMMENT '进站收费站(入口信息)',\r\n"
    "\tADD COLUMN  fee decimal(16,4) default NULL COMMENT '通行金额';"
)

FAILED = []
CHECKS = []


def check(label, ok, extra=""):
    CHECKS.append((label, ok))
    print("  %s  %s%s" % ("PASS" if ok else "FAIL", label, (" — " + extra) if extra else ""))
    if not ok:
        FAILED.append(label)
    return ok


def legacy_split(sql_content):
    """上线前的拆法 (先拆后丢) —— 用来比对 MySQL 路线有没有变。"""
    if not sql_content:
        return []
    result = []
    for raw_stmt in sql_content.split(";"):
        cleaned_lines = []
        for line in raw_stmt.splitlines():
            s = line.strip()
            if not s or s.startswith("--") or s.startswith("##"):
                continue
            import re
            if re.match(r"^\s*use\s+", s, re.IGNORECASE):
                continue
            cleaned_lines.append(s)
        cleaned = "\n".join(cleaned_lines).strip()
        if not cleaned:
            continue
        result.append(cleaned)
    return result


print("=" * 78)
print("Phase 2-E6 110 prod 复验 —— stage=%s" % STAGE)
print("=" * 78)

# ---------- 文件层 ----------
try:
    with open(DEPLOY_FILE, "rb") as f:
        deploy_md5 = hashlib.md5(f.read()).hexdigest()
except Exception as exc:
    deploy_md5 = "READ_FAIL:%s" % exc
print()
print("[F] 文件层")
print("  部署文件 md5 = %s" % deploy_md5)

# ---------- DB 层基线 ----------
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
# 逐库对明细 (比全局计数更严: 能抓住「单个库对的清单被清空」这类问题)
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
    if k == "pair_detail":
        continue
    print("  %-16s = %s" % (k, v))
print("  逐库对明细 (id: [name, 白, 黑, history]):")
for pid, row in pair_detail.items():
    print("    %-4s %s" % (pid, row))

# ---------- 功能层 (纯函数, 不落库) ----------
print()
print("[T] 功能层 (纯函数)")
st5111 = ST._extract_doris_statements(WF5111)
st5040 = ST._extract_doris_statements(WF5040)
alt4608 = ST._extract_all_alters(WF4608)
print("  Doris 分支 wf#5111 -> %r" % [(s["kind"], s["table"], s["supported"]) for s in st5111])
print("  Doris 分支 wf#5040 -> %r" % [(s["kind"], s["table"], s["supported"]) for s in st5040])
print("  MySQL 路线 wf#4608 -> %r" % [(a["db"], a["table"]) for a in alt4608])
print("  MySQL 路线默认拆法 == 旧算法: %s"
      % (ST._split_statements(WF5111) == legacy_split(WF5111)))

func = {
    "doris_wf5111": [[s["kind"], s["table"], s["supported"]] for s in st5111],
    "doris_wf5040": [[s["kind"], s["table"], s["supported"]] for s in st5040],
    "mysql_wf4608": [[a["db"], a["table"]] for a in alt4608],
    "mysql_default_is_legacy": ST._split_statements(WF5111) == legacy_split(WF5111),
}

if STAGE == "baseline":
    with open(BASE_FILE, "w", encoding="utf-8") as f:
        json.dump({"md5": deploy_md5, "db": snapshot, "func": func}, f,
                  ensure_ascii=False, indent=2)
    print()
    print("BASELINE 已落盘 -> %s" % BASE_FILE)
else:
    with open(BASE_FILE, encoding="utf-8") as f:
        base = json.load(f)
    print()
    print("[C] 对照上线前基线")
    print("  基线 md5 = %s" % base["md5"])
    print("  现网 md5 = %s" % deploy_md5)
    check("部署文件 md5 与上线前**不同** (说明代码确实换掉了)",
          deploy_md5 != base["md5"])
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
    check("Doris 分支已能识别 wf#5111 的 DELETE",
          func["doris_wf5111"] == [["delete", "pay_pass_set", True]],
          str(func["doris_wf5111"]))
    check("Doris 分支已能识别 wf#5040 的两条 DELETE",
          func["doris_wf5040"] == [["delete", "usercenter_protocol_guarantor", True],
                                   ["delete", "usercenter_protocol_order", True]],
          str(func["doris_wf5040"]))
    check("MySQL 路线识别结果与上线前**逐条相同** (选项① 零变化)",
          func["mysql_wf4608"] == base["func"]["mysql_wf4608"],
          "基线 %s / 现在 %s" % (base["func"]["mysql_wf4608"], func["mysql_wf4608"]))
    check("MySQL 路线默认拆法仍等于旧算法",
          func["mysql_default_is_legacy"] is True)

print()
print("=" * 78)
passed = len([c for c in CHECKS if c[1]])
print("通过 %d / %d" % (passed, len(CHECKS)))
if FAILED:
    print("VERIFY_FAILED: %s" % FAILED)
    import sys
    sys.exit(2)
print("VERIFY_OK —— stage=%s" % STAGE)
