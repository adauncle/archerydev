# -*- coding: utf-8 -*-
"""110 prod 只读复验 —— varchar(65533) 改动已上线, 验证生产上跑的就是新行为。

验什么:
    1. 110 prod 上**实际加载的**代码, Doris 分支的列改写结果
       (varchar(n) / char(n) -> varchar(65533); COMMENT/DEFAULT 不误伤; 其它类型不动)
    2. MySQL 历史库路线走的 _apply_transform_rule() 在生产上也不改 varchar
    3. 业务数据没被动: 镜像工单 / history / 工单计数 与上线前一致
    4. gunicorn 真实 HTTP 健康检查

⚠ 不往 110 prod 传任何文件: 代码经 echo 管道进 manage.py shell, 只 SELECT + 纯函数调用。
⚠ 不在生产上生成任何工单 (不污染生产业务数据) —— 函数级验证 + 真实 HTTP 就够了:
   同一份代码已在 134 dev 跑过 17/17 端到端真跑 (含真在 Doris 执行 varchar(65533))。
"""
import subprocess
import sys

HOST = "172.20.2.110"
ROOT = "/dbdata/archery_v114_c9236a0"

CODE = r'''
import json
from sql.extensions.ddl_sync.models import DdlSyncPair
from sql.extensions.ddl_sync.services import sync_trigger as ST
from sql.extensions.ddl_sync.services.sync_trigger import (
    _to_doris_add_column, _widen_varchar_to_doris_max, _apply_transform_rule,
)
from django.utils import timezone

out = {}
out["version_marker"] = ST._DORIS_VARCHAR_MAX_LEN

# 远端代码被包在单引号里 echo 过去, 代码里不能出现单引号 -> 用 chr(39) 拼
Q = chr(39)

# 1. Doris 分支: 列定义改写
cases = [
    ("`c1` VARCHAR(64) NULL", "VARCHAR(65533)"),
    ("`c1` char(10) NULL", "VARCHAR(65533)"),
    ("`c1` varchar ( 64 ) NULL", "VARCHAR(65533)"),
    ("`c1` int COMMENT " + Q + "varchar(10)" + Q, "varchar(10)"),
    ("`c1` DECIMAL(10,2) NULL", "DECIMAL(10,2)"),
    ("`c1` TEXT NULL", "TEXT"),
    ("`c1` INT NULL", "INT"),
]
doris_res = []
for coldef, expect in cases:
    sql, note = _to_doris_add_column(coldef, "ods_x_df")
    doris_res.append({
        "coldef": coldef,
        "sql": sql,
        "note": note,
        "expect_in": expect,
        "ok": expect in sql,
    })
out["doris"] = doris_res

# 2. MySQL 分支: _apply_transform_rule 不改 varchar
pair = DdlSyncPair.objects.filter(id=22).first()
mysql_res = []
for coldef in ("`c1` VARCHAR(64) NULL", "`c1` char(10) NULL"):
    sql = _apply_transform_rule("ALTER TABLE `t1` ADD COLUMN " + coldef + ";", pair, "t1")
    mysql_res.append({
        "coldef": coldef,
        "sql": sql,
        "unchanged": ("VARCHAR(64)" in sql or "char(10)" in sql) and "65533" not in sql,
    })
out["mysql"] = mysql_res

# 3. 业务数据计数 + 最新一条的时间戳 (用来证明部署后没产生新数据)
from sql.models import SqlWorkflow
from sql.extensions.ddl_sync.models import DdlSyncHistory, DdlSyncTable, DdlSyncAuditLog

def latest_dt(qs, field="created_at"):
    obj = qs.order_by("-%s" % field).first()
    if not obj:
        return ""
    dt = getattr(obj, field)
    # 生产上 USE_TZ=False, 存的是 naive datetime -> 不能直接 localtime()
    if timezone.is_aware(dt):
        dt = timezone.localtime(dt)
    return dt.strftime("%Y-%m-%d %H:%M:%S")

DEPLOY_AT = "2026-11-27 16:24:22"
out["deploy_at"] = DEPLOY_AT
out["counts"] = {
    "mirror": SqlWorkflow.objects.filter(workflow_name__contains="[镜像]").count(),
    "wf": SqlWorkflow.objects.count(),
    "hist": DdlSyncHistory.objects.count(),
    "audit_log": DdlSyncAuditLog.objects.count(),
    "pairs": DdlSyncPair.objects.count(),
    "tables": DdlSyncTable.objects.count(),
}
out["latest"] = {
    "wf": latest_dt(SqlWorkflow.objects.all(), "create_time"),
    "hist": latest_dt(DdlSyncHistory.objects.all()),
    "audit_log": latest_dt(DdlSyncAuditLog.objects.all()),
}
# 部署时刻之前的最后一条 (用来交叉印证)
out["latest_before_deploy"] = {
    "wf": latest_dt(SqlWorkflow.objects.filter(create_time__lt=DEPLOY_AT), "create_time"),
    "hist": latest_dt(DdlSyncHistory.objects.filter(created_at__lt=DEPLOY_AT)),
    "audit_log": latest_dt(DdlSyncAuditLog.objects.filter(created_at__lt=DEPLOY_AT)),
}
out["counts_before_deploy"] = {
    "wf": SqlWorkflow.objects.filter(create_time__lt=DEPLOY_AT).count(),
    "hist": DdlSyncHistory.objects.filter(created_at__lt=DEPLOY_AT).count(),
    "audit_log": DdlSyncAuditLog.objects.filter(created_at__lt=DEPLOY_AT).count(),
}
print("__JSON_BEGIN__")
print(json.dumps(out, ensure_ascii=False))
print("__JSON_END__")
'''

