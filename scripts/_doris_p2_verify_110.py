"""110 prod 发布后只读验证 —— Doris 同步代码上线（不建库对 / 不接生产流量）。

**全程只读**: 不建表、不写库、不执行任何 DDL、不创建任何 DdlSyncPair。
验证目标:
  1. 库对数量与内容未被发布改动（发布只是加字段 + 加代码, 不动业务数据）
  2. 没有任何 Doris 目标的库对（本次授权明确不建库对）
  3. MySQL 老路径行为未变（现有 19 个库对照常走 MySQL 分支）
  4. 新增字段已生效但全为空值（默认值, 业务无感知）
  5. Doris 分支的纯函数可用（不连库, 只验逻辑)

用法: PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell < /tmp/_doris_p2_verify_110.py
环境变量:
  HIST_BEFORE  发布前的 DdlSyncHistory 总数（用于比对有没有新增）
"""
import os
import sys

sys.path.insert(0, os.getcwd())
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "archery.settings")
import django

django.setup()

from sql.extensions.ddl_sync.models import DdlSyncPair, DdlSyncTable, DdlSyncHistory
from sql.extensions.ddl_sync.services import sync_trigger
from sql.models import Instance

FAILS = []


def check(name, ok, msg):
    print("  [%s] %-30s %s" % ("PASS" if ok else "FAIL", name, msg))
    if not ok:
        FAILS.append(name)


HIST_BEFORE = int(os.environ.get("HIST_BEFORE", "-1"))

print("=== 1. 库对规模与内容（发布不能改业务数据）===")
pairs = DdlSyncPair.objects.all()
n = pairs.count()
check("pair-count", n == 19, "库对总数 = %d（发布前 19）" % n)

doris_pairs = [p for p in pairs if p.target_instance.db_type == "doris"]
check("no-doris-pair", len(doris_pairs) == 0,
      "Doris 目标库对数 = %d（本次授权明确不建库对）" % len(doris_pairs))

non_mysql = [p for p in pairs if p.target_instance.db_type != "mysql"]
check("all-target-mysql", len(non_mysql) == 0,
      "所有库对目标仍是 MySQL（非 MySQL 的 %d 个）" % len(non_mysql))

prefix_nonempty = [p.id for p in pairs if (p.target_table_prefix or "").strip()]
check("prefix-empty", not prefix_nonempty,
      "库简称字段全为空（被写过的库对: %s）" % (prefix_nonempty or "无"))

suffix_wrong = [
    (p.id, p.target_table_suffixes) for p in pairs
    if p.target_table_suffixes != "df,di"
]
check("suffix-default", not suffix_wrong,
      "后缀候选字段全是默认值 df,di（异常: %s）" % (suffix_wrong or "无"))

override = [
    (t.pair_id, t.table_name) for t in DdlSyncTable.objects.all()
    if (t.target_table_name or "").strip()
]
check("table-override-empty", not override,
      "表级覆盖字段全为空（异常: %s）" % (override or "无"))

print()
print("=== 2. 没接生产流量（硬判据, 不受平台其它活动干扰）===")
# 2.1 Doris 映射不可能发生过: 转换后的 SQL 里出现 ods_ 前缀表名 = Doris 分支跑过了
doris_rows = [
    h.id for h in DdlSyncHistory.objects.all()
    if "ods_" in (h.transformed_ddl_text or "")
]
check("no-doris-mapping", not doris_rows,
      "同步历史里没有任何 Doris 映射痕迹 (命中: %s)" % (doris_rows[:5] or "无"))

# 2.2 同步历史条数只允许不变或增加 (增加 = 平台其它活动, 不是发布造成的)
hist_now = DdlSyncHistory.objects.count()
if HIST_BEFORE >= 0:
    check("history-no-loss", hist_now >= HIST_BEFORE,
          "DdlSyncHistory 总数 %d（发布前 %d，差值 %+d）" % (
              hist_now, HIST_BEFORE, hist_now - HIST_BEFORE))
else:
    print("  [INFO] 未提供 HIST_BEFORE, 跳过（当前 %d）" % hist_now)

