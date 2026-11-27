# -*- coding: utf-8 -*-
"""134 dev —— varchar()/char() 统一转 varchar(65533) 端到端真跑演练。

跑法 (134 dev):
    cd /opt/archery/prod && cat /tmp/_phase4_drill_134dev.py \
        | PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell

真跑内容 (全部走平台**真实**代码路径 + **真实** Doris):
  S1  Doris 能力验证: 真实 ALTER TABLE ... ADD COLUMN c VARCHAR(65533) -> 成功
  S2  A/B 对照: 同一份源工单 SQL, 「改前」与「改后」各跑一遍
      改前 -> 镜像工单 SQL 是 varchar(64)  -> 真执行到 Doris -> 列类型 varchar(64)
      改后 -> 镜像工单 SQL 是 varchar(65533) -> 真执行到 Doris -> 列类型 varchar(65533)
      ⇒ 因果可证 (不是「看起来对」, 是 Doris 里真建成了这个类型)
  S3  MySQL 路线零影响: MySQL->MySQL 库对, 镜像工单 SQL 保持 varchar(64)
  S4  清理: 演练表 / 演练库对 / 工单 / history 全删, 断言回到基线

不删任何**业务**库表 —— 只删本次演练自己建的 `ods_p4drill_t1_df`。
"""
import json
import os
import re

import pymysql
from django.utils import timezone

from common.utils.const import WorkflowStatus, WorkflowType
from sql.models import (
    Instance, ResourceGroup, Users, SqlWorkflow, SqlWorkflowContent, WorkflowAudit,
)
from sql.extensions.ddl_sync.models import (
    DdlSyncPair, DdlSyncTable, DdlSyncHistory, DdlSyncAuditLog,
)
from sql.extensions.ddl_sync.services import compute_diff as CD
from sql.extensions.ddl_sync.services import sync_trigger as ST

TAG = "phase4-drill"
DRILL_PAIR = "drill_%s" % TAG
MYSQL_PAIR = "drill_%s_mysql" % TAG
DRILL_TABLE = "ods_p4drill_t1_df"
DRILL_PREFIX = "p4drill"
DRILL_SRC_TABLE = "t1"

p = print
FAILED = []
CHECKS = []


def check(label, ok, extra=""):
    CHECKS.append((label, ok))
    p("  %s  %s%s" % ("PASS" if ok else "FAIL", label, (" — " + extra) if extra else ""))
    if not ok:
        FAILED.append(label)
    return ok


def doris_conn():
    inst = Instance.objects.filter(db_type="doris").order_by("id").first()
    creds = inst.get_username_password()
    return inst, pymysql.connect(
        host=inst.host, port=inst.port, user=creds[0], password=creds[1],
        db="ods", charset="utf8mb4",
    )


def doris_exec(conn, sql):
    cur = conn.cursor()
    cur.execute(sql)
    try:
        return cur.fetchall()
    finally:
        cur.close()


def doris_desc(conn, table):
    rows = doris_exec(conn, "DESC `ods`.`%s`" % table)
    return {r[0]: r[1] for r in rows}


p("=" * 78)
p("Phase 4 —— varchar()/char() 统一转 varchar(65533) (134 dev 端到端真跑)")
p("=" * 78)

doris_inst, conn = doris_conn()
p("")
p("[S0] 环境与基线")
p("  Doris 实例 id=%s %s %s:%s  库=ods" % (
    doris_inst.id, doris_inst.instance_name, doris_inst.host, doris_inst.port))
try:
    ver = doris_exec(conn, "SELECT VERSION()")[0][0]
    p("  Doris 版本: %s" % ver)
except Exception as exc:
    p("  !! 连不上 Doris: %s" % exc)
    import sys
    sys.exit(2)

BASE = {
    "wf": SqlWorkflow.objects.count(),
    "mirror": SqlWorkflow.objects.filter(workflow_name__contains="[镜像]").count(),
    "hist": DdlSyncHistory.objects.count(),
    "pair": DdlSyncPair.objects.count(),
    "tbl": DdlSyncTable.objects.count(),
}
p("  基线: 工单 %d / 镜像 %d / history %d / 库对 %d / 清单行 %d" % (
    BASE["wf"], BASE["mirror"], BASE["hist"], BASE["pair"], BASE["tbl"]))

