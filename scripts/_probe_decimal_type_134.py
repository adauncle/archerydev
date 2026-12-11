# -*- coding: utf-8 -*-
"""134 dev: 查 DECIMAL 列经引擎读回来到底是什么 Python 类型 + openpyxl 对各类型的行为"""
from sql.models import Instance
from sql.engines import get_engine

inst = Instance.objects.get(id=1)
eng = get_engine(instance=inst)

DB = "archery_xlsx_e2e"
TB = "tmp_xlsx_precision_e2e"

print("=== 引擎读回来的原始类型 ===")
rs = eng.query(
    db_name=DB,
    sql="SELECT vehicle_id, amount, times, plate_no FROM `%s` ORDER BY id LIMIT 1" % TB,
    max_execution_time=30000,
)
for name, val in zip(rs.column_list, rs.rows[0]):
    print("  %-12s type=%-10s repr=%r" % (name, type(val).__name__, val))

print("=== 驱动连接器 ===")
print("  MySQLdb 版本:", getattr(__import__("MySQLdb"), "__version__", "?"))

print("=== openpyxl safe_string 对各类型 ===")
from openpyxl.compat import safe_string

from decimal import Decimal

for v in [
    380418490495991810,
    Decimal("12345678901234.5678"),
    Decimal("15.50"),
    12345678901234.5678,
    0.30000000000000004,
    12.34,
]:
    try:
        print("  %-22s -> %r" % (repr(v), safe_string(v)))
    except Exception as e:
        print("  %-22s -> ERR %s" % (repr(v), e))

print("=== 直接 append Decimal / float 到 xlsx 会怎样 ===")
import tempfile, os
from openpyxl import Workbook, load_workbook

with tempfile.TemporaryDirectory() as d:
    p = os.path.join(d, "t.xlsx")
    wb = Workbook()
    ws = wb.active
    ws.append(["dec_exact", "dec_small", "float_big", "float_ugly"])
    ws.append([Decimal("12345678901234.5678"), Decimal("15.50"), 12345678901234.5678, 0.30000000000000004])
    wb.save(p)
    wb2 = load_workbook(p)
    ws2 = wb2.active
    for r in ws2.iter_rows(min_row=2):
        for c in r:
            print("  %-10s type=%-8s value=%r" % (c.coordinate, c.data_type, c.value))
    wb2.close()
