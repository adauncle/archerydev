# -*- coding: utf-8 -*-
"""DBA-bug 57 —— 110 prod 发布后只读验证（不建表 / 不写库 / 不执行任何 DDL）。

跑法: cd /dbdata/archery_v114_c9236a0 && \
      PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell < /tmp/_b57_verify_110.py

验证 5 件事:
  V1  新代码已加载 (_collect_replica_channels / 新字段 / 新判据)
  V2  实例 5 (172.20.2.9:6446, InnoDB Cluster 写入端口) 落点 = 可写 + 残留复制配置  ★ 核心
  V3  第 6 关对该落点 PASS, 消息含「按实例配置执行」, **不含**「只读副本」 ★ wf#5081 的现场
  V4  真只读副本 (实例 32, 172.20.2.20:6447) 仍然 FAIL 且消息含「只读副本」
  V5  回归: master (实例 31, 172.20.2.20:6446) 预检 6/6 通过 (summary 动态化没坏)

输出末行打印 VERIFY_ALL_PASS 表示全过。
"""
import inspect
import json

from sql.models import Instance
from sql.extensions.ddl_gh_ost.services import db as db_svc
from sql.extensions.ddl_gh_ost.services import precheck as pre_svc
from sql.extensions.ddl_gh_ost.services.precheck import run_all_prechecks

FAILED = []

# 生产实例（110 prod）
CLUSTER_HOST = "172.20.2.9"      # 实例 5: InnoDB Cluster VIP 写入端口 6446
LOGI_HOST = "172.20.2.20"        # 实例 31 = master(6446) / 实例 32 = 只读副本(6447)

DB_NAME = "hly_platform"
TABLE = "waybill_union_carrier"
ALTER_SQL = "ALTER TABLE waybill_union_carrier ADD INDEX idx_project_id (project_id)"


def check(label, cond, detail=""):
    mark = "OK  " if cond else "FAIL"
    print("  [%s] %s%s" % (mark, label, ("  ->  " + detail) if detail else ""))
    if not cond:
        FAILED.append(label)
    return cond


def pick(host, port):
    for i in Instance.objects.filter(host=host):
        print("    候选实例: id=%s name=%s host=%s port=%s type=%s"
              % (i.id, i.instance_name, i.host, i.port, i.type))
        if int(i.port) == int(port):
            return i
    return None


print("=" * 72)
print("DBA-bug 57 —— 110 prod 发布后只读验证")
print("=" * 72)

# ---------- V1 新代码已加载 ----------
print("\n--- V1 新代码已加载 ---")
check("db._collect_replica_channels 存在", hasattr(db_svc, "_collect_replica_channels"))
src_db = inspect.getsource(db_svc.detect_target_identity)
check("detect_target_identity 采集 stale_replica_config", "stale_replica_config" in src_db)
check("detect_target_identity 用 fetchall 遍历通道",
      "fetchall" in inspect.getsource(db_svc._collect_replica_channels))
src_pre = inspect.getsource(pre_svc.check_target_readonly)
check("第 6 关判据用 replicating", "replicating" in src_pre)
check("第 6 关不再用 is_replica 拦截",
      "read_only or super_read_only or is_replica" not in src_pre)

# ---------- V2 实例 5 落点身份 ----------
print("\n--- V2 实例 5 (%s:6446, InnoDB Cluster 写入端口) 落点身份 ---" % CLUSTER_HOST)
inst5 = pick(CLUSTER_HOST, 6446)
if inst5 is None:
    check("找到实例 5", False, "host=%s port=6446 没找到" % CLUSTER_HOST)
    print("VERIFY_ALL_FAIL")
    raise SystemExit(1)
print("    锁定实例: id=%s name=%s" % (inst5.id, inst5.instance_name))
id5 = db_svc.detect_target_identity(inst5)
print("    " + json.dumps(id5, ensure_ascii=False))
check("探测成功", id5.get("ok") is True, str(id5.get("error")))
check("落点 read_only == 0 (可写)", id5.get("read_only") is False)
check("落点 super_read_only != 1", id5.get("super_read_only") is not True)
check("落点配了复制通道 (is_replica)", id5.get("is_replica") is True)
check("复制线程没在跑 (replicating == False)", id5.get("replicating") is False)
check("识别为残留复制配置 (stale_replica_config)", id5.get("stale_replica_config") is True)

# ---------- V3 第 6 关: wf#5081 的落点必须放行 ----------
print("\n--- V3 第 6 关 target_readonly 对实例 5 ---")
res5 = pre_svc.check_target_readonly(inst5, inst5.db_name)
print("    passed = %s" % res5["passed"])
print("    message = %s" % res5.get("message"))
check("写入节点放行 (passed)", res5["passed"] is True)
check("消息含「按实例配置执行」", "按实例配置执行" in res5.get("message", ""))
check("消息**不含**「只读副本」", "只读副本" not in res5.get("message", ""))
check("消息含残留复制配置提示", "残留复制配置" in res5.get("message", ""))

# ---------- V4 真只读副本仍然拦 ----------
print("\n--- V4 真只读副本 (%s:6447) 仍然拦 ---" % LOGI_HOST)
inst32 = pick(LOGI_HOST, 6447)
if inst32 is None:
    check("找到实例 32", False, "host=%s port=6447 没找到" % LOGI_HOST)
else:
    id32 = db_svc.detect_target_identity(inst32)
    print("    " + json.dumps(id32, ensure_ascii=False))
    check("落点 read_only == 1", id32.get("read_only") is True)
    check("复制线程在跑 (replicating)", id32.get("replicating") is True)
    res32 = pre_svc.check_target_readonly(inst32, inst32.db_name)
    print("    passed = %s" % res32["passed"])
    print("    message = %s" % res32.get("message"))
    check("只读副本被拦 (FAIL)", res32["passed"] is False)
    check("消息含「只读副本」", "只读副本" in res32.get("message", ""))
    check("消息含「master」", "master" in res32.get("message", ""))

# ---------- V5 回归: master 预检 6/6 ----------
print("\n--- V5 回归: master (%s:6446) 预检 ---" % LOGI_HOST)
inst31 = pick(LOGI_HOST, 6446)
if inst31 is None:
    check("找到实例 31", False)
else:
    rep = run_all_prechecks(
        workflow=None, instance=inst31, db_name=DB_NAME,
        table_name=TABLE, alter_sql=ALTER_SQL,
    )
    print("    passed=%s | %s" % (rep["passed"], rep["summary"]))
    for c in rep["checks"]:
        print("        %-26s %s" % (c["name"], "PASS" if c["passed"] else "FAIL"))
    check("master 预检全过", rep["passed"] is True, rep["summary"])
    check("关卡数 == 6", len(rep["checks"]) == 6, "got=%d" % len(rep["checks"]))
    check("summary 含 '6/6'", "6/6" in rep["summary"], rep["summary"])

print("")
print("=" * 72)
if FAILED:
    print("VERIFY_ALL_FAIL  失败项: %s" % ", ".join(FAILED))
else:
    print("VERIFY_ALL_PASS")
print("=" * 72)
