"""134 dev: 补数工单的 3 条 ALTER 在 Doris 上真跑验证 (临时表, 收尾删干净)

用**生产 Doris 三张目标表的真实列结构**在 134 dev 建同构临时表,
再跑补数工单里**逐字相同**的 3 条 ALTER -> 必须成功, 且新列全部落地。
"""
import json

from sql.models import Instance
from sql.engines import get_engine

out = {}
results = []


def check(name, ok, detail=""):
    results.append({"name": name, "ok": bool(ok), "detail": str(detail)[:500]})
    print("### %s %s :: %s" % ("PASS" if ok else "FAIL", name, str(detail)[:300]))
    return bool(ok)


# ============ 补数工单的 SQL (与要提交到生产的**逐字相同**) ============
BACKFILL_SQL = """ALTER TABLE `ods_agcy_agency_commission_detail_new_df`
  ADD COLUMN `withdrawable_amount` DECIMAL(16,2) NOT NULL DEFAULT 0.00 COMMENT '可提现金额',
  ADD COLUMN `settle_rule` tinyint NULL DEFAULT 0 COMMENT '结算规则：0：次日结算，1：考核结算',
  ADD COLUMN commission_type INT NOT NULL DEFAULT 0 COMMENT '结算类型：0发卡结算，1展期结算，2周结结算，3增值服务通行权益结算，4增值服务月白名单，默认0',
  ADD COLUMN tier_rule_id BIGINT NULL DEFAULT NULL COMMENT '结算规则表ID，为空按老数据查找方式',
  ADD COLUMN assess_rule_id  BIGINT NULL DEFAULT NULL COMMENT '考核规则表ID，为空按老数据查找方式';

ALTER TABLE `ods_agcy_agency_reward_detail_new_df`
  ADD COLUMN `withdrawable_amount` DECIMAL(16,2) NOT NULL DEFAULT 0.00 COMMENT '可提现金额',
  ADD COLUMN `settle_rule` tinyint NULL DEFAULT 0 COMMENT '结算规则：0：次日结算，1：考核结算',
  ADD COLUMN deduct_type tinyint NULL COMMENT '0未通行扣除，1销卡扣除，2办卡嫌疑扣除',
  ADD COLUMN again_settle tinyint DEFAULT 0 COMMENT '0未再次计算，1已再次结算，2不需要再次结算',
  ADD COLUMN tier_rule_id BIGINT NULL DEFAULT NULL COMMENT '结算规则表ID，为空按老数据查找方式',
  ADD COLUMN assess_rule_id  BIGINT NULL DEFAULT NULL COMMENT '考核规则表ID，为空按老数据查找方式';

ALTER TABLE `ods_agcy_agency_advance_commission_df`
  ADD COLUMN `advance_type` tinyint NOT NULL DEFAULT '-1' COMMENT '提现类型,-1:对账单ID,0:佣金结算明细表ID,1:奖励结算明细表ID' AFTER commission_id;"""

DB = "archery_e2e_backfill"
TABLES = {
    "ods_agcy_agency_commission_detail_new_df": [
        "id", "data_transfer_time", "create_time", "update_time", "agency_commission_id",
        "invitation_name", "card_id", "etc_channel", "settle_date", "settle_money",
        "settle_type", "settle_ratio", "settle_way", "package_id", "settle_config_id",
        "rule_id", "settle_status", "remark", "parent_id", "deduct_type", "again_settle",
    ],
    "ods_agcy_agency_reward_detail_new_df": [
        "id", "data_transfer_time", "create_time", "update_time", "agency_commission_id",
        "invitation_name", "card_id", "etc_channel", "settle_date", "settle_money",
        "settle_type", "settle_way", "package_id", "settle_config_id", "rule_id",
        "settle_status", "effective_count", "remark", "parent_id",
    ],
    "ods_agcy_agency_advance_commission_df": [
        "id", "data_transfer_time", "create_time", "update_time", "advance_id", "commission_id",
    ],
}

