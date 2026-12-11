# -*- coding: utf-8 -*-
"""134 dev: 直查 _xlsx_cell_value 对 Decimal 的实际行为 + 部署文件是否含 Decimal 分支"""
import inspect
from decimal import Decimal

import sql.utils.sql_export as se

print("=== 部署文件的 _xlsx_cell_value 源码 ===")
print(inspect.getsource(se._xlsx_cell_value))

print("=== 直接调用 ===")
for v in [
    Decimal("12345678901234.5678"),
    Decimal("15.50"),
    380418490495991810,
]:
    out = se._xlsx_cell_value(v)
    print("  %-30s -> %-30r type=%s" % (repr(v), out, type(out).__name__))

print("=== Decimal 是否命中 isinstance ===")
print("  isinstance(Decimal('1.5'), Decimal) =", isinstance(Decimal("1.5"), Decimal))
print("  isinstance(Decimal('1.5'), int)     =", isinstance(Decimal("1.5"), int))
print("  abs(Decimal('12345678901234.5678')) >= 10**15 =",
      abs(Decimal("12345678901234.5678")) >= 10 ** 15)

print("=== 引擎读回来的 amount 到底是什么 (带中文别名) ===")
from sql.models import Instance
from sql.engines import get_engine

eng = get_engine(instance=Instance.objects.get(id=1))
rs = eng.query(
    db_name="archery_xlsx_e2e",
    sql=("SELECT plate_no AS 车牌号, vehicle_id AS 车辆id, card_no AS 卡号, "
         "card_id AS 卡片id, account_id AS 账户id, amount AS 金额, times AS 次数 "
         "FROM tmp_xlsx_precision_e2e ORDER BY id LIMIT 1"),
    max_execution_time=30000,
)
for name, val in zip(rs.column_list, rs.rows[0]):
    print("  %-8s type=%-10s repr=%r" % (name, type(val).__name__, val))
