"""134 dev: Doris ALTER 子句能力实测 (临时库临时表, 收尾删干净)

实测项 -> 为 #5233 的 Doris 方言翻译层修复定依据:
  T2a  MODIFY COLUMN 可空->非可空, 表里有 NULL 值      -> 预期失败
  T2b  MODIFY COLUMN 可空->非可空, 表里没有 NULL 值    -> 生产 #5233 的真实场景
  T3   ADD COLUMN ... , ADD INDEX idx (c)               -> MySQL B-tree 索引语义
  T4   ADD COLUMN ... AFTER c                           -> Doris 是否支持列位置
  T5   MODIFY COLUMN 只改 COMMENT
  T6   DROP COLUMN
  T7   ADD COLUMN + ADD COLUMN (多子句, 生产真实形态)
"""
import json

from sql.models import Instance
from sql.engines import get_engine

out = {}

inst = Instance.objects.filter(db_type="doris").first()
out["instance"] = {"id": inst.id, "name": inst.instance_name, "host": inst.host, "port": inst.port}
eng = get_engine(instance=inst)

DB = "archery_probe_ddl"
TBL = "probe_ddl_cap"


def run(sql, db=None):
    try:
        r = eng.query(db_name=db, sql=sql)
    except Exception as exc:
        return {"ok": False, "err": str(exc)[:300]}
    err = getattr(r, "error", None)
    if err:
        return {"ok": False, "err": str(err)[:300]}
    raw = getattr(r, "rows", r)
    rows = [[str(x) for x in row] for row in (raw or [])]
    return {"ok": True, "rows": rows[:20]}


out["create_db"] = run("CREATE DATABASE IF NOT EXISTS `%s`" % DB)
out["create_table"] = run(
    "CREATE TABLE `%s`.`%s` (`id` INT NOT NULL, `c` INT NULL, `b` tinyint NULL) "
    "ENGINE=OLAP DUPLICATE KEY(`id`) DISTRIBUTED BY HASH(`id`) BUCKETS 1 "
    "PROPERTIES('replication_num'='1')" % (DB, TBL)
)
out["insert_with_nulls"] = run(
    "INSERT INTO `%s`.`%s` VALUES (1, 10, NULL), (2, 20, 3), (3, 30, NULL)" % (DB, TBL)
)

# T2a: 有 NULL 值时改 NOT NULL
out["T2a_modify_notnull_with_nulls"] = run(
    "ALTER TABLE `%s`.`%s` MODIFY COLUMN `b` tinyint NOT NULL" % (DB, TBL), DB)

# 清掉 NULL, 复现生产场景 (表里有数据但没有 NULL 值)
out["cleanup_nulls"] = run("UPDATE `%s`.`%s` SET `b` = 0 WHERE `b` IS NULL" % (DB, TBL), DB)
out["count_nulls"] = run("SELECT COUNT(*) FROM `%s`.`%s` WHERE `b` IS NULL" % (DB, TBL), DB)

# T2b: 没有 NULL 值时改 NOT NULL (生产 #5233 的真实场景)
out["T2b_modify_notnull_no_nulls"] = run(
    "ALTER TABLE `%s`.`%s` MODIFY COLUMN `b` tinyint NOT NULL" % (DB, TBL), DB)

# T7: 多 ADD COLUMN (生产真实形态)
out["T7_multi_add_column"] = run(
    "ALTER TABLE `%s`.`%s` ADD COLUMN `a` INT, ADD COLUMN `a2` INT" % (DB, TBL), DB)

# T3: ADD COLUMN + ADD INDEX
out["T3_add_column_plus_index"] = run(
    "ALTER TABLE `%s`.`%s` ADD COLUMN `a3` INT, ADD INDEX `idx_x` (`c`)" % (DB, TBL), DB)

# T4: ADD COLUMN ... AFTER
out["T4_add_column_after"] = run(
    "ALTER TABLE `%s`.`%s` ADD COLUMN `a4` INT AFTER `c`" % (DB, TBL), DB)

# T5: MODIFY COLUMN 只改 COMMENT
out["T5_modify_comment_only"] = run(
    "ALTER TABLE `%s`.`%s` MODIFY COLUMN `b` tinyint NULL COMMENT 'probe'" % (DB, TBL), DB)

# T6: DROP COLUMN
out["T6_drop_column"] = run("ALTER TABLE `%s`.`%s` DROP COLUMN `a4`" % (DB, TBL), DB)

# T8: 生产 #5233 的原始形态 (ADD COLUMN + MODIFY COLUMN NOT NULL 混在一条)
out["T8_prod_shape"] = run(
    "ALTER TABLE `%s`.`%s` ADD COLUMN `a5` INT, "
    "MODIFY COLUMN `b` tinyint NOT NULL DEFAULT 0 COMMENT 'x'" % (DB, TBL), DB)

out["final_desc"] = run("DESC `%s`.`%s`" % (DB, TBL), DB)

# 收尾
out["cleanup_drop_table"] = run("DROP TABLE IF EXISTS `%s`.`%s`" % (DB, TBL))
out["cleanup_drop_db"] = run("DROP DATABASE IF EXISTS `%s`" % DB)

print("###JSON###")
print(json.dumps(out, ensure_ascii=False, separators=(",", ":"), default=str))