# ---------- 源库 (dev 上有 hly_accesscard 的那个 MySQL 实例) ----------
src_inst = None
for inst in Instance.objects.filter(db_type="mysql").order_by("id"):
    for db in ("hly_accesscard", "archery"):
        try:
            ts = CD._fetch_tables(inst, db)
        except Exception:
            ts = []
        if len(ts) >= 1:
            src_inst, src_db = inst, db
            break
    if src_inst:
        break
if not src_inst:
    p("  !! 找不到可用源库, 终止")
    import sys
    sys.exit(2)
p("  源: MySQL 实例 id=%s %s / 库 %s" % (src_inst.id, src_inst.instance_name, src_db))

su = Users.objects.filter(is_superuser=True).first() or Users.objects.first()
grp, _ = ResourceGroup.objects.get_or_create(
    group_name="drill group %s" % TAG, defaults=dict(group_parent_id=0))

# ---------- 清上次残留 ----------
for nm in (DRILL_PAIR, MYSQL_PAIR):
    for old in DdlSyncPair.objects.filter(name=nm):
        DdlSyncAuditLog.objects.filter(pair=old).delete()
        DdlSyncTable.objects.filter(pair=old).delete()
        old.delete()

# ★ 隔离: dev 上已存在的库对 (accesscard 库对 134 dev 演练) 源实例也是 id=2,
#   S3 的 MySQL 路线源工单会**同时**命中它 -> 多产一个镜像工单, 取工单时取错。
#   办法: 演练期间把它禁用, 收尾原样恢复。
PRE_DISABLED = []
for pr in DdlSyncPair.objects.filter(source_db=src_db, enabled=True):
    PRE_DISABLED.append((pr.id, pr.enabled))
    pr.enabled = False
    pr.save(update_fields=["enabled"])
    p("  隔离: 库对 id=%s (%s) 临时禁用" % (pr.id, pr.name))
p("")

# ================================================================
# S1 Doris 能力验证: 真的接受 varchar(65533)
# ================================================================
p("[S1] Doris 真跑: 建演练表 + ADD COLUMN VARCHAR(65533)")
# 用现有 ods 表的建表语句当模板 (保证模型/属性跟这台 Doris 对得上)
template = None
for t in ("ods_accard_accesscard_account_di", "ods_accard_accesscard_groupuser_df"):
    try:
        rows = doris_exec(conn, "SHOW CREATE TABLE `ods`.`%s`" % t)
    except Exception:
        rows = []
    if rows:
        template = rows[0][1]
        break
if not template:
    p("  !! 拿不到建表模板, 终止")
    import sys
    sys.exit(2)
p("  建表模板: %s" % template.replace("\n", " ")[:160])
# SHOW CREATE TABLE 返回的表名**不带库名前缀** (当前连接库就是 ods),
# 所以不能按固定字符串替换 -> 用正则把 CREATE TABLE 后的表名整段换掉
create_sql = re.sub(
    r"CREATE\s+TABLE\s+`?[^`\s.]+`?",
    "CREATE TABLE `ods`.`%s`" % DRILL_TABLE,
    template,
    count=1,
    flags=re.IGNORECASE,
)
try:
    doris_exec(conn, "DROP TABLE IF EXISTS `ods`.`%s`" % DRILL_TABLE)
    doris_exec(conn, create_sql)
    p("  演练表 %s 建好 (拿现网 ods 表的建表语句当模板)" % DRILL_TABLE)
except Exception as exc:
    p("  !! 建演练表失败: %s" % exc)
    p("     实际执行的建表语句: %s" % create_sql.replace("\n", " ")[:300])
    import sys
    sys.exit(2)

try:
    doris_exec(conn, "ALTER TABLE `ods`.`%s` ADD COLUMN `c_direct` VARCHAR(65533) NULL COMMENT 'direct'" % DRILL_TABLE)
    cols = doris_desc(conn, DRILL_TABLE)
    check("S1 Doris 真接受 ADD COLUMN VARCHAR(65533)", "c_direct" in cols,
          "列定义 %s" % cols.get("c_direct"))
    check("S1 列类型就是 varchar(65533)",
          cols.get("c_direct", "").lower().startswith("varchar(65533)"),
          "实际 %s" % cols.get("c_direct"))
except Exception as exc:
    check("S1 Doris 真接受 ADD COLUMN VARCHAR(65533)", False, "异常: %s" % exc)

# ================================================================
# S2 A/B 对照: 同一份源工单, 改前 vs 改后, 且**真的执行到 Doris**
# ================================================================
p("")
p("[S2] A/B 对照: 改前 vs 改后, 镜像工单 SQL 真执行到 Doris")