assert "'" not in CODE, "CODE 里不能出现单引号"

remote = "cd %s && echo '%s' | PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell" % (ROOT, CODE)
r = subprocess.run(
    ["ssh", "-o", "StrictHostKeyChecking=no", "root@%s" % HOST, remote],
    capture_output=True, timeout=300,
)
out = r.stdout.decode("utf-8", errors="replace")
if "__JSON_BEGIN__" not in out:
    sys.stdout.write(out)
    sys.stderr.write(r.stderr.decode("utf-8", "replace")[:3000])
    print("__RC__=%d" % r.returncode)
    sys.exit(1)

import json
data = json.loads(out.split("__JSON_BEGIN__", 1)[1].split("__JSON_END__", 1)[0].strip())

FAILED = []
CHECKS = []


def check(label, ok, extra=""):
    CHECKS.append((label, ok))
    print("  %s  %s%s" % ("PASS" if ok else "FAIL", label, (" — " + extra) if extra else ""))
    if not ok:
        FAILED.append(label)


print("=" * 78)
print("Phase 4 —— 110 prod 复验 (varchar(65533))")
print("=" * 78)

print("")
print("[1] Doris 分支列改写 (生产上实际加载的代码)")
check("Doris VARCHAR_MAX_LEN 常量 = 65533", data["version_marker"] == 65533,
      str(data["version_marker"]))
for it in data["doris"]:
    check("Doris 改写: %s" % it["coldef"], it["ok"], it["sql"])

print("")
print("[2] MySQL 历史库路线零影响 (_apply_transform_rule)")
for it in data["mysql"]:
    check("MySQL 不改 varchar: %s" % it["coldef"], it["unchanged"], it["sql"])

print("")
print("[3] 部署副作用检查: 部署时刻 = 2026-11-27 16:24:22 (重启前后)")
print("    ⇒ 部署后**不应产生任何**新工单 / 新同步记录 / 新操作日志")
for key, label in (("wf", "工单"), ("hist", "同步 history"), ("audit_log", "操作日志")):
    latest = data["latest"].get(key)
    before = data["latest_before_deploy"].get(key)
    check("%s 最新一条的时间早于部署时刻" % label,
          bool(latest) and latest < "2026-11-27 16:24:22",
          "最新 %s (部署前 %s)" % (latest, before))
check("库对数 32 (配置没动)", data["counts"]["pairs"] == 32, str(data["counts"]["pairs"]))
check("清单行 1827 (配置没动)", data["counts"]["tables"] == 1827, str(data["counts"]["tables"]))
print("    当前计数: 工单 %d / history %d / 操作日志 %d / 镜像工单 %d" % (
    data["counts"]["wf"], data["counts"]["hist"],
    data["counts"]["audit_log"], data["counts"]["mirror"]))
print("    (比 11/23 的 5106/54/24 多, 是这 4 天生产自然业务产生的 —— 见上面时间戳判定)")

print("")
print("[4] gunicorn 真实 HTTP 健康检查")
for path, label in (("/ddl_sync/pair/list/", "库对列表页"),
                     ("/sqlquery/", "查询页")):
    cmd = ("curl -s -o /dev/null -w '%{http_code}' --max-time 20 "
           "http://127.0.0.1:9123" + path)
    rr = subprocess.run(
        ["ssh", "-o", "StrictHostKeyChecking=no", "root@%s" % HOST, cmd],
        capture_output=True, timeout=120,
    )
    code = rr.stdout.decode("utf-8", "replace").strip()
    # 未登录会 302 跳登录页 —— 302 说明路由和 gunicorn 都活着; 500 才是真问题
    check("HTTP %s 正常 (302/200, 非 5xx)" % label, code in ("200", "302"), "code=%r" % code)

print("")
print("=" * 78)
print("复验汇总: 通过 %d / 共 %d" % (
    sum(1 for _, ok in CHECKS if ok), len(CHECKS)))
if FAILED:
    print("失败项:")
    for f in FAILED:
        print("  - %s" % f)
print("=" * 78)
print("__PHASE4_PROD__ pass=%d fail=%d" % (
    sum(1 for _, ok in CHECKS if ok), len(FAILED)))
if FAILED:
    sys.exit(1)