# 2.3 没有任何历史记录指向 Doris 目标库对
doris_pair_ids = list(
    DdlSyncPair.objects.filter(target_instance__db_type="doris")
    .values_list("id", flat=True)
)
doris_hist = (
    list(DdlSyncHistory.objects.filter(pair_id__in=doris_pair_ids)
         .values_list("id", flat=True))
    if doris_pair_ids else []
)
check("no-doris-history", not doris_hist,
      "同步历史里没有指向 Doris 目标库对的记录 (命中: %s)" % (doris_hist[:5] or "无"))

print()
print("=== 3. MySQL 老路径行为未变 ===")
sample = (
    "use hly_billing;\n"
    "-- 业务方常见写法\n"
    "ALTER TABLE `hly_billing`.`consume_flow` ADD COLUMN c1 int;\n"
    "ALTER TABLE `hly_billing`.`consume_flow` ADD INDEX idx_c1 (c1);\n"
)
alters = sync_trigger._extract_all_alters(sample)
tables = [a["table"] for a in alters]
check("mysql-alters-2", len(alters) == 2, "扫出 %d 条 ALTER" % len(alters))
# 注意: tables 为空时 all() 恒真 —— 必须同时断言条数, 否则这条是空串假阳性
check("mysql-table-name",
      len(tables) == 2 and all(t == "consume_flow" for t in tables),
      "表名解析 = %s" % tables)

check("doris-pair-false", not any(sync_trigger._is_doris_pair(p) for p in pairs),
      "19 个库对全部判定为「非 Doris 目标」→ 走 MySQL 老路")

print()
print("=== 4. Doris 分支纯函数可用（不连库）===")
stmts = sync_trigger._extract_doris_statements(
    "ALTER TABLE t1 ADD COLUMN c1 INT NULL COMMENT 'x';"
)
check("doris-parse", len(stmts) == 1 and stmts[0]["kind"] == "add_column",
      "ADD COLUMN 识别 = %s" % (stmts[0]["kind"] if stmts else "无"))

sql, note = sync_trigger._to_doris_add_column(
    "c1 INT, ALGORITHM=INPLACE, LOCK=NONE", "ods_x_t1_df"
)
check("doris-strip", "ALGORITHM" not in sql and "LOCK" not in sql and "c1 INT" in sql,
      "专有子句剥离后 = %s" % sql)

sql2, note2 = sync_trigger._to_doris_delete("WHERE id = 5 LIMIT 1", "ods_x_t1_df")
check("doris-delete-limit", "LIMIT" not in sql2.upper() and "id = 5" in sql2,
      "DELETE LIMIT 剥离后 = %s" % sql2)

cands = sync_trigger._doris_target_candidates.__doc__ is not None
check("doris-fn-present", cands, "Doris 分支函数已在生产代码里就位")

print()
print("=== 5. 新字段已生效 ===")
from django.core.exceptions import FieldDoesNotExist
for model, fname in (
    (DdlSyncPair, "target_table_prefix"),
    (DdlSyncPair, "target_table_suffixes"),
    (DdlSyncTable, "target_table_name"),
):
    try:
        model._meta.get_field(fname)
        check("field-%s" % fname, True, "%s.%s 已生效" % (model.__name__, fname))
    except FieldDoesNotExist:
        check("field-%s" % fname, False,
              "%s.%s 不存在 —— migration 0005 没应用" % (model.__name__, fname))

print()
print("=== 6. 模板能编译（新增的 Doris 字段块不能有语法错）===")
from django.template.loader import get_template
for tpl in ("ddl_sync/pair_form.html", "ddl_sync/pair_detail.html"):
    try:
        get_template(tpl)
        check("tpl-%s" % tpl.split("/")[-1].split(".")[0], True, "%s 编译通过" % tpl)
    except Exception as exc:
        check("tpl-%s" % tpl.split("/")[-1].split(".")[0], False,
              "%s 编译失败: %s" % (tpl, str(exc)[:160]))

print()
if FAILS:
    print("VERIFY_FAILED: %d 项未过 -> %s" % (len(FAILS), FAILS))
    sys.exit(1)
print("VERIFY_ALL_PASS")