doris_pair = DdlSyncPair.objects.create(
    name=DRILL_PAIR,
    source_instance=src_inst, source_db=src_db,
    target_instance=doris_inst, target_db="ods",
    target_group=grp, target_group_name=grp.group_name,
    sync_mode="blacklist", enabled=True, created_by=su,
    target_table_prefix=DRILL_PREFIX, target_table_suffixes="df,di",
)
DdlSyncTable.objects.create(pair=doris_pair, table_name=DRILL_SRC_TABLE, sync_type="whitelist")
p("  Doris 演练库对 id=%s (prefix=%s, 白名单=%s)" % (
    doris_pair.id, DRILL_PREFIX, DRILL_SRC_TABLE))

DRILL_SQL = (
    "ALTER TABLE `%s` ADD COLUMN `c_widen` VARCHAR(64) NULL COMMENT 'phase4 drill';" % DRILL_SRC_TABLE
)


def make_source_workflow(sql, name, instance=None, db=None):
    wf = SqlWorkflow.objects.create(
        workflow_name=name,
        group_id=grp.group_id, group_name=grp.group_name,
        engineer=su.username, engineer_display="drill",
        audit_auth_groups="", status="workflow_manreviewing",
        syntax_type=1, is_backup=0,
        instance=instance or src_inst, db_name=db or src_db,
    )
    SqlWorkflowContent.objects.create(workflow=wf, sql_content=sql, review_content="[]")
    WorkflowAudit.objects.create(
        group_id=grp.group_id, group_name=grp.group_name,
        workflow_id=wf.id, workflow_type=WorkflowType.SQL_REVIEW,
        workflow_title=name, workflow_remark="drill",
        audit_auth_groups=str(grp.group_id), current_audit=str(grp.group_id),
        next_audit="", current_status=WorkflowStatus.PASSED,
        create_user=su.username, create_time=timezone.now(), sys_time=timezone.now(),
    )
    return wf


def trigger(wf):
    wf.status = "workflow_review_pass"
    wf.save()
    return wf


def mirror_sql_of(tag):
    mws = list(SqlWorkflow.objects.filter(workflow_name__contains="[镜像] " + tag))
    if not mws:
        return ""
    try:
        return mws[0].sqlworkflowcontent.sql_content or ""
    except SqlWorkflowContent.DoesNotExist:
        return ""


# --- A: 改前 (把放大函数摘掉) ---
ORIG_WIDEN = ST._widen_varchar_to_doris_max
ST._widen_varchar_to_doris_max = lambda part: (part, "")
try:
    wf_a = make_source_workflow(DRILL_SQL, "[%s-A-改前]" % TAG)
    trigger(wf_a)
finally:
    ST._widen_varchar_to_doris_max = ORIG_WIDEN
sql_a = mirror_sql_of("[%s-A-改前]" % TAG)
p("  [改前] 镜像工单 SQL: %s" % sql_a.replace("\n", " ")[:150])
check("S2 改前: 镜像 SQL 保持 varchar(64)", "VARCHAR(64)" in sql_a and "65533" not in sql_a,
      sql_a.replace("\n", " ")[:120])

# --- B: 改后 ---
wf_b = make_source_workflow(DRILL_SQL, "[%s-B-改后]" % TAG)
trigger(wf_b)
sql_b = mirror_sql_of("[%s-B-改后]" % TAG)
p("  [改后] 镜像工单 SQL: %s" % sql_b.replace("\n", " ")[:150])
check("S2 改后: 镜像 SQL 是 varchar(65533)", "VARCHAR(65533)" in sql_b and "VARCHAR(64)" not in sql_b,
      sql_b.replace("\n", " ")[:120])

# --- 真的执行到 Doris ---
if sql_a:
    try:
        doris_exec(conn, sql_a)
        cols = doris_desc(conn, DRILL_TABLE)
        check("S2 改前的 SQL 真执行后, 列类型 = varchar(64)",
              cols.get("c_widen", "").lower().startswith("varchar(64)"),
              "实际 %s" % cols.get("c_widen"))
    except Exception as exc:
        check("S2 改前的 SQL 真执行后, 列类型 = varchar(64)", False, "异常: %s" % exc)

