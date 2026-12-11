# -*- coding: utf-8 -*-
"""110 prod: 重跑数据导出工单 #63 (通知打桩, 不发邮件/钉钉) + 生产端到端验证

关联: docs/changelogs/2026-12-11_sql-export-xlsx-long-int-precision.md
授权: 产品负责人 2026-12-11 当轮同意「重跑 #63 但不发通知」

做三件事:
  1. 部署校验 —— 确认 prod 上跑的是修复版 _xlsx_cell_value
  2. 重跑 #63 —— do_sql_export(63), 通知函数打桩 (不发邮件/钉钉给申请人)
  3. 生产端到端验证 —— 解开新生成的 zip, 把 xlsx 里的大整数与 DB 原始值**逐行逐列**比对
"""
import io
import os
import zipfile
from decimal import Decimal

from sql.models import SqlExportWorkflow
from sql.engines import get_engine
import sql.utils.sql_export as se

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))
    print("%s %-44s %s" % ("PASS" if ok else "FAIL", name, detail))


# ---------------------------------------------------------------- P1 部署校验
print("=== P1 部署校验 ===")
check("P1.1 有 _xlsx_cell_value (修复版已上线)", hasattr(se, "_xlsx_cell_value"))
check("P1.2 有 _decimal_significant_digits", hasattr(se, "_decimal_significant_digits"))
v = se._xlsx_cell_value(380418490495991810)
check("P1.3 18 位整数 -> 文本", v == "380418490495991810" and isinstance(v, str), repr(v))
v = se._xlsx_cell_value(Decimal("12345678901234.5678"))
check("P1.4 18 位有效数字 Decimal -> 文本", v == "12345678901234.5678", repr(v))
v = se._xlsx_cell_value(999999999999999)
check("P1.5 15 位整数仍是数值", not isinstance(v, str), repr(v))

# ---------------------------------------------------------------- P2 重跑前状态
print("=== P2 重跑前状态 ===")
export = SqlExportWorkflow.objects.get(pk=63)
old_file = export.file_path
print("  id=63 title=%r status=%s fmt=%s inst=%r db=%r" % (
    export.title, export.status, export.export_format,
    export.instance.instance_name, export.db_name))
print("  旧文件: %s (存在=%s, size=%s, row_count=%s)" % (
    old_file, os.path.exists(old_file), export.file_size, export.row_count))
check("P2.1 工单 #63 存在且已完成", export.status == 5, "status=%s" % export.status)
check("P2.2 旧文件仍在 (不删)", os.path.exists(old_file))
old_file_size = export.file_size
old_row_count = export.row_count

# ---------------------------------------------------------------- 通知打桩
NOTIFY = []
_real = se.notify_for_sql_export


def _stub(export_id):
    NOTIFY.append(export_id)
    return {"mail_status": "stubbed", "dingtalk_status": "stubbed"}


se.notify_for_sql_export = _stub

# ---------------------------------------------------------------- P3 重跑
print("=== P3 重跑 do_sql_export(63) ===")
ret = se.do_sql_export(63)
print("  返回:", ret)
export.refresh_from_db()
print("  新文件: %s (size=%s, row_count=%s, finished_at=%s)" % (
    export.file_path, export.file_size, export.row_count, export.finished_at))

check("P3.1 重跑成功 status=5", export.status == 5, "status=%s" % export.status)
check("P3.2 通知被调用但已打桩 (没发邮件/钉钉)", len(NOTIFY) == 1, str(NOTIFY))
check("P3.3 新文件已生成", bool(export.file_path) and os.path.exists(export.file_path), export.file_path)
check("P3.4 行数与重跑前一致", export.row_count == old_row_count,
      "%s vs %s" % (export.row_count, old_row_count))
check("P3.5 旧文件未被覆盖/删除", os.path.exists(old_file) and old_file != export.file_path)

# ---------------------------------------------------------------- P4 逐行逐列比对
print("=== P4 生产端到端: xlsx 值 vs DB 原始值 ===")
with zipfile.ZipFile(export.file_path) as zf:
    inner = [n for n in zf.namelist() if n.endswith(".xlsx")][0]
    data = zf.read(inner)
