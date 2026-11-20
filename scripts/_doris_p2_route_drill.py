# -*- coding: utf-8 -*-
"""Phase 1' —— 双路线演练: 同一个业务库同时挂 MySQL 历史库路线 + Doris ODS 路线

用法 (134 dev):
    cd /opt/archery/prod && cat /tmp/_doris_p2_route_drill.py | \
      PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell

## 演练目标
证明「两条路线并行」这件事:
  1. 同一个 (业务库实例, 业务库名) 可以挂两个库对, **现有库对一行不动**
  2. 一个源工单 -> 两条路线各产出一个镜像工单
  3. 两条路线的语句范围不串味:
     - MySQL 历史库路线: 只收 ALTER (老路径), DELETE 不进
     - Doris ODS 路线: 只收 ADD COLUMN / DELETE, DROP COLUMN skipped
  4. 两条镜像工单都真跑成功 (用平台自己的 DorisEngine/MysqlEngine execute_workflow)

## 边界 (红线)
- **现有库对 id=1 (MySQL 历史库路线) 的配置一行不动** —— 只新增一条独立 Doris 库对
- 不碰 110 prod
- Archery 元库全程 savepoint_rollback, 演练工单/库对/历史不留残留
- 外部靶库 (134 dev MySQL history / 本地 Doris) 的演练产物在收尾清理
"""
import json
import os
import sys
import time

sys.path.insert(0, os.getcwd())
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "archery.settings")
import django

django.setup()

from unittest.mock import MagicMock, patch
from django.db import transaction

from sql.models import SqlWorkflow, SqlWorkflowContent, Instance, ResourceGroup, Users
from sql.engines import get_engine
from sql.extensions.ddl_sync.models import DdlSyncPair, DdlSyncTable, DdlSyncHistory
from common.utils.const import WorkflowStatus
import pymysql

TAG = os.environ.get("DRILL_TAG", "route")
CHECKS = []
SRC_INST_ID = 2
DORIS_INST_ID = 13
DORIS_DB = "ods"
TGT_GU = "ods_accard_accesscard_groupuser_df"
PROBE_COL = "mt_probe_col"
SRC_DB = "hly_accesscard"
HIST_DB = "hly_accesscard_history"
SRC_TABLE = "accesscard_groupuser"


def p(s=""):
    print(s)


def check(name, ok, msg):
    CHECKS.append((name, bool(ok), msg))
    p("  [%s] %-26s %s" % ("PASS" if ok else "FAIL", name, msg))


# ============================================================
# Doris / MySQL 连接helper
# ============================================================
def mysql_conn(db):
    inst = Instance.objects.get(pk=SRC_INST_ID)
    u, pw = inst.get_username_password()
    return pymysql.connect(
        host=inst.host, port=inst.port, user=u, password=pw,
        database=db, connect_timeout=8, autocommit=True, charset="utf8mb4",
    )


def doris_conn():
    inst = Instance.objects.get(pk=DORIS_INST_ID)
    u, pw = inst.get_username_password()
    return pymysql.connect(
        host=inst.host, port=inst.port, user=u, password=pw,
        database=DORIS_DB, connect_timeout=8, autocommit=True, charset="utf8mb4",
    )


def mysql_cols(db, table):
    conn = mysql_conn(db)
    try:
        with conn.cursor() as cur:
            cur.execute("SHOW COLUMNS FROM `%s`" % table)
            return [r[0] for r in cur.fetchall()]
    finally:
        conn.close()


def mysql_rows(db, table):
    conn = mysql_conn(db)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM `%s`" % table)
            return cur.fetchone()[0]
    finally:
        conn.close()


def mysql_exec(sql):
    conn = mysql_conn(HIST_DB)
    try:
        with conn.cursor() as cur:
            cur.execute(sql)
    finally:
        conn.close()


def doris_cols(table):
    conn = doris_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("DESC `%s`.`%s`" % (DORIS_DB, table))
            return [r[0] for r in cur.fetchall()]
    finally:
        conn.close()


