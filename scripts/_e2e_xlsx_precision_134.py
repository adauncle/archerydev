# -*- coding: utf-8 -*-
"""134 dev E2E: 数据导出工单 XLSX 大整数精度 (末几位变 0) —— 真跑 + A/B 对照

关联: docs/changelogs/2026-12-11_sql-export-xlsx-long-int-precision.md
触发工单: 生产 #63 (XLSX 导出, 车辆id/账户id/卡片id 18 位整数末几位变 0; CSV 正常)

本脚本走**真实导出工单路径**: 建测试表 -> 造 SqlExportWorkflow -> do_sql_export()
-> 解 zip -> 读 xlsx -> 与 DB 原始值逐字比对。

通知(邮件/钉钉)被替换成 recorder —— E2E 不应该给真人发邮件。

用法:
    python scripts/_probe_run.py 134 scripts/_e2e_xlsx_precision_134.py 600

退出码: 0 = 全 PASS (修复后); 1 = 有 FAIL (旧代码复现缺陷)
"""
import csv
import io
import os
import zipfile

from openpyxl import load_workbook

from sql.models import Instance, SqlExportWorkflow
from sql.engines import get_engine
import sql.utils.sql_export as se

# ---------------------------------------------------------------- 造数
DB = "archery_xlsx_e2e"
TB = "tmp_xlsx_precision_e2e"
TITLE = "[E2E] xlsx 大整数精度验证"

# 构造值 (形态与生产 #63 一致: 18 位、> 10**15); 不含真实生产数据
REAL = [
    810000000000000101,
    820000000000000102,
    830000000000000103,
    840000000000000104,
]
CARDS = ["9000000000000051", "9000000000000053", "9000000000000054", "9000000000000055"]
PLATES = ["京A00001", "京A00002", "京A12345", "豫B88888"]

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))
    print("%s %-46s %s" % ("PASS" if ok else "FAIL", name, detail))


inst = Instance.objects.get(id=1)  # 134 dev 本机 archery MySQL 8.0.22
eng = get_engine(instance=inst)


def run_sql(db, sql):
    rs = eng.query(db_name=db, sql=sql, max_execution_time=60000)
    if rs.error:
        raise RuntimeError("SQL 失败: %s | %s" % (sql[:120], rs.error))
    return rs


# ---------------------------------------------------------------- E1 建表造数
print("=== E1 准备: 建库建表造数 ===")
run_sql("", "DROP DATABASE IF EXISTS `%s`" % DB)
run_sql("", "CREATE DATABASE `%s` DEFAULT CHARACTER SET utf8mb4" % DB)
run_sql(
    DB,
    """CREATE TABLE `%s` (
        `id` INT NOT NULL AUTO_INCREMENT,
        `plate_no` VARCHAR(32) DEFAULT NULL,
        `vehicle_id` BIGINT DEFAULT NULL,
        `card_no` VARCHAR(32) DEFAULT NULL,
        `card_id` BIGINT DEFAULT NULL,
        `account_id` BIGINT DEFAULT NULL,
        `amount` DECIMAL(20,4) DEFAULT NULL,
        `small_amount` DECIMAL(20,4) DEFAULT NULL,
        `times` INT DEFAULT NULL,
        PRIMARY KEY (`id`)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""" % TB,
)

insert_sql = []
for i, v in enumerate(REAL):
    insert_sql.append(
        "INSERT INTO `%s` (plate_no, vehicle_id, card_no, card_id, account_id, amount, small_amount, times) "
        "VALUES ('%s', %d, '%s', %d, %d, 12345678901234.5678, 1234.5678, %d)"
        % (TB, PLATES[i], v, CARDS[i], v, v, 10 + i)
    )
for s in insert_sql:
    run_sql(DB, s)

rs = run_sql(
    DB,
    "SELECT vehicle_id, card_id, account_id, card_no, amount, times FROM `%s` ORDER BY id" % TB,
)
db_rows = rs.rows
db_big = [tuple(int(r[i]) for i in (0, 1, 2)) for r in db_rows]
check("E1.1 DB 原始值 == 构造值", db_big == [(v, v, v) for v in REAL], str(db_big[0]))
check("E1.2 DB 原始值是 Python int (不是 str/float)",
      all(isinstance(r[0], int) and not isinstance(r[0], bool) for r in db_rows),
      type(db_rows[0][0]).__name__)


# ---------------------------------------------------------------- 通知打桩
NOTIFY_CALLS = []
_real_notify = se.notify_for_sql_export


def _notify_stub(export_id):
    NOTIFY_CALLS.append(export_id)
    return {"mail_status": "stubbed", "dingtalk_status": "stubbed"}


se.notify_for_sql_export = _notify_stub

SQL_TEXT = (
    "SELECT plate_no AS 车牌号, vehicle_id AS 车辆id, card_no AS 卡号, "
    "card_id AS 卡片id, account_id AS 账户id, amount AS 金额, "
    "small_amount AS 小额, times AS 次数 "
    "FROM `%s` ORDER BY id" % TB
)


def run_export(fmt):
    exp = SqlExportWorkflow.objects.create(
        title="%s [%s]" % (TITLE, fmt),
        instance=inst,
        db_name=DB,
        group_id=0,
        group_name="",
        sql_content=SQL_TEXT,
        export_format=fmt,
        max_rows=1000,
        status=2,  # 审批通过
        user_name="archery",
        user_display="E2E",
    )
    ret = se.do_sql_export(exp.id)
    exp.refresh_from_db()
    return exp, ret