WANT = {
    "ods_agcy_agency_commission_detail_new_df": [
        "withdrawable_amount", "settle_rule", "commission_type", "tier_rule_id", "assess_rule_id"],
    "ods_agcy_agency_reward_detail_new_df": [
        "withdrawable_amount", "settle_rule", "deduct_type", "again_settle",
        "tier_rule_id", "assess_rule_id"],
    "ods_agcy_agency_advance_commission_df": ["advance_type"],
}

inst = Instance.objects.filter(db_type="doris").first()
eng = get_engine(instance=inst)
print("### DORIS: id=%s %s:%s" % (inst.id, inst.host, inst.port))


def run(sql, db=None):
    try:
        r = eng.query(db_name=db, sql=sql)
    except Exception as exc:
        return False, str(exc)[:500], []
    err = getattr(r, "error", None)
    if err:
        return False, str(err)[:500], []
    raw = getattr(r, "rows", r)
    return True, "", [[str(x) for x in row] for row in (raw or [])]


# ---- 建同构临时表
run(eng, "DROP DATABASE IF EXISTS `%s`" % DB) if False else None
ok, err, _ = run("DROP DATABASE IF EXISTS `%s`" % DB)
ok2, err2, _ = run("CREATE DATABASE IF NOT EXISTS `%s`" % DB)
check("B0.1 建临时库", ok2, err2)

for tbl, cols in TABLES.items():
    def _coldef(c):
        if c == "id":
            return "`id` bigint NOT NULL"
        if c == "data_transfer_time":
            return "`%s` datetime NOT NULL" % c
        if c in ("create_time", "update_time"):
            return "`%s` datetime NULL" % c
        if c in ("invitation_name", "settle_date", "remark"):
            return "`%s` varchar(100) NULL" % c
        if c == "settle_status":
            return "`%s` tinyint NULL" % c
        if c in ("agency_commission_id", "rule_id", "parent_id", "advance_id",
                 "commission_id", "card_id"):
            return "`%s` bigint NULL" % c
        return "`%s` int NULL" % c

    coldef = ", ".join(_coldef(c) for c in cols)
    ok, err, _ = run("CREATE TABLE `%s`.`%s` (%s) ENGINE=OLAP UNIQUE KEY(`id`) "
                      "DISTRIBUTED BY HASH(`id`) BUCKETS 3 "
                      "PROPERTIES('replication_num'='1')" % (DB, tbl, coldef), DB)
    check("B0.2 建同构临时表 %s" % tbl, ok, err)

# ---- 跑补数 SQL (逐字相同)
for i, stmt in enumerate([s.strip() for s in BACKFILL_SQL.split(";\n") if s.strip()], 1):
    ok, err, _ = run(stmt, DB)
    check("B1.%d ★ 补数 ALTER #%d 在 Doris 上执行成功" % (i, i), ok, err or stmt[:150])

# ---- DESC 核对
for tbl, want in WANT.items():
    ok, err, rows = run("DESC `%s`.`%s`" % (DB, tbl), DB)
    have = [r[0] for r in rows] if ok else []
    missing = [c for c in want if c not in have]
    check("B2 %s 的 %d 个新列全部落地" % (tbl, len(want)), not missing,
          "missing=%s" % missing if missing else have[-len(want):])

# ---- 收尾
for tbl in TABLES:
    run("DROP TABLE IF EXISTS `%s`.`%s`" % (DB, tbl))
ok, err, _ = run("DROP DATABASE IF EXISTS `%s`" % DB)
check("B3 临时库删干净", ok, err)
ok, err, rows = run("SHOW DATABASES")
dbs = [r[0] for r in rows] if ok else []
check("B3.1 临时库已消失", DB not in dbs, dbs)

print("###JSON###")
print(json.dumps({
    "passed": sum(1 for r in results if r["ok"]),
    "total": len(results),
    "results": results,
}, ensure_ascii=False, separators=(",", ":"), default=str))
