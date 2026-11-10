# -*- coding: utf-8 -*-
"""DBA-bug 54 —— 110 prod 发布后只读验证（不建表 / 不写库 / 不执行任何 DDL）。

跑法: cd /dbdata/archery_v114_c9236a0 && \
      PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell < /tmp/_b54_verify_110.py

验证 6 件事:
  V1  新代码已加载 (detect_target_identity / check_target_readonly 存在)
  V2  _get_creds() 保持 instance 配置端口 (不再被 @@port 替换)  ★ 核心断言
  V3  实例 31 配置端口(6446) 的落点是 master (read_only=0, 非副本)
  V4  @@port(3306) 的落点是只读 replica  —— 这正是旧代码会连过去的地方 ★ 生产级复现
  V5  预检第 6 关: master 落点 PASS / replica 落点 FAIL 且消息直指真因
  V6  summary 动态化 (6 关)

输出末行打印 VERIFY_ALL_PASS 表示全过。
"""
import json

from sql.models import Instance
from sql.extensions.ddl_gh_ost.services import db as db_svc
from sql.extensions.ddl_gh_ost.services import precheck as pre_svc
from sql.extensions.ddl_gh_ost.services.precheck import run_all_prechecks

TARGET_HOST = "172.20.2.20"
CONFIG_PORT = 6446      # 实例 31 配的端口 = master 入口
REPLICA_PORT = 3306     # @@port 报的端口 = 只读 replica 入口

DB_NAME = "hly_platform"
TABLE = "waybill_union_carrier"
ALTER_SQL = "ALTER TABLE waybill_union_carrier ADD INDEX idx_project_id (project_id)"

FAILED = []


def check(label, cond, detail=""):
    mark = "OK  " if cond else "FAIL"
    print("  [%s] %s%s" % (mark, label, ("  ->  " + detail) if detail else ""))
    if not cond:
        FAILED.append(label)
    return cond


class PortShim:
    """用实例 31 的凭据, 换一个端口去连 —— 用来复现「旧代码会连的那个端口」。"""

    def __init__(self, base, port):
        self.instance_name = "%s (shim port=%s)" % (base.instance_name, port)
        self.host = base.host
        self.port = port
        self.db_name = base.db_name
        self._base = base

    def get_username_password(self):
        return self._base.get_username_password()


print("=" * 72)
print("DBA-bug 54 —— 110 prod 发布后只读验证")
print("=" * 72)

# ---------- V1 新代码已加载 ----------
print("\n--- V1 新代码已加载 ---")
check("db.detect_target_identity 存在", hasattr(db_svc, "detect_target_identity"))
check("precheck.check_target_readonly 存在", hasattr(pre_svc, "check_target_readonly"))

# ---------- 取实例 31 ----------
inst = None
for i in Instance.objects.filter(host=TARGET_HOST):
    print("    候选实例: id=%s name=%s host=%s port=%s type=%s"
          % (i.id, i.instance_name, i.host, i.port, i.type))
    if int(i.port) == CONFIG_PORT:
        inst = i
if inst is None:
    print("  [FAIL] 找不到 host=%s port=%s 的实例" % (TARGET_HOST, CONFIG_PORT))
    FAILED.append("实例查找")
    print("VERIFY_ALL_FAIL")
    raise SystemExit(1)
print("    锁定实例: id=%s name=%s" % (inst.id, inst.instance_name))

# ---------- V2 端口决策: 保持配置端口 ----------
print("\n--- V2 _get_creds() 保持 instance 配置端口 ---")
_user, _pwd, (h, p) = db_svc._get_creds(inst)
check("落点 host/port == instance 配置", (h, p) == (TARGET_HOST, CONFIG_PORT),
      "got=(%s,%s) expect=(%s,%s)" % (h, p, TARGET_HOST, CONFIG_PORT))
detected = db_svc._detect_actual_mysql_port(TARGET_HOST, CONFIG_PORT, _user, _pwd)
print("    @@port 探测值 = %s  (旧代码会把它当成连接端口 -> 这就是 bug 根因)" % detected)
check("探测到的 @@port 确实 != 配置端口", detected != CONFIG_PORT,
      "@@port=%s vs 配置=%s" % (detected, CONFIG_PORT))

