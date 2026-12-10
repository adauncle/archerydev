"""134 dev E2E —— #5233 Doris 同步失败修复的真跑验证

真连 134 dev 自带 Doris 4.0.8 (实例 id=13, 172.20.2.134:9030), 不做 dry-run。

验证项:
  E1  翻译层: 新代码生成的 Doris SQL 不含 MODIFY, 5 个新列都在
  E2  ★ 真在 Doris 上执行生成出来的 ALTER -> 必须成功
  E3  ★ DESC 确认 5 个新列全部落地, 且 settle_status 仍是可空 (NOT NULL 确实同步不过去)
  E4  ★ 对照组: 用**旧口径**(不剥列级子句) 的 SQL 真在 Doris 上执行 -> 必须复现
      `Can not change from nullable to non-nullable`, 且新列一个都没加上
  E5  ★ error_message / sync_note: 造一个真失败(用 E4 的真 Doris 报错)的镜像工单,
      联动后 error_message = 真实报错, sync_note = 联动说明
  E6  清理: Doris 临时库/临时表删干净, DB 侧事务回滚
"""
import json

from django.db import transaction

from sql.models import Instance, SqlWorkflow, SqlWorkflowContent, Users
from sql.engines import get_engine
from sql.extensions.ddl_sync.models import DdlSyncHistory, DdlSyncPair
from sql.extensions.ddl_sync.services import sync_trigger as st

# ============================================================ 生产 wf#5226 第 3 条 ALTER 的列定义 (逐字照抄)
WF5226_COLDEF = (
    "`withdrawable_amount` DECIMAL(16,2) NOT NULL DEFAULT 0.00 COMMENT '可提现金额',\n"
    "MODIFY COLUMN `settle_status` tinyint NOT NULL DEFAULT 0 COMMENT '结算状态：0待结算/不可提现 1已结算/可提现 -1不可提现/不结算 2提现中 3已提现',\n"
    "ADD COLUMN `settle_rule` tinyint NULL DEFAULT 0 COMMENT '结算规则：0：次日结算，1：考核结算',\n"
    "ADD COLUMN commission_type INT NOT NULL DEFAULT 0 COMMENT '结算类型：0发卡结算，1展期结算，2周结结算，3增值服务通行权益结算，4增值服务月白名单，默认0',\n"
    "ADD COLUMN tier_rule_id BIGINT NULL DEFAULT NULL COMMENT '结算规则表ID，为空按老数据查找方式',\n"
    "ADD COLUMN assess_rule_id  BIGINT NULL DEFAULT NULL COMMENT '考核规则表ID，为空按老数据查找方式'"
)

NEW_COLS = ["withdrawable_amount", "settle_rule", "commission_type",
            "tier_rule_id", "assess_rule_id"]

DB = "archery_e2e_ddl"
TBL = "e2e_commission_df"
TBL_OLD = "e2e_commission_df_old"

results = []


def check(name, ok, detail=""):
    results.append({"name": name, "ok": bool(ok), "detail": str(detail)[:600]})
    print("### %s %s :: %s" % ("PASS" if ok else "FAIL", name, str(detail)[:300]))
    return bool(ok)


def run(eng, sql, db=None):
    """跑一条 SQL, 返回 (ok, err_text, rows)。"""
    try:
        r = eng.query(db_name=db, sql=sql)
    except Exception as exc:
        return False, str(exc)[:500], []
    err = getattr(r, "error", None)
    if err:
        return False, str(err)[:500], []
    raw = getattr(r, "rows", r)
    return True, "", [[str(x) for x in row] for row in (raw or [])]


inst = Instance.objects.filter(db_type="doris").first()
eng = get_engine(instance=inst)
print("### DORIS INSTANCE: id=%s %s %s:%s" % (
    inst.id, inst.instance_name, inst.host, inst.port))

# ============================================================ 准备: 临时库 + 临时表
run(eng, "DROP TABLE IF EXISTS `%s`.`%s`" % (DB, TBL))
run(eng, "DROP DATABASE IF EXISTS `%s`" % DB)
ok, err, _ = run(eng, "CREATE DATABASE IF NOT EXISTS `%s`" % DB)
check("E0.1 建临时库", ok, err)