with zipfile.ZipFile(io.BytesIO(data)) as xz:
    sheet = xz.read("xl/worksheets/sheet1.xml").decode("utf-8", "replace")

# 取第 2 行 (第一条数据行) 的原始 XML, 看存的是文本还是数值
import re

rows_xml = re.findall(r"<row[^>]*>.*?</row>", sheet, re.S)
print("  第2行原始 XML:")
print("   ", rows_xml[1][:700])

# 用 openpyxl 读回全部数据行
from openpyxl import load_workbook

tmp = "/tmp/_prod63_inner.xlsx"
with open(tmp, "wb") as f:
    f.write(data)
wb = load_workbook(tmp, data_only=True)
ws = wb.active
all_rows = [[c.value for c in r] for r in ws.iter_rows()]
header = all_rows[0]
data_rows = all_rows[1:]
wb.close()
print("  表头:", header)
print("  数据行数:", len(data_rows))

# 取 DB 原始值 (同一条 SQL, LIMIT 同量)
eng = get_engine(instance=export.instance)
sql = export.sql_content.rstrip().rstrip(";")
rs = eng.query(db_name=export.db_name, sql=sql, max_execution_time=600000)
db_cols = rs.column_list or []
db_rows = rs.rows or []
print("  DB 行数:", len(db_rows))

ID_COLS = ["车辆id", "卡片id", "账户id"]
id_idx = {c: db_cols.index(c) for c in ID_COLS if c in db_cols}
x_idx = {c: header.index(c) for c in ID_COLS if c in header}
print("  比对列:", id_idx)

diff = 0
checked = 0
for i, (drow, xrow) in enumerate(zip(db_rows, data_rows)):
    for c in ID_COLS:
        if c not in id_idx or c not in x_idx:
            continue
        dv = drow[id_idx[c]]
        xv = xrow[x_idx[c]]
        checked += 1
        if str(xv) != str(dv):
            diff += 1
            if diff <= 5:
                print("    差异 行%d %s: DB=%r XLSX=%r" % (i, c, dv, xv))
check("P4.1 大整数逐行逐列完全一致", diff == 0, "比对 %d 个单元格, 差异 %d" % (checked, diff))
check("P4.2 行数一致", len(db_rows) == len(data_rows), "%s vs %s" % (len(db_rows), len(data_rows)))
check("P4.3 行数 == 工单 row_count", len(data_rows) == export.row_count,
      "%s vs %s" % (len(data_rows), export.row_count))

# 抽样看前 3 行的实际值
for i in range(min(3, len(data_rows))):
    print("  样例行%d:" % i, [data_rows[i][x_idx[c]] for c in ID_COLS if c in x_idx])

# ---------------------------------------------------------------- P5 CSV 对照
print("=== P5 CSV 对照 (CSV 路径未改动, 应仍然准) ===")
csv_tmp = "/tmp/_prod63_csv_check.csv"
se._save_csv(csv_tmp, db_rows[:50], db_cols)
import csv as csv_mod

with open(csv_tmp, "r", encoding="utf-8-sig", newline="") as f:
    crows = list(csv_mod.reader(f))
csv_bad = 0
for i, row in enumerate(crows[1:51]):
    for c in ID_COLS:
        if c in db_cols:
            dv = str(db_rows[i][db_cols.index(c)])
            if row[db_cols.index(c)] != dv:
                csv_bad += 1
check("P5.1 CSV 值仍与 DB 一致", csv_bad == 0, "差异 %d" % csv_bad)

# ---------------------------------------------------------------- 汇总
print("=" * 72)
n_pass = sum(1 for _, ok, _ in RESULTS if ok)
n_fail = sum(1 for _, ok, _ in RESULTS if not ok)
print("生产验证结果: %d PASS / %d FAIL" % (n_pass, n_fail))
for name, ok, detail in RESULTS:
    if not ok:
        print("  FAIL: %s  %s" % (name, detail))
print("新导出文件: %s" % export.file_path)
print("新文件大小: %s bytes (旧文件 %s bytes)" % (export.file_size, old_file_size))
print("旧文件(仍保留): %s" % old_file)
print("=" * 72)
if n_fail:
    raise SystemExit(1)
print("PROD_RESULT: PASS")
