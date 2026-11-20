# -*- coding: utf-8 -*-
"""Phase 1-E —— Doris 跨库同步 134 dev 端到端演练 (U1~U8 + 扩展 U9/U10)。

用法 (134 dev):
    cd /opt/archery/prod && cat /tmp/_doris_p1e_drill.py | \
      PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell

环境变量:
    DRILL_TAG   轮次标签 (默认 "new")  —— A/B 对照时换标签, 报告文件不互相覆盖
    DRILL_EXEC  0 = 只判定不真跑, 1 = 在 Doris 上真跑 (默认 1)

## 演练边界 (红线)
- 只碰 134 dev: MySQL 源 127.0.0.1:3306 / Doris 172.20.2.134:9030 (ods 库)
- 不碰 110 prod
- Archery 元库: 全部走 savepoint_rollback, 演练后不留脏工单 / 脏 history
- Doris 侧: 靶表重建 (演练产物), 刻意保留 (与"生产不删表"口径一致, 演练目标可复现)

## 库对说明
设计稿 §6.1 写的是"新建库对", 但 DdlSyncPair.unique_together = (source_instance, source_db),
134 dev 已有库对 id=1 占着 (inst=2, hly_accesscard) → 新建必冲突。
设计稿 §6.1 又引用了"现有库对 id=1 的白名单" ⇒ 演练改为:
    临时把 id=1 切到 Doris 目标 → 跑完原样恢复 (脚本自己备份 + 恢复)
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

# ============================================================
# 参数
# ============================================================
TAG = os.environ.get("DRILL_TAG", "new")
DO_EXEC = os.environ.get("DRILL_EXEC", "1") != "0"

SRC_INST_ID = 2
DORIS_INST_ID = 13
PAIR_ID = 1
DORIS_DB = "ods"
PREFIX = "accard"
SUFFIXES = "df,di"

T_GU = "accesscard_groupuser"
T_ACC = "accesscard_account"
T_BD = "accesscard_black_detail"
T_BL = "accesscard_test_diff"
TGT_GU = "ods_accard_accesscard_groupuser_df"
TGT_ACC = "ods_accard_accesscard_account_di"

BACKUP_FILE = "/tmp/_doris_p1e_pair_backup.json"
REPORT_FILE = "/tmp/_doris_p1e_report_%s.json" % TAG

CHECKS = []      # (case_id, ok, msg)
MIRRORS = []    # (case_id, mirror_workflow)
OVERRIDE_SET = False


def p(s=""):
    print(s)


def check(case_id, ok, msg):
    CHECKS.append((case_id, bool(ok), msg))
    p("  [%s] %-4s %s" % ("PASS" if ok else "FAIL", case_id, msg))
    return ok


# ============================================================
# Doris 连接helper
# ============================================================
def doris_conn(db=None):
    inst = Instance.objects.get(pk=DORIS_INST_ID)
    u, pw = inst.get_username_password()
    return pymysql.connect(
        host=inst.host, port=inst.port, user=u, password=pw,
        database=db or DORIS_DB, connect_timeout=8, autocommit=True,
        charset="utf8mb4",
    )


def doris_sql(sql, fetch=False):
    conn = doris_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(sql)
            if fetch:
                return cur.fetchall()
            return None
    finally:
        conn.close()


def doris_columns(table):
    rows = doris_sql("DESC `%s`.`%s`" % (DORIS_DB, table), fetch=True)
    return [r[0] for r in rows]


def doris_count(table):
    rows = doris_sql("SELECT COUNT(*) FROM `%s`.`%s`" % (DORIS_DB, table), fetch=True)
    return rows[0][0]


def doris_exists(table):
    rows = doris_sql(
        "SELECT COUNT(*) FROM information_schema.TABLES "
        "WHERE TABLE_SCHEMA='%s' AND TABLE_NAME='%s' AND TABLE_TYPE='BASE TABLE'"
        % (DORIS_DB, table),
        fetch=True,
    )
    return rows[0][0] > 0


# ============================================================
# S0 环境快照 + pair 备份
# ============================================================
p("=" * 78)
p("Phase 1-E Doris 同步演练 —— 轮次 TAG=%s, 真跑=%s" % (TAG, DO_EXEC))
p("=" * 78)

pair = DdlSyncPair.objects.get(pk=PAIR_ID)
src_inst = Instance.objects.get(pk=SRC_INST_ID)
doris_inst = Instance.objects.get(pk=DORIS_INST_ID)
group = ResourceGroup.objects.get(pk=pair.target_group_id)
user = Users.objects.filter(username="archery").first() or Users.objects.first()

BACKUP = {
    "pair_id": pair.id,
    "target_instance_id": pair.target_instance_id,
    "target_db": pair.target_db,
    "target_table_prefix": pair.target_table_prefix,
    "target_table_suffixes": pair.target_table_suffixes,
    "sync_mode": pair.sync_mode,
    "enabled": pair.enabled,
    "target_group_id": pair.target_group_id,
}
with open(BACKUP_FILE, "w", encoding="utf-8") as f:
    json.dump(BACKUP, f, ensure_ascii=False, indent=2)

p()
p("[S0] 库对原配置 (已备份 %s)" % BACKUP_FILE)
p("     pair id=%s name=%s" % (pair.id, pair.name))
p("     target: inst=%s(%s) db=%s db_type=%s" % (
    pair.target_instance_id, pair.target_instance.instance_name,
    pair.target_db, pair.target_instance.db_type))
p("     prefix=%r suffixes=%r mode=%s group=%s" % (
    pair.target_table_prefix, pair.target_table_suffixes, pair.sync_mode,
    pair.target_group.group_name))
p("     源: inst=%s(%s) db=%s" % (src_inst.id, src_inst.instance_name, pair.source_db))

# ============================================================
# S1 重建 Doris 靶表 + 种子数据
# ============================================================
p()
p("[S1] 重建 Doris 靶表 (ods 库, 按生产命名规则 ods_<简称>_<源表>_<后缀>)")

CREATE_GU = """
CREATE TABLE `%s`.`%s` (
  `id` bigint NOT NULL,
  `group_id` bigint NOT NULL,
  `user_id` bigint NOT NULL
) ENGINE=OLAP
UNIQUE KEY(`id`)
DISTRIBUTED BY HASH(`id`) BUCKETS 3
PROPERTIES ("replication_num" = "1")
""" % (DORIS_DB, TGT_GU)

CREATE_ACC = """
CREATE TABLE `%s`.`%s` (
  `id` bigint NOT NULL,
  `username` varchar(64) NOT NULL,
  `card_no` varchar(32) NOT NULL,
  `created_at` datetime
) ENGINE=OLAP
UNIQUE KEY(`id`)
DISTRIBUTED BY HASH(`id`) BUCKETS 3
PROPERTIES ("replication_num" = "1")
""" % (DORIS_DB, TGT_ACC)

for t in (TGT_GU, TGT_ACC):
    if doris_exists(t):
        doris_sql("DROP TABLE `%s`.`%s`" % (DORIS_DB, t))
        p("     DROP 旧靶表 %s" % t)
doris_sql(CREATE_GU)
doris_sql(CREATE_ACC)
p("     CREATE %s" % TGT_GU)
p("     CREATE %s" % TGT_ACC)

for i in range(1, 6):
    doris_sql(
        "INSERT INTO `%s`.`%s` VALUES (%d, %d, %d)"
        % (DORIS_DB, TGT_GU, i, 100 + i, 200 + i)
    )
for i in range(1, 4):
    doris_sql(
        "INSERT INTO `%s`.`%s` VALUES (%d, 'user%d', 'card%d', '2026-11-20 00:00:00')"
        % (DORIS_DB, TGT_ACC, i, i, i)
    )
p("     种子: %s 5 行 / %s 3 行" % (TGT_GU, TGT_ACC))
p("     %s 存在? %s (应为 False —— U6 用例依赖它不存在)" % (
    "ods_accard_accesscard_black_detail_df", doris_exists("ods_accard_accesscard_black_detail_df")))

GU_COLS_BEFORE = doris_columns(TGT_GU)
GU_ROWS_BEFORE = doris_count(TGT_GU)
ACC_COLS_BEFORE = doris_columns(TGT_ACC)
ACC_ROWS_BEFORE = doris_count(TGT_ACC)
p("     %s 列=%s 行数=%d" % (TGT_GU, GU_COLS_BEFORE, GU_ROWS_BEFORE))
p("     %s 列=%s 行数=%d" % (TGT_ACC, ACC_COLS_BEFORE, ACC_ROWS_BEFORE))

# ============================================================
# S2 库对切到 Doris 目标
# ============================================================
p()
p("[S2] 库对 id=%s 切到 Doris 目标 (inst=%s %s:%s db=%s prefix=%s suffixes=%s)" % (
    PAIR_ID, DORIS_INST_ID, doris_inst.instance_name, doris_inst.host,
    DORIS_DB, PREFIX, SUFFIXES))
pair.target_instance = doris_inst
pair.target_db = DORIS_DB
pair.target_table_prefix = PREFIX
pair.target_table_suffixes = SUFFIXES
pair.enabled = True
pair.save(update_fields=[
    "target_instance", "target_db", "target_table_prefix",
    "target_table_suffixes", "enabled", "updated_at",
])

# ============================================================
# S3 用例
# ============================================================
CASES = [
    ("U1", "ALTER TABLE accesscard_groupuser ADD COLUMN sync_probe_col INT NULL COMMENT '同步演练'",
     T_GU, "kept", "ADD COLUMN 裸 + COMMENT", 1),
    ("U2", "ALTER TABLE accesscard_groupuser ADD COLUMN u2_col INT, ALGORITHM=INPLACE, LOCK=NONE",
     T_GU, "kept", "MySQL 专有子句要剥掉", 1),
    ("U3", "ALTER TABLE accesscard_groupuser ADD COLUMN u3_col INT FIRST",
     T_GU, "kept", "FIRST 要剥掉 (Doris 不支持值列放首位)", 1),
    ("U4", "DELETE FROM accesscard_groupuser WHERE id = 3",
     T_GU, "kept", "DELETE 要同步", 2),
    ("U5", "DELETE FROM accesscard_groupuser WHERE id = 5 LIMIT 1",
     T_GU, "kept", "LIMIT 要剥掉", 2),
    ("U6", "ALTER TABLE accesscard_black_detail ADD COLUMN u6_col INT",
     T_BD, "skipped", "Doris 无对应表 -> skipped", 1),
    ("U7", "ALTER TABLE accesscard_test_diff ADD COLUMN u7_col INT",
     T_BL, "skipped", "黑名单表 -> skipped", 1),
    ("U8", "CREATE INDEX idx_u8 ON accesscard_groupuser (group_id)",
     T_GU, "skipped", "索引语义不同 -> skipped", 1),
    ("U9", "ALTER TABLE accesscard_account ADD COLUMN u9_col INT",
     T_ACC, "kept", "后缀消歧: 只有 _di 存在 -> 选 _di", 1),
]

RESULTS = {}


def run_case(case_id, sql, syntax_type, enable_gh_ost=False):
    """造源工单 + 触发 status 变更 (走真实 post_save signal) -> 返回 (wf, rows, mirror)。"""
    wf = SqlWorkflow.objects.create(
        workflow_name="[Doris演练-%s] %s" % (TAG, case_id),
        group_id=group.group_id,
        group_name=group.group_name,
        engineer=user.username,
        engineer_display=user.display,
        audit_auth_groups="",
        status="workflow_manreviewing",
        syntax_type=syntax_type,
        is_backup=False,
        instance=src_inst,
        db_name=pair.source_db,
        enable_gh_ost=enable_gh_ost,
    )
    SqlWorkflowContent.objects.create(
        workflow=wf, sql_content=sql, review_content="[]", execute_result="",
    )
    with patch.object(wf, "get_audit") as mock_get_audit:
        mock_audit = MagicMock()
        mock_audit.current_status = WorkflowStatus.PASSED
        mock_get_audit.return_value = mock_audit
        wf.status = "workflow_review_pass"
        wf.save(update_fields=["status"])

    rows = list(DdlSyncHistory.objects.filter(source_workflow=wf).order_by("id"))
    mirror = None
    for r in rows:
        if r.target_workflow_id:
            mirror = r.target_workflow
            break
    return wf, rows, mirror


p()
p("[S3] 跑 U1~U9 用例 (真实 post_save signal 触发同步)")
try:
    with transaction.atomic():
        sid = transaction.savepoint()
        for case_id, sql, table, expect, desc, syntax_type in CASES:
            # gh-ost 继承验证: 源工单开 gh-ost, 镜像工单必须强制关掉
            gh = case_id in ("U1", "U4")
            wf, rows, mirror = run_case(case_id, sql, syntax_type, enable_gh_ost=gh)
            RESULTS[case_id] = {
                "sql": sql, "table": table, "expect": expect, "desc": desc,
                "rows": [
                    {
                        "table_name": r.table_name,
                        "sync_status": r.sync_status,
                        "error_message": r.error_message,
                        "transformed": r.transformed_ddl_text,
                        "target_wf": r.target_workflow_id,
                    }
                    for r in rows
                ],
                "mirror_sql": (mirror.sqlworkflowcontent.sql_content if mirror else ""),
                "mirror_id": (mirror.id if mirror else None),
                "mirror_enable_gh_ost": (mirror.enable_gh_ost if mirror else None),
                "src_enable_gh_ost": gh,
            }
            if mirror is not None:
                MIRRORS.append((case_id, mirror))

            p()
            p("  --- %s %s  (%s) ---" % (case_id, desc, sql))
            if not rows:
                p("      history: 无记录")
                continue
            for r in rows:
                p("      history: table=%-28s status=%-8s err=%s" % (
                    r.table_name, r.sync_status, (r.error_message or "")[:90]))
            if mirror is not None:
                p("      镜像工单 #%s enable_gh_ost=%s" % (mirror.id, mirror.enable_gh_ost))
                for line in mirror.sqlworkflowcontent.sql_content.splitlines():
                    p("        SQL> %s" % line)

        # ---------- U10: 表级覆盖 ----------
        p()
        p("  --- U10 表级覆盖 (DdlSyncTable.target_table_name) ---")
        bd = DdlSyncTable.objects.get(pair=pair, table_name=T_BD, sync_type="whitelist")
        old_override = bd.target_table_name
        bd.target_table_name = TGT_ACC
        bd.save(update_fields=["target_table_name"])
        OVERRIDE_SET = True
        wf, rows, mirror = run_case(
            "U10",
            "ALTER TABLE accesscard_black_detail ADD COLUMN u10_col INT",
            1,
        )
        RESULTS["U10"] = {
            "sql": "ALTER TABLE accesscard_black_detail ADD COLUMN u10_col INT",
            "table": T_BD, "expect": "kept",
            "desc": "表级覆盖指定目标表名",
            "rows": [
                {
                    "table_name": r.table_name, "sync_status": r.sync_status,
                    "error_message": r.error_message,
                    "transformed": r.transformed_ddl_text,
                    "target_wf": r.target_workflow_id,
                }
                for r in rows
            ],
            "mirror_sql": (mirror.sqlworkflowcontent.sql_content if mirror else ""),
            "mirror_id": (mirror.id if mirror else None),
            "mirror_enable_gh_ost": (mirror.enable_gh_ost if mirror else None),
            "src_enable_gh_ost": False,
        }
        if mirror is not None:
            MIRRORS.append(("U10", mirror))
        for r in rows:
            p("      history: table=%-28s status=%-8s err=%s" % (
                r.table_name, r.sync_status, (r.error_message or "")[:90]))
        if mirror is not None:
            p("      镜像工单 #%s SQL> %s" % (mirror.id, mirror.sqlworkflowcontent.sql_content))
        bd.target_table_name = old_override
        bd.save(update_fields=["target_table_name"])
        OVERRIDE_SET = False

        # ============================================================
        # S4 断言
        # ============================================================
        p()
        p("[S4] 断言")

        def res(cid):
            return RESULTS[cid]

        def msql(cid):
            return res(cid)["mirror_sql"]

        def statuses(cid):
            return [r["sync_status"] for r in res(cid)["rows"]]

        def err(cid):
            return " | ".join(r["error_message"] for r in res(cid)["rows"])

        def tbl(cid):
            return res(cid)["rows"][0]["table_name"] if res(cid)["rows"] else ""

        # --- kept 类 ---
        for cid in ("U1", "U2", "U3", "U4", "U5", "U9", "U10"):
            check(cid + "-kept", res(cid)["mirror_id"] is not None,
                  "%s 生成了镜像工单" % cid)
            check(cid + "-status", any(s in ("syncing", "synced") for s in statuses(cid)),
                  "%s history 状态 = %s" % (cid, statuses(cid)))

        check("U1-map", "ALTER TABLE `%s`" % TGT_GU in msql("U1"),
              "U1 表名映射到 %s" % TGT_GU)
        check("U1-keep-comment", "COMMENT '同步演练'" in msql("U1"),
              "U1 COMMENT 保留")
        check("U2-strip", "ALGORITHM" not in msql("U2") and "LOCK" not in msql("U2"),
              "U2 ALGORITHM/LOCK 已剥离")
        check("U2-keep-col", "u2_col" in msql("U2"), "U2 列定义保留")
        check("U3-strip", "FIRST" not in msql("U3"), "U3 FIRST 已剥离")
        check("U3-keep-col", "u3_col" in msql("U3"), "U3 列定义保留")
        check("U4-delete", "DELETE FROM `%s`" % TGT_GU in msql("U4") and "id = 3" in msql("U4"),
              "U4 DELETE 转成目标表 + 条件保留")
        check("U5-strip-limit", "LIMIT" not in msql("U5").upper(), "U5 LIMIT 已剥离")
        check("U5-keep-where", "id = 5" in msql("U5"), "U5 WHERE 条件保留")
        check("U9-suffix", "ALTER TABLE `%s`" % TGT_ACC in msql("U9"),
              "U9 后缀消歧选中 %s (候选 df/di, 只有 di 存在)" % TGT_ACC)
        check("U10-override", "ALTER TABLE `%s`" % TGT_ACC in msql("U10"),
              "U10 表级覆盖生效 -> %s" % TGT_ACC)

        # --- skipped 类 ---
        for cid in ("U6", "U7", "U8"):
            check(cid + "-nosync", res(cid)["mirror_id"] is None,
                  "%s 没生成镜像工单" % cid)
            check(cid + "-skipped", all(s == "skipped" for s in statuses(cid)),
                  "%s history = skipped" % cid)
        check("U6-reason", "无对应表" in err("U6"), "U6 原因写明「Doris 无对应表」")
        check("U7-reason", "白/黑名单不匹配" in err("U7"), "U7 原因写明「白/黑名单不匹配」")
        check("U8-reason", "inverted index" in err("U8"), "U8 原因写明「inverted index」")
        check("U8-table", tbl("U8") == T_GU, "U8 history 记了表名 (%s)" % tbl("U8"))

        # --- gh-ost 强制禁用 ---
        for cid in ("U1", "U4"):
            check(cid + "-ghost-off", res(cid)["src_enable_gh_ost"] is True
                  and res(cid)["mirror_enable_gh_ost"] is False,
                  "%s 源工单 enable_gh_ost=True -> 镜像工单强制 False" % cid)

        # ============================================================
        # S5 真跑 —— 用平台自己的 DorisEngine 审核 + 执行
        # ============================================================
        p()
        p("[S5] 真跑: 平台 DorisEngine.execute_check (审核层) + execute_workflow (执行层)")
        engine = get_engine(instance=doris_inst)
        p("     engine = %s" % engine.name)
        exec_results = {}
        for cid, mirror in MIRRORS:
            sql = mirror.sqlworkflowcontent.sql_content
            ck = engine.execute_check(db_name=DORIS_DB, sql=sql)
            check(cid + "-check", ck.error_count == 0,
                  "%s 审核层通过 (error_count=%d warning=%d)" % (cid, ck.error_count, ck.warning_count))
            if not DO_EXEC:
                p("     DRILL_EXEC=0 -> 跳过 %s 的真执行" % cid)
                continue
            res_obj = engine.execute_workflow(mirror)
            err_text = getattr(res_obj, "error", "") or ""
            ok = (not err_text) and all(r.errlevel == 0 for r in res_obj.rows)
            check(cid + "-exec", ok, "%s 执行成功%s" % (
                cid, (" err=%s" % err_text[:120]) if err_text else ""))
            exec_results[cid] = {
                "error": err_text,
                "rows": [
                    {"sql": r.sql, "errlevel": r.errlevel, "stagestatus": r.stagestatus,
                     "errormessage": r.errormessage, "affected_rows": r.affected_rows}
                    for r in res_obj.rows
                ],
            }
            for r in res_obj.rows:
                p("       exec> %-70s errlevel=%s %s" % (
                    (r.sql or "")[:70], r.errlevel, r.stagestatus))

        # ============================================================
        # S6 结果验证 (Doris 侧)
        # ============================================================
        p()
        p("[S6] Doris 侧落地验证")
        GU_COLS_AFTER = doris_columns(TGT_GU)
        GU_ROWS_AFTER = doris_count(TGT_GU)
        ACC_COLS_AFTER = doris_columns(TGT_ACC)
        ACC_ROWS_AFTER = doris_count(TGT_ACC)
        p("     %s 列=%s 行数=%d" % (TGT_GU, GU_COLS_AFTER, GU_ROWS_AFTER))
        p("     %s 列=%s 行数=%d" % (TGT_ACC, ACC_COLS_AFTER, ACC_ROWS_AFTER))

        if DO_EXEC:
            check("V1-col", "sync_probe_col" in GU_COLS_AFTER, "U1 新列 sync_probe_col 已落到 Doris")
            check("V2-col", "u2_col" in GU_COLS_AFTER, "U2 新列 u2_col 已落到 Doris")
            check("V3-col", "u3_col" in GU_COLS_AFTER, "U3 新列 u3_col 已落到 Doris")
            check("V4-del", GU_ROWS_AFTER == GU_ROWS_BEFORE - 2,
                  "U4+U5 删掉 2 行 (%d -> %d)" % (GU_ROWS_BEFORE, GU_ROWS_AFTER))
            check("V5-del", doris_sql(
                "SELECT COUNT(*) FROM `%s`.`%s` WHERE id IN (3,5)" % (DORIS_DB, TGT_GU),
                fetch=True)[0][0] == 0,
                "U4/U5 指定行 id=3,5 确实被删")
            check("V9-col", "u9_col" in ACC_COLS_AFTER, "U9 新列 u9_col 已落到 %s" % TGT_ACC)
            check("V10-col", "u10_col" in ACC_COLS_AFTER, "U10 新列 u10_col 已落到 %s" % TGT_ACC)
            check("V6-nosync-col", "u6_col" not in GU_COLS_AFTER + ACC_COLS_AFTER,
                  "U6/U7/U8 跳过 -> Doris 上没有任何 u6_col/u7_col 痕迹")

        # ============================================================
        # 报告落盘
        # ============================================================
        REPORT = {
            "tag": TAG,
            "do_exec": DO_EXEC,
            "results": RESULTS,
            "exec": exec_results,
            "checks": [{"case": c, "ok": o, "msg": m} for c, o, m in CHECKS],
            "doris_before": {
                TGT_GU: {"cols": GU_COLS_BEFORE, "rows": GU_ROWS_BEFORE},
                TGT_ACC: {"cols": ACC_COLS_BEFORE, "rows": ACC_ROWS_BEFORE},
            },
            "doris_after": {
                TGT_GU: {"cols": GU_COLS_AFTER, "rows": GU_ROWS_AFTER},
                TGT_ACC: {"cols": ACC_COLS_AFTER, "rows": ACC_ROWS_AFTER},
            },
        }
        with open(REPORT_FILE, "w", encoding="utf-8") as f:
            json.dump(REPORT, f, ensure_ascii=False, indent=2)

        # 回滚 Archery 元库 (演练不留脏工单)
        transaction.savepoint_rollback(sid)
        p()
        p("     [OK] Archery 元库 savepoint rollback (演练工单/history 已清干净)")
finally:
    # ============================================================
    # 恢复库对原配置
    # ============================================================
    p()
    p("[S7] 恢复库对 id=%s 原配置" % PAIR_ID)
    pair2 = DdlSyncPair.objects.get(pk=PAIR_ID)
    pair2.target_instance_id = BACKUP["target_instance_id"]
    pair2.target_db = BACKUP["target_db"]
    pair2.target_table_prefix = BACKUP["target_table_prefix"]
    pair2.target_table_suffixes = BACKUP["target_table_suffixes"]
    pair2.sync_mode = BACKUP["sync_mode"]
    pair2.enabled = BACKUP["enabled"]
    pair2.save(update_fields=[
        "target_instance", "target_db", "target_table_prefix",
        "target_table_suffixes", "sync_mode", "enabled", "updated_at",
    ])
    pair2.refresh_from_db()
    p("     恢复后: target inst=%s db=%s prefix=%r suffixes=%r mode=%s enabled=%s" % (
        pair2.target_instance_id, pair2.target_db, pair2.target_table_prefix,
        pair2.target_table_suffixes, pair2.sync_mode, pair2.enabled))
    ok_restore = (
        pair2.target_instance_id == BACKUP["target_instance_id"]
        and pair2.target_db == BACKUP["target_db"]
        and pair2.target_table_prefix == BACKUP["target_table_prefix"]
        and pair2.target_table_suffixes == BACKUP["target_table_suffixes"]
        and pair2.sync_mode == BACKUP["sync_mode"]
        and pair2.enabled == BACKUP["enabled"]
    )
    p("     恢复校验: %s" % ("PASS" if ok_restore else "FAIL"))
    p("     残留检查: DdlSyncTable 覆盖字段 = %r (应为 '')" % (
        DdlSyncTable.objects.filter(pair_id=PAIR_ID, table_name=T_BD)
        .values_list("target_table_name", flat=True).first()))
    p("     本轮演练新增 history 条数 (rollback 后应为 0): %d" % (
        DdlSyncHistory.objects.filter(
            source_workflow__workflow_name__contains="[Doris演练-%s]" % TAG
        ).count()))

# ============================================================
# 汇总
# ============================================================
p()
p("=" * 78)
passed = len([c for c in CHECKS if c[1]])
failed = [c for c in CHECKS if not c[1]]
p("演练汇总 TAG=%s: %d/%d 项通过" % (TAG, passed, len(CHECKS)))
if failed:
    p("失败项:")
    for c in failed:
        p("   FAIL %s %s" % (c[0], c[2]))
p("报告文件: %s" % REPORT_FILE)
p("=" * 78)
sys.exit(0 if not failed else 3)