def doris_rows(table):
    conn = doris_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM `%s`.`%s`" % (DORIS_DB, table))
            return cur.fetchone()[0]
    finally:
        conn.close()


def doris_exec(sql):
    conn = doris_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(sql)
    finally:
        conn.close()


# ============================================================
# S0 快照
# ============================================================
p("=" * 78)
p("双路线演练 —— 轮次 TAG=%s" % TAG)
p("=" * 78)

mysql_pair = DdlSyncPair.objects.get(pk=1)
SNAPSHOT = {
    "id": mysql_pair.id,
    "name": mysql_pair.name,
    "source_instance_id": mysql_pair.source_instance_id,
    "source_db": mysql_pair.source_db,
    "target_instance_id": mysql_pair.target_instance_id,
    "target_db": mysql_pair.target_db,
    "sync_mode": mysql_pair.sync_mode,
    "enabled": mysql_pair.enabled,
    "target_group_id": mysql_pair.target_group_id,
    "table_count": mysql_pair.tables.count(),
    "history_count": mysql_pair.history.count(),
}
p()
p("[S0] 现有库对 id=1 快照 (本次演练**不得改动**)")
for k, v in SNAPSHOT.items():
    p("     %-20s = %s" % (k, v))

src_inst = Instance.objects.get(pk=SRC_INST_ID)
doris_inst = Instance.objects.get(pk=DORIS_INST_ID)
doris_group = ResourceGroup.objects.get(pk=13)   # prod bigdata 上线 (含 Doris 实例)
user = Users.objects.filter(username="archery").first() or Users.objects.first()
group = mysql_pair.target_group

# ============================================================
# S1 靶子准备
# ============================================================
p()
p("[S1] 靶子准备")
doris_exec("DROP TABLE IF EXISTS `%s`.`%s`" % (DORIS_DB, TGT_GU))
doris_exec(
    "CREATE TABLE `%s`.`%s` ("
    "`id` bigint NOT NULL, `group_id` bigint NOT NULL, `user_id` bigint NOT NULL"
    ") ENGINE=OLAP UNIQUE KEY(`id`) DISTRIBUTED BY HASH(`id`) BUCKETS 3 "
    "PROPERTIES (\"replication_num\" = \"1\")" % (DORIS_DB, TGT_GU)
)
for i in range(1, 6):
    doris_exec("INSERT INTO `%s`.`%s` VALUES (%d, %d, %d)" % (
        DORIS_DB, TGT_GU, i, 100 + i, 200 + i))
p("     Doris 靶表 %s 重建: 列=%s 行数=%d" % (
    TGT_GU, doris_cols(TGT_GU), doris_rows(TGT_GU)))

hist_cols_before = mysql_cols(HIST_DB, SRC_TABLE)
hist_rows_before = mysql_rows(HIST_DB, SRC_TABLE)
doris_cols_before = doris_cols(TGT_GU)
doris_rows_before = doris_rows(TGT_GU)
p("     MySQL 历史库 %s.%s 列=%s 行数=%d" % (
    HIST_DB, SRC_TABLE, hist_cols_before, hist_rows_before))
p("     Doris 靶表 %s 列=%s 行数=%d" % (
    TGT_GU, doris_cols_before, doris_rows_before))

# ============================================================
# S2 新增 Doris 路线库对 (不动现有 id=1)
# ============================================================
p()
p("[S2] 新增 Doris 路线库对 (独立一行, 不动 id=1)")


def build_pair():
    """在事务内建 Doris 路线库对 + 白名单。"""
    pair = DdlSyncPair.objects.create(
        name="doris_ods_hly_accesscard",
        source_instance=src_inst,
        source_db=SRC_DB,
        target_instance=doris_inst,
        target_db=DORIS_DB,
        target_group=doris_group,
        target_group_name=doris_group.group_name,
        sync_mode="blacklist",
        enabled=True,
        created_by=user,
        target_table_prefix="accard",
        target_table_suffixes="df,di",
    )
    DdlSyncTable.objects.create(
        pair=pair, table_name=SRC_TABLE, sync_type="whitelist")
    return pair