if sql_b:
    try:
        # 改后这条是同名列, 先把改前那条列删掉再执行, 否则 Doris 报「列已存在」
        try:
            doris_exec(conn, "ALTER TABLE `ods`.`%s` DROP COLUMN `c_widen`" % DRILL_TABLE)
        except Exception:
            pass
        doris_exec(conn, sql_b)
        cols = doris_desc(conn, DRILL_TABLE)
        check("S2 改后的 SQL 真执行后, 列类型 = varchar(65533)",
              cols.get("c_widen", "").lower().startswith("varchar(65533)"),
              "实际 %s" % cols.get("c_widen"))
    except Exception as exc:
        check("S2 改后的 SQL 真执行后, 列类型 = varchar(65533)", False, "异常: %s" % exc)

# --- char 也一样 ---
CHAR_SQL = (
    "ALTER TABLE `%s` ADD COLUMN `c_char` CHAR(10) NULL COMMENT 'phase4 char';" % DRILL_SRC_TABLE
)
wf_c = make_source_workflow(CHAR_SQL, "[%s-C-char]" % TAG)
trigger(wf_c)
sql_c = mirror_sql_of("[%s-C-char]" % TAG)
p("  [char] 镜像工单 SQL: %s" % sql_c.replace("\n", " ")[:150])
check("S2 char 列: 镜像 SQL 转成 varchar(65533)",
      "VARCHAR(65533)" in sql_c and "CHAR(10)" not in sql_c,
      sql_c.replace("\n", " ")[:120])
if sql_c:
    try:
        doris_exec(conn, sql_c)
        cols = doris_desc(conn, DRILL_TABLE)
        check("S2 char 列真执行到 Doris, 列类型 = varchar(65533)",
              cols.get("c_char", "").lower().startswith("varchar(65533)"),
              "实际 %s" % cols.get("c_char"))
    except Exception as exc:
        check("S2 char 列真执行到 Doris, 列类型 = varchar(65533)", False, "异常: %s" % exc)

# --- 非 varchar/char 类型不受影响 ---
OTHER_SQL = (
    "ALTER TABLE `%s` ADD COLUMN `c_int` INT NOT NULL DEFAULT 0 COMMENT 'int col';" % DRILL_SRC_TABLE
)
wf_d = make_source_workflow(OTHER_SQL, "[%s-D-int]" % TAG)
trigger(wf_d)
sql_d = mirror_sql_of("[%s-D-int]" % TAG)
check("S2 INT 列: 镜像 SQL 原样 (不被放大)", "INT NOT NULL DEFAULT 0" in sql_d and "65533" not in sql_d,
      sql_d.replace("\n", " ")[:120])

# ================================================================
# S3 MySQL 路线零影响
# ================================================================
p("")
p("[S3] MySQL->MySQL 路线零影响")
# ★ 用**另一个** MySQL 实例 (跟 Doris 演练库对错开), 否则同一份源工单会同时命中
#   Doris 库对和 MySQL 库对 -> 产出两个同名镜像工单, 取 SQL 时会取错。
mysql_src_inst = None
for inst in Instance.objects.filter(db_type="mysql").order_by("id"):
    if inst.id == src_inst.id:
        continue
    try:
        ts = CD._fetch_tables(inst, src_db)
    except Exception:
        ts = []
    if ts:
        mysql_src_inst = inst
        REAL_TBL = sorted(ts)[0]
        break
if not mysql_src_inst:
    check("S3 找不到第二个 MySQL 实例做 MySQL 路线对照", False)
    REAL_TBL = DRILL_SRC_TABLE
else:
    p("  MySQL 路线用实例 id=%s %s / 库 %s / 真实表 %s" % (
        mysql_src_inst.id, mysql_src_inst.instance_name, src_db, REAL_TBL))

    # MySQL 目标库: 优先用历史库路线的老 target (hly_accesscard_history), 没有就自指
    mysql_target_db = "hly_accesscard_history"
    try:
        CD._fetch_tables(mysql_src_inst, mysql_target_db)
    except Exception:
        mysql_target_db = src_db

    mysql_pair = DdlSyncPair.objects.create(
        name=MYSQL_PAIR,
        source_instance=mysql_src_inst, source_db=src_db,
        target_instance=mysql_src_inst, target_db=mysql_target_db,
        target_group=grp, target_group_name=grp.group_name,
        sync_mode="blacklist", enabled=True, created_by=su,
    )
    DdlSyncTable.objects.create(pair=mysql_pair, table_name=REAL_TBL, sync_type="whitelist")
    MYSQL_SQL = (
        "ALTER TABLE `%s` ADD COLUMN `c_widen` VARCHAR(64) NULL COMMENT 'phase4 drill';" % REAL_TBL
    )
    wf_e = make_source_workflow(
        MYSQL_SQL, "[%s-E-mysql]" % TAG, instance=mysql_src_inst, db=src_db)
    trigger(wf_e)
    sql_e = mirror_sql_of("[%s-E-mysql]" % TAG)
    p("  [MySQL] 镜像工单 SQL: %s" % sql_e.replace("\n", " ")[:150])
    check("S3 MySQL 路线: 镜像 SQL 保持 varchar(64) (不许变 65533)",
          "VARCHAR(64)" in sql_e and "65533" not in sql_e,
          sql_e.replace("\n", " ")[:120])
    check("S3 MySQL 路线: 表名也没做 Doris 映射",
          ("`%s`" % REAL_TBL) in sql_e and "ods_p4drill" not in sql_e,
          sql_e.replace("\n", " ")[:120])