ok, err, _ = run(eng,
                 "CREATE TABLE `%s`.`%s` ("
                 "`id` bigint NOT NULL, `data_transfer_time` datetime NOT NULL, "
                 "`settle_status` tinyint NULL COMMENT '0待结算 1已结算', "
                 "`settle_config_id` int NULL) "
                 "ENGINE=OLAP UNIQUE KEY(`id`) "
                 "DISTRIBUTED BY HASH(`id`) BUCKETS 3 "
                 "PROPERTIES('replication_num'='1')" % (DB, TBL), DB)
check("E0.2 建临时表 (UNIQUE 模型, 与生产同构)", ok, err)

# ============================================================ E1 翻译层
# ★ 兼容新旧两版代码: 新版有 _convert_doris_add_column (带 dropped_parts),
#   旧版只有 _to_doris_add_column —— A/B 对照时用同一套脚本。
if hasattr(st, "_convert_doris_add_column"):
    conv = st._convert_doris_add_column(WF5226_COLDEF, TBL)
    new_sql = conv["sql"]
    dropped = conv["dropped_parts"]
else:
    new_sql, _note = st._to_doris_add_column(WF5226_COLDEF, TBL)
    dropped = []
check("E1.1 生成的 SQL 不含 MODIFY", "MODIFY" not in new_sql, new_sql)
check("E1.2 生成的 SQL 不含 settle_status", "settle_status" not in new_sql, new_sql)
check("E1.3 5 个新列全在 SQL 里",
      all(c in new_sql for c in NEW_COLS), new_sql)
check("E1.4 被剥的子句报出来了", bool(dropped), dropped)
check("E1.5 剥掉原因提到 NOT NULL",
      "NOT NULL" in (dropped[0][1] if dropped else ""),
      dropped[0][1] if dropped else "")

# ============================================================ E2 真在 Doris 上执行
ok, err, _ = run(eng, new_sql, DB)
check("E2.1 ★ 新口径 SQL 在 Doris 上执行成功", ok, err or new_sql)

# ============================================================ E3 DESC 核对
ok, err, rows = run(eng, "DESC `%s`.`%s`" % (DB, TBL), DB)
have = [r[0] for r in rows] if ok else []
check("E3.1 ★ 5 个新列全部落地", all(c in have for c in NEW_COLS), have)
missing = [c for c in NEW_COLS if c not in have]
check("E3.2 没有缺失的新列", not missing, "missing=%s" % missing)
settle_row = [r for r in rows if r and r[0] == "settle_status"]
check("E3.3 settle_status 仍是可空 (Doris 同步不了 NOT NULL)",
      bool(settle_row) and str(settle_row[0][2]) in ("Yes", "NULL"),
      settle_row)

# ============================================================ E4 对照组: 旧口径 (不剥列级子句)
# ★ 用**另一张干净的表**做对照 —— 否则新代码那轮已经把新列加上去了, 看不出原子性
run(eng, "DROP TABLE IF EXISTS `%s`.`%s`" % (DB, TBL_OLD))
ok, err, _ = run(eng,
                 "CREATE TABLE `%s`.`%s` ("
                 "`id` bigint NOT NULL, `data_transfer_time` datetime NOT NULL, "
                 "`settle_status` tinyint NULL COMMENT '0待结算 1已结算', "
                 "`settle_config_id` int NULL) "
                 "ENGINE=OLAP UNIQUE KEY(`id`) "
                 "DISTRIBUTED BY HASH(`id`) BUCKETS 3 "
                 "PROPERTIES('replication_num'='1')" % (DB, TBL_OLD), DB)
check("E4.0 建对照表 (干净的)", ok, err)

old_sql = "ALTER TABLE `%s` ADD COLUMN %s;" % (TBL_OLD, WF5226_COLDEF)
ok2, err2, _ = run(eng, old_sql, DB)
check("E4.1 ★ 旧口径 SQL 在 Doris 上必须失败", not ok2, err2 or "UNEXPECTED SUCCESS")
check("E4.2 ★ 旧口径复现 Can not change from nullable to non-nullable",
      "Can not change from nullable to non-nullable" in (err2 or ""), err2)