def make_wf(name, sql, syntax_type=1):
    wf = SqlWorkflow.objects.create(
        workflow_name="[双路线演练-%s] %s" % (TAG, name),
        group_id=group.group_id,
        group_name=group.group_name,
        engineer=user.username,
        engineer_display=user.display,
        audit_auth_groups="",
        status="workflow_manreviewing",
        syntax_type=syntax_type,
        is_backup=False,
        instance=src_inst,
        db_name=SRC_DB,
    )
    SqlWorkflowContent.objects.create(
        workflow=wf, sql_content=sql, review_content="[]", execute_result="")
    with patch.object(wf, "get_audit") as mock_get_audit:
        mock_audit = MagicMock()
        mock_audit.current_status = WorkflowStatus.PASSED
        mock_get_audit.return_value = mock_audit
        wf.status = "workflow_review_pass"
        wf.save(update_fields=["status"])
    return wf


try:
    with transaction.atomic():
        sid = transaction.savepoint()

        doris_pair = build_pair()
        p("     新建库对: id=%s name=%s" % (doris_pair.id, doris_pair.name))
        p("     源: inst=%s(%s) db=%s" % (
            mysql_pair.source_instance_id, mysql_pair.source_instance.instance_name,
            mysql_pair.source_db))
        p("     目标: inst=%s(%s) db=%s prefix=%s suffixes=%s" % (
            doris_pair.target_instance_id, doris_pair.target_instance.instance_name,
            doris_pair.target_db, doris_pair.target_table_prefix,
            doris_pair.target_table_suffixes))
        p("     审批组: %s" % doris_group.group_name)

        # --------------------------------------------------------
        # S3 WF-1: ADD COLUMN + DELETE -> 两条路线各一个镜像工单
        # --------------------------------------------------------
        p()
        p("[S3] WF-1 触发: ADD COLUMN + DELETE")
        sql1 = (
            "ALTER TABLE %s ADD COLUMN %s INT NULL;\n"
            "DELETE FROM %s WHERE id = 3;\n" % (SRC_TABLE, PROBE_COL, SRC_TABLE)
        )
        p("     源工单 SQL: %s" % sql1.replace("\n", " | ").strip())
        wf1 = make_wf("wf1", sql1)

        rows1 = list(DdlSyncHistory.objects.filter(source_workflow=wf1).order_by("id"))
        mirrors1 = {}
        for r in rows1:
            if r.target_workflow_id:
                mirrors1[r.pair_id] = r.target_workflow
        p("     history %d 条, 镜像工单 %d 个" % (len(rows1), len(mirrors1)))
        for pid, mw in mirrors1.items():
            p("       库对 %s -> 镜像工单 #%s db=%s" % (pid, mw.id, mw.db_name))
            for line in mw.sqlworkflowcontent.sql_content.splitlines():
                p("         SQL> %s" % line)

        check("two-mirrors", len(mirrors1) == 2,
              "一个源工单产出 2 个镜像工单 (实际 %d)" % len(mirrors1))
        check("mysql-route-mirror", mysql_pair.id in mirrors1,
              "MySQL 历史库路线产出镜像工单")
        check("doris-route-mirror", doris_pair.id in mirrors1,
              "Doris ODS 路线产出镜像工单")

        mysql_mirror = mirrors1.get(mysql_pair.id)
        doris_mirror = mirrors1.get(doris_pair.id)
        mysql_sql = mysql_mirror.sqlworkflowcontent.sql_content if mysql_mirror else ""
        doris_sql_txt = doris_mirror.sqlworkflowcontent.sql_content if doris_mirror else ""

        check("mysql-scope", "ALTER TABLE" in mysql_sql, "MySQL 路线含 ALTER")
        check("mysql-no-delete", "DELETE" not in mysql_sql.upper(),
              "MySQL 路线不含 DELETE (老路径只认 ALTER)")
        check("doris-scope-add", "ADD COLUMN" in doris_sql_txt, "Doris 路线含 ADD COLUMN")
        check("doris-scope-delete", "DELETE" in doris_sql_txt.upper(),
              "Doris 路线含 DELETE")
        check("doris-table-map", TGT_GU in doris_sql_txt,
              "Doris 路线表名映射到 %s" % TGT_GU)
        check("doris-no-alter-source", "ALTER TABLE `%s`" % SRC_TABLE not in doris_sql_txt,
              "Doris 路线不直接改源表名")

        # --------------------------------------------------------
        # S4 真跑两个镜像工单
        # --------------------------------------------------------
        p()
        p("[S4] 真跑两个镜像工单 (平台 engine.execute_workflow)")
        for label, mw in (("MySQL历史库", mysql_mirror), ("DorisODS", doris_mirror)):
            if mw is None:
                continue
            eng = get_engine(instance=mw.instance)
            ck = eng.execute_check(db_name=mw.db_name,
                                   sql=mw.sqlworkflowcontent.sql_content)
            check("%s-check" % label, ck.error_count == 0,
                  "%s 审核层通过 (error_count=%d)" % (label, ck.error_count))
            res = eng.execute_workflow(mw)
            err = getattr(res, "error", "") or ""
            ok = (not err) and all(x.errlevel == 0 for x in res.rows)
            check("%s-exec" % label, ok, "%s 执行成功%s" % (label, (" err=%s" % err[:100]) if err else ""))
            for x in res.rows:
                p("       exec> %-62s errlevel=%s" % ((x.sql or "")[:62], x.errlevel))

        # --------------------------------------------------------
        # S5 落地核对
        # --------------------------------------------------------
        p()
        p("[S5] 落地核对")
        hist_cols_after = mysql_cols(HIST_DB, SRC_TABLE)
        doris_cols_after = doris_cols(TGT_GU)
        doris_rows_after = doris_rows(TGT_GU)
        p("     MySQL 历史库 列 %s -> %s" % (hist_cols_before, hist_cols_after))
        p("     Doris 表 列 %s -> %s, 行数 %d -> %d" % (
            doris_cols_before, doris_cols_after, doris_rows_before, doris_rows_after))
        check("mysql-landed", PROBE_COL in hist_cols_after,
              "MySQL 历史库表新增列 %s" % PROBE_COL)
        check("doris-landed", PROBE_COL in doris_cols_after,
              "Doris 表新增列 %s" % PROBE_COL)
        check("doris-deleted", doris_rows_after == doris_rows_before - 1,
              "Doris 表 DELETE 生效 (%d -> %d)" % (doris_rows_before, doris_rows_after))
        check("mysql-not-deleted", mysql_rows(HIST_DB, SRC_TABLE) == hist_rows_before,
              "MySQL 历史库行数未变 (DELETE 没进 MySQL 路线)")

        # --------------------------------------------------------
        # S6 WF-2: DROP COLUMN -> Doris 路线 skipped, MySQL 路线照收
        # --------------------------------------------------------
        p()
        p("[S6] WF-2 触发: DROP COLUMN (边界 —— Doris 不收, MySQL 照收)")
        sql2 = "ALTER TABLE %s DROP COLUMN user_id;\n" % SRC_TABLE
        wf2 = make_wf("wf2", sql2)
        rows2 = list(DdlSyncHistory.objects.filter(source_workflow=wf2).order_by("id"))
        mirrors2 = {}
        for r in rows2:
            if r.target_workflow_id:
                mirrors2[r.pair_id] = r.target_workflow
        for r in rows2:
            p("       history: pair=%s table=%s status=%s err=%s" % (
                r.pair_id, r.table_name, r.sync_status, (r.error_message or "")[:70]))

        doris_skip = [r for r in rows2
                      if r.pair_id == doris_pair.id and r.sync_status == "skipped"]
        check("doris-drop-skipped", len(doris_skip) == 1,
              "Doris 路线 DROP COLUMN -> skipped")
        if doris_skip:
            check("doris-drop-reason", "ADD COLUMN" in doris_skip[0].error_message,
                  "原因写明只放行 ADD COLUMN")
        check("doris-drop-no-mirror", doris_pair.id not in mirrors2,
              "Doris 路线 DROP COLUMN 不生成镜像工单")
        mysql_mirror2 = mirrors2.get(mysql_pair.id)
        check("mysql-drop-kept",
              mysql_mirror2 is not None and "DROP COLUMN" in
              mysql_mirror2.sqlworkflowcontent.sql_content,
              "MySQL 路线 DROP COLUMN 照收 (老行为不变)")
        check("mysql-drop-not-executed",
              "user_id" in mysql_cols(HIST_DB, SRC_TABLE),
              "MySQL 历史库 user_id 列还在 (WF-2 只验证 SQL 不执行)")

        # --------------------------------------------------------
        # S7 现有库对未被改动
        # --------------------------------------------------------
        p()
        p("[S7] 现有库对 id=1 是否被改动")
        mp = DdlSyncPair.objects.get(pk=1)
        same = (
            mp.name == SNAPSHOT["name"]
            and mp.source_instance_id == SNAPSHOT["source_instance_id"]
            and mp.source_db == SNAPSHOT["source_db"]
            and mp.target_instance_id == SNAPSHOT["target_instance_id"]
            and mp.target_db == SNAPSHOT["target_db"]
            and mp.sync_mode == SNAPSHOT["sync_mode"]
            and mp.enabled == SNAPSHOT["enabled"]
            and mp.target_group_id == SNAPSHOT["target_group_id"]
        )
        check("mysql-pair-untouched", same, "现有库对 id=1 的配置字段全部未变")
        check("mysql-pair-tables", mp.tables.count() == SNAPSHOT["table_count"],
              "现有库对 id=1 的同步表清单条数未变 (%d)" % mp.tables.count())

        # 回滚 Archery 元库
        transaction.savepoint_rollback(sid)
        p()
        p("     [OK] Archery 元库 savepoint rollback (演练工单/库对/历史已清干净)")