# ================================================================
# S4 清理
# ================================================================
p("")
p("[S4] 清理演练产物")
drill_wf_ids = list(SqlWorkflow.objects.filter(workflow_name__contains=TAG).values_list("id", flat=True))
DdlSyncHistory.objects.filter(source_workflow_id__in=drill_wf_ids).delete()
WorkflowAudit.objects.filter(workflow_id__in=drill_wf_ids).delete()
SqlWorkflowContent.objects.filter(workflow_id__in=drill_wf_ids).delete()
SqlWorkflow.objects.filter(id__in=drill_wf_ids).delete()
p("  删: 演练工单 %d 条 (含镜像工单)" % len(drill_wf_ids))

for pr in DdlSyncPair.objects.filter(name__in=(DRILL_PAIR, MYSQL_PAIR)):
    DdlSyncAuditLog.objects.filter(pair=pr).delete()
    DdlSyncTable.objects.filter(pair=pr).delete()
    pr.delete()
p("  删: 2 个演练库对 + 清单行")

grp_name = "drill group %s" % TAG
g = ResourceGroup.objects.filter(group_name=grp_name).first()
if g:
    g.users_set.clear()
    g.delete()
    p("  删: 演练组 %s" % grp_name)

# 恢复演练期间临时禁用的既有库对
for pid, old_enabled in PRE_DISABLED:
    pr = DdlSyncPair.objects.filter(id=pid).first()
    if pr:
        pr.enabled = old_enabled
        pr.save(update_fields=["enabled"])
        p("  恢复: 库对 id=%s enabled=%s" % (pid, old_enabled))

try:
    doris_exec(conn, "DROP TABLE IF EXISTS `ods`.`%s`" % DRILL_TABLE)
    p("  删: Doris 演练表 %s (只删本次自建的这一张)" % DRILL_TABLE)
except Exception as exc:
    p("  !! 删演练表失败: %s" % exc)
try:
    conn.close()
except Exception:
    pass

p("")
p("[S4] 清理后基线对比")
now = {
    "wf": SqlWorkflow.objects.count(),
    "mirror": SqlWorkflow.objects.filter(workflow_name__contains="[镜像]").count(),
    "hist": DdlSyncHistory.objects.count(),
    "pair": DdlSyncPair.objects.count(),
    "tbl": DdlSyncTable.objects.count(),
}
for k in BASE:
    check("S4 %s 回到基线" % k, now[k] == BASE[k], "%d vs 基线 %d" % (now[k], BASE[k]))

# Doris 演练表是否真删了
try:
    _, c2 = doris_conn()
    # 注意: SQL 里的 '%s' 会跟 python 的 % 格式化打架 -> 不用 % 格式化, 直接拼
    rows = doris_exec(c2, "SHOW TABLES LIKE '" + DRILL_TABLE + "'")
    check("S4 Doris 演练表已删除", not rows, "残留 %s" % (rows,))
    c2.close()
except Exception as exc:
    check("S4 Doris 演练表已删除", False, "异常: %s" % exc)

p("")
p("=" * 78)
p("Phase 4 演练汇总: 通过 %d / 共 %d" % (
    sum(1 for _, ok in CHECKS if ok), len(CHECKS)))
if FAILED:
    p("失败项:")
    for f in FAILED:
        p("  - %s" % f)
p("=" * 78)
print("__PHASE4_DRILL__ pass=%d fail=%d" % (
    sum(1 for _, ok in CHECKS if ok), len(FAILED)))
if FAILED:
    import sys
    sys.exit(1)