ok, err, rows = run(eng, "DESC `%s`.`%s`" % (DB, TBL_OLD), DB)
have2 = [r[0] for r in rows] if ok else []
check("E4.3 ★ 旧口径下一个新列都没加上 (Doris 的 ALTER 是原子的)",
      not any(c in have2 for c in NEW_COLS),
      "have_new_cols=%s" % [c for c in NEW_COLS if c in have2])

# ============================================================ E5 error_message / sync_note
try:
    su = Users.objects.filter(is_superuser=True).first()
    if su is None:
        su = Users.objects.create(username="e2e_doris_admin", display="e2e",
                                  is_superuser=True)
    with transaction.atomic():
        src = SqlWorkflow.objects.create(
            workflow_name="[e2e] wf5226 doris modify column",
            group_id=0, group_name="e2e_ddl_sync", engineer=su.username,
            engineer_display="e2e", audit_auth_groups="",
            status="workflow_manreviewing", syntax_type=2, is_backup=0,
            instance=inst, db_name=DB,
        )
        SqlWorkflowContent.objects.create(
            workflow=src, sql_content="ALTER TABLE `%s` ADD COLUMN `x` INT;" % TBL,
            review_content="[]",
        )
        mirror = SqlWorkflow.objects.create(
            workflow_name="[镜像] [e2e] wf5226 doris modify column",
            group_id=0, group_name="e2e_ddl_sync", engineer=su.username,
            engineer_display="e2e", audit_auth_groups="",
            status="workflow_exception", syntax_type=2, is_backup=0,
            instance=inst, db_name=DB,
        )
        SqlWorkflowContent.objects.create(
            workflow=mirror, sql_content=old_sql, review_content="[]",
            execute_result=json.dumps([{
                "id": 1, "stage": "", "errlevel": 2, "stagestatus": "Execute Failed",
                "errormessage": "异常信息：%s" % err2,
                "sql": old_sql, "affected_rows": 0, "sequence": "",
            }], ensure_ascii=False),
        )
        pair = DdlSyncPair.objects.first()
        hist = None
        if pair is not None:
            hist = DdlSyncHistory.objects.create(
                pair=pair, source_workflow=src, target_workflow=mirror,
                table_name=TBL, ddl_text="ALTER TABLE `%s` ADD COLUMN ..." % TBL,
                sync_status="syncing",
            )
            mirror.status = "workflow_exception"
            mirror.save()
            hist.refresh_from_db()
            check("E5.1 ★ 联动后 sync_status=failed", hist.sync_status == "failed",
                  hist.sync_status)
            check("E5.2 ★ error_message 是真实 Doris 报错",
                  "Can not change from nullable to non-nullable" in (hist.error_message or ""),
                  hist.error_message)
            check("E5.3 ★ 联动说明挪进了 sync_note",
                  "联动切 failed" in (hist.sync_note or ""), hist.sync_note)
            check("E5.4 ★ error_message 里不再有联动说明",
                  "联动切" not in (hist.error_message or ""), hist.error_message)
        else:
            check("E5.0 找不到 DdlSyncPair, 跳过联动验证", False, "no pair")
        # DB 侧测试数据全部回滚 (不留测试工单/审计行)
        transaction.set_rollback(True)
except Exception as exc:
    import traceback
    check("E5.0 联动验证异常", False, traceback.format_exc()[:600])

# ============================================================ E6 清理
ok, err, _ = run(eng, "DROP TABLE IF EXISTS `%s`.`%s`" % (DB, TBL))
check("E6.1 删临时表", ok, err)
ok, err, _ = run(eng, "DROP TABLE IF EXISTS `%s`.`%s`" % (DB, TBL_OLD))
check("E6.1b 删对照表", ok, err)
ok, err, _ = run(eng, "DROP DATABASE IF EXISTS `%s`" % DB)
check("E6.2 删临时库", ok, err)
ok, err, rows = run(eng, "SHOW DATABASES")
dbs = [r[0] for r in rows] if ok else []
check("E6.3 临时库已消失", DB not in dbs, dbs)

print("###JSON###")
print(json.dumps({
    "passed": sum(1 for r in results if r["ok"]),
    "total": len(results),
    "results": results,
}, ensure_ascii=False, separators=(",", ":"), default=str))