def read_xlsx(zip_path):
    with zipfile.ZipFile(zip_path) as zf:
        names = zf.namelist()
        assert len(names) == 1, names
        data = zf.read(names[0])
    tmp = "/tmp/_e2e_inner.xlsx"
    with open(tmp, "wb") as f:
        f.write(data)
    wb = load_workbook(tmp, data_only=True)
    ws = wb.active
    rows = [[c.value for c in r] for r in ws.iter_rows()]
    # 顺便看单元格类型 (数值 vs 文本)
    types = []
    for r in ws.iter_rows(min_row=2, max_row=3):
        types.append([c.data_type for c in r])
    wb.close()
    return rows, types


def read_csv_zip(zip_path):
    with zipfile.ZipFile(zip_path) as zf:
        names = zf.namelist()
        data = zf.read(names[0]).decode("utf-8-sig")
    return list(csv.reader(io.StringIO(data)))


# ---------------------------------------------------------------- E2 xlsx 导出
print("=== E2 XLSX 导出 (真实工单路径) ===")
exp_x, ret_x = run_export("xlsx")
print("do_sql_export 返回:", ret_x)
check("E2.1 导出成功 status=5", exp_x.status == 5, "status=%s" % exp_x.status)
check("E2.2 文件存在", bool(exp_x.file_path) and os.path.exists(exp_x.file_path), exp_x.file_path)
check("E2.3 行数正确", exp_x.row_count == 4, "row_count=%s" % exp_x.row_count)
check("E2.4 通知被调用(已打桩, 不发真人邮件)", len(NOTIFY_CALLS) == 1, str(NOTIFY_CALLS))

xlsx_rows, cell_types = read_xlsx(exp_x.file_path)
print("--- xlsx 读回内容 ---")
for r in xlsx_rows:
    print("   ", r)
print("--- 第2行单元格类型 ---", cell_types[0])

# ---------------------------------------------------------------- E3 ★ 精度
print("=== E3 ★ 精度比对 (核心) ===")
header = xlsx_rows[0]
idx = {name: i for i, name in enumerate(header)}
bad = []
for i, row in enumerate(xlsx_rows[1:]):
    for col in ("车辆id", "卡片id", "账户id"):
        got = row[idx[col]]
        exp_val = REAL[i]
        if str(got) != str(exp_val):
            bad.append((i, col, exp_val, got))
    # 末三位单独看 (直接对应用户报的「后三位都变成0」)
for i, row in enumerate(xlsx_rows[1:]):
    for col in ("车辆id", "卡片id", "账户id"):
        got = str(row[idx[col]])
        exp_v = str(REAL[i])
        if got[-3:] != exp_v[-3:]:
            bad.append(("末三位", i, col, exp_v[-3:], got[-3:]))

for b in bad:
    print("    差异: %s" % (b,))
check("E3.1 大整数逐字相同 (无截断)", not bad, "差异数=%d" % len(bad))

# ---------------------------------------------------------------- E4 卡号/小数值
print("=== E4 卡号 / 小数值 / decimal ===")
card_ok = all(xlsx_rows[1 + i][idx["卡号"]] == CARDS[i] for i in range(4))
check("E4.1 VARCHAR 卡号完好", card_ok)

t_row = cell_types[0]
t_idx = {name: i for i, name in enumerate(header)}
times_type = t_row[t_idx["次数"]]
check("E4.2 小整数仍是数值类型 (能求和)", times_type == "n", "data_type=%s" % times_type)

amt_type = t_row[t_idx["金额"]]
amt_val = xlsx_rows[1][idx["金额"]]
check("E4.3 超限 decimal (18 位有效数字) 写文本且一位不丢",
      amt_type == "s" and str(amt_val) == "12345678901234.5678",
      "data_type=%s val=%r" % (amt_type, amt_val))

small_type = t_row[t_idx["小额"]]
small_val = xlsx_rows[1][idx["小额"]]
check("E4.4 小额 decimal (8 位有效数字) 保持数值且精确",
      small_type == "n" and abs(float(small_val) - 1234.5678) < 1e-9,
      "data_type=%s val=%r" % (small_type, small_val))

# ---------------------------------------------------------------- E5 CSV 对照
print("=== E5 CSV 对照 (CSV 一直是准的) ===")
exp_c, ret_c = run_export("csv")
check("E5.1 CSV 导出成功", exp_c.status == 5, "status=%s" % exp_c.status)
csv_rows = read_csv_zip(exp_c.file_path)
csv_big = [r[idx["车辆id"]] for r in csv_rows[1:]]
check("E5.2 CSV 值 == DB 原始值", csv_big == [str(v) for v in REAL], str(csv_big))
xlsx_big = [str(r[idx["车辆id"]]) for r in xlsx_rows[1:]]
check("E5.3 XLSX 值 == CSV 值", xlsx_big == csv_big, "%s vs %s" % (xlsx_big, csv_big))

# ---------------------------------------------------------------- 汇总
print("=" * 70)
n_pass = sum(1 for _, ok, _ in RESULTS if ok)
n_fail = sum(1 for _, ok, _ in RESULTS if not ok)
print("E2E 结果: %d PASS / %d FAIL" % (n_pass, n_fail))
for name, ok, detail in RESULTS:
    if not ok:
        print("  FAIL: %s  %s" % (name, detail))
print("E2E 工单: xlsx=#%s csv=#%s" % (exp_x.id, exp_c.id))
print("E2E 导出文件: %s | %s" % (exp_x.file_path, exp_c.file_path))
print("E2E 测试库: %s.%s" % (DB, TB))
print("=" * 70)
if n_fail:
    raise SystemExit(1)
print("E2E_RESULT: PASS")