# ---------- V3 配置端口的落点 = master ----------
print("\n--- V3 配置端口(%s) 落点身份 ---" % CONFIG_PORT)
id_master = db_svc.detect_target_identity(inst)
print("    " + json.dumps(id_master, ensure_ascii=False))
check("探测成功", id_master.get("ok") is True, str(id_master.get("error")))
check("落点 read_only == 0 (可写)", id_master.get("read_only") is False)
check("落点不是副本", id_master.get("is_replica") is False)
check("落点 super_read_only != 1", id_master.get("super_read_only") is not True)

# ---------- V4 @@port 的落点 = 只读 replica（旧代码的落点） ----------
print("\n--- V4 @@port(%s) 落点身份 —— 旧代码会连到这里 ---" % REPLICA_PORT)
id_replica = db_svc.detect_target_identity(PortShim(inst, REPLICA_PORT))
print("    " + json.dumps(id_replica, ensure_ascii=False))
check("探测成功", id_replica.get("ok") is True, str(id_replica.get("error")))
check("落点 read_only == 1 (只读)", id_replica.get("read_only") is True)
check("落点是副本 (有复制关系)", id_replica.get("is_replica") is True)
check("落点与 master 不是同一台", id_replica.get("server_uuid") != id_master.get("server_uuid"),
      "master=%s replica=%s" % (id_master.get("server_uuid"), id_replica.get("server_uuid")))

# ---------- V5 预检第 6 关 ----------
print("\n--- V5 预检第 6 关 target_readonly ---")
rep_master = run_all_prechecks(
    workflow=None, instance=inst, db_name=DB_NAME,
    table_name=TABLE, alter_sql=ALTER_SQL,
)
print("    master 落点 : passed=%s | %s" % (rep_master["passed"], rep_master["summary"]))
for c in rep_master["checks"]:
    print("        %-26s %s" % (c["name"], "PASS" if c["passed"] else "FAIL"))
check("master 落点预检全过", rep_master["passed"] is True, rep_master["summary"])
check("关卡数 == 6 (summary 动态化)", len(rep_master["checks"]) == 6,
      "got=%d" % len(rep_master["checks"]))
ro_master = [c for c in rep_master["checks"] if c["name"] == "target_readonly"]
check("master 落点 target_readonly PASS", bool(ro_master) and ro_master[0]["passed"])

rep_replica = run_all_prechecks(
    workflow=None, instance=PortShim(inst, REPLICA_PORT), db_name=DB_NAME,
    table_name=TABLE, alter_sql=ALTER_SQL,
)
print("    replica 落点: passed=%s | %s" % (rep_replica["passed"], rep_replica["summary"]))
for c in rep_replica["checks"]:
    print("        %-26s %s" % (c["name"], "PASS" if c["passed"] else "FAIL"))
ro_replica = [c for c in rep_replica["checks"] if c["name"] == "target_readonly"]
check("replica 落点 target_readonly FAIL", bool(ro_replica) and not ro_replica[0]["passed"])
if ro_replica:
    msg = ro_replica[0].get("message", "")
    print("    拦截消息: %s" % msg)
    check("消息含「只读副本」", "只读副本" in msg)
    check("消息含「master」", "master" in msg)
    check("消息含落点 hostname", (id_replica.get("hostname") or "") in msg,
          "hostname=%s" % id_replica.get("hostname"))

# ---------- V6 summary 动态化 ----------
print("\n--- V6 summary 动态化 ---")
check("master summary 含 '6/6'", "6/6" in rep_master["summary"], rep_master["summary"])
check("replica summary 含 '(1/6 失败)'", "1/6" in rep_replica["summary"], rep_replica["summary"])

print("")
print("=" * 72)
if FAILED:
    print("VERIFY_ALL_FAIL  失败项: %s" % ", ".join(FAILED))
else:
    print("VERIFY_ALL_PASS")
print("=" * 72)
