# -*- coding: utf-8 -*-
"""134 dev: Doris 镜像工单 ADD COLUMN 拼两遍 —— 端到端真跑 (三版本对照 + 真 Doris)。

三版本:
    A0  = 809e565^  (2026-12-14 改动**前**) -> 这类 ALTER 整条被跳过
    B   = 809e565   (2026-12-14 改动后 = 当前**生产**版本) -> 拼出 ADD COLUMN ADD COLUMN
    A   = HEAD      (本次修复后) -> 正确

真 Doris 验证 (134 dev Doris 实例):
    1. 建测试表
    2. B 版 SQL -> 期望复现生产错误 no viable alternative at input 'ADD COLUMN ADD'
    3. A 版 SQL -> 期望成功, SHOW COLUMNS 确认列真的加上
    4. DROP 测试表清理

⚠ 134 dev = 唯一真跑场地; 只碰自己建的测试表, 跑完删掉。
"""
import pymysql

from sql.models import Instance

# ===== 生产 wf#5218 的第 2 条语句 (镜像工单 #5275 失败的那条) =====
PROD_ALTER = (
    "ALTER TABLE `enterprise_price_discount_item` "
    "modify COLUMN `service_strategy_id` BIGINT DEFAULT NULL "
    "COMMENT '关联服务费策略ID：折扣按策略挂载' AFTER `pay_mode`, "
    "ADD COLUMN `equity_servicefee_id` BIGINT DEFAULT NULL "
    "COMMENT '关联权益服务费配置信息ID' AFTER `service_strategy_id`, "
    "modify COLUMN `service_fee_discount` VARCHAR(512) DEFAULT NULL "
    "COMMENT '服务费折扣JSON' AFTER `equity_servicefee_id`, "
    "ADD KEY `idx_service_strategy_id` (`service_strategy_id`), "
    "ADD KEY `idx_equity_servicefee_id` (`equity_servicefee_id`)"
)

PROD_TARGET = "ods_accard_enterprise_price_discount_item_df"
TEST_TABLE = "e2e_doris_addcol_dup_test"


def translate(mod, label):
    """用指定版本的翻译层跑一遍, 返回 (kind, sql, note)。"""
    try:
        items = mod._extract_doris_statements(PROD_ALTER)
    except Exception as exc:  # noqa: BLE001
        return label, "EXC", "识别异常: %s" % exc, ""
    if not items:
        return label, "NONE", "", "没识别出语句"
    item = items[0]
    if not item.get("supported") or item.get("kind") != "add_column":
        return label, "SKIP", "", (item.get("reason") or "未支持的语句")
    sql, note = mod._to_doris_add_column(item["coldef"], PROD_TARGET)
    return label, "SQL", sql, note


print("=========== 1. 三版本翻译对照 ===========")
from sql.extensions.ddl_sync.services import sync_trigger as mod_a
from sql.extensions.ddl_sync.services import _ab_sync_trigger_A0 as mod_a0
from sql.extensions.ddl_sync.services import _ab_sync_trigger_B_prod as mod_b

results = {}
for label, mod in (("A0(改动前/809e565^)", mod_a0),
                   ("B(生产版/809e565)", mod_b),
                   ("A(修复后/HEAD)", mod_a)):
    tag, kind, sql, note = translate(mod, label)
    results[label] = (kind, sql, note)
    print("--- %s -> %s" % (label, kind))
    if sql:
        print("    SQL : %s" % sql)
    if note:
        print("    note: %s" % note[:300])

b_sql = results["B(生产版/809e565)"][1]
a_sql = results["A(修复后/HEAD)"][1]
print("### B 版含 'ADD COLUMN ADD COLUMN': %s"
      % ("ADD COLUMN ADD COLUMN" in (b_sql or "").upper()))
print("### A 版含 'ADD COLUMN ADD COLUMN': %s"
      % ("ADD COLUMN ADD COLUMN" in (a_sql or "").upper()))

print("=========== 2. 真 Doris 验证 ===========")
inst = Instance.objects.filter(db_type="doris").order_by("id").first()
user, password = inst.get_username_password()
print("### Doris 实例 = %s:%s (id=%s)" % (inst.host, inst.port, inst.id))
conn = pymysql.connect(
    host=inst.host, port=inst.port, user=user, password=password,
    database="db_test",           # 134 dev 的 Doris 测试库
    charset="utf8mb4", connect_timeout=10, autocommit=True,
)
try:
    with conn.cursor() as cur:
        cur.execute("DROP TABLE IF EXISTS `%s`" % TEST_TABLE)
        cur.execute(
            "CREATE TABLE `%s` ("
            "  `id` BIGINT NOT NULL,"
            "  `service_strategy_id` BIGINT NULL,"
            "  `pay_mode` INT NULL"
            ") DUPLICATE KEY(`id`) DISTRIBUTED BY HASH(`id`) BUCKETS 1 "
            "PROPERTIES (\"replication_num\" = \"1\")" % TEST_TABLE
        )
        print("### 测试表已建: %s" % TEST_TABLE)

        def run_sql(sql, tag):
            real = sql.replace(PROD_TARGET, TEST_TABLE)
            print("--- 执行 %s 的语句:" % tag)
            print("    %s" % real)
            try:
                cur.execute(real)
                print("    => Doris 接受 (OK)")
                return "OK", None
            except Exception as exc:  # noqa: BLE001
                msg = str(exc)
                print("    => Doris 拒绝: %s" % msg.replace("\n", " ")[:300])
                return "ERR", msg

        print("=========== 3. B 版 (生产版) 语句打到 Doris ===========")
        if b_sql:
            b_status, b_err = run_sql(b_sql, "B(生产版)")
        else:
            b_status, b_err = "NONE", None
            print("    (B 版没有生成语句)")

        print("=========== 4. A 版 (修复后) 语句打到 Doris ===========")
        a_status, a_err = run_sql(a_sql, "A(修复后)")

        print("=========== 5. 列落地复核 ===========")
        cur.execute("SHOW COLUMNS FROM `%s`" % TEST_TABLE)
        cols = [r[0] for r in cur.fetchall()]
        print("### 当前列 = %s" % cols)
        has_col = "equity_servicefee_id" in cols
        print("### equity_servicefee_id 已加上: %s" % has_col)

        print("=========== 6. 结论 ===========")
        print("### B(生产版) 在 Doris 上: %s %s"
              % (b_status, (b_err or "")[:160]))
        print("### A(修复后) 在 Doris 上: %s %s"
              % (a_status, (a_err or "")[:160]))
        if b_status == "ERR" and a_status == "OK" and has_col:
            print("### => A/B 对照成立: 生产版被 Doris 拒, 修复版被 Doris 接受且列落地")
        else:
            print("### => !! 对照未成立, 需要排查")
finally:
    with conn.cursor() as cur:
        cur.execute("DROP TABLE IF EXISTS `%s`" % TEST_TABLE)
    conn.close()
    print("### 测试表已清理: %s" % TEST_TABLE)