finally:
    # ============================================================
    # 清理外部靶库 + 校验残留
    # ============================================================
    p()
    p("[S8] 清理外部靶库 + 残留校验")
    try:
        if PROBE_COL in mysql_cols(HIST_DB, SRC_TABLE):
            mysql_exec("ALTER TABLE `%s` DROP COLUMN `%s`" % (SRC_TABLE, PROBE_COL))
            p("     MySQL 历史库: 已删演练列 %s" % PROBE_COL)
    except Exception as exc:
        p("     MySQL 历史库清理失败 (不影响演练结论): %s" % exc)

    p("     Doris 靶表保留 (演练产物, 不删表)")
    p("     Doris 靶表当前: 列=%s 行数=%d" % (doris_cols(TGT_GU), doris_rows(TGT_GU)))

    p("     残留检查:")
    p("       Doris 路线库对条数 = %d (应为 0)" % DdlSyncPair.objects.filter(
        name="doris_ods_hly_accesscard").count())
    p("       演练工单条数 = %d (应为 0)" % SqlWorkflow.objects.filter(
        workflow_name__contains="[双路线演练-%s]" % TAG).count())
    p("       演练 history 条数 = %d (应为 0)" % DdlSyncHistory.objects.filter(
        source_workflow__workflow_name__contains="[双路线演练-%s]" % TAG).count())
    mp2 = DdlSyncPair.objects.get(pk=1)
    p("       现有库对 id=1: target_inst=%s db=%s prefix=%r tables=%d history=%d" % (
        mp2.target_instance_id, mp2.target_db, mp2.target_table_prefix,
        mp2.tables.count(), mp2.history.count()))

passed = len([c for c in CHECKS if c[1]])
failed = [c for c in CHECKS if not c[1]]
p()
p("=" * 78)
p("双路线演练汇总 TAG=%s: %d/%d 项通过" % (TAG, passed, len(CHECKS)))
if failed:
    p("失败项:")
    for c in failed:
        p("   FAIL %s %s" % (c[0], c[2]))
p("=" * 78)
sys.exit(0 if not failed else 3)
