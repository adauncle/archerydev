# -*- coding: utf-8 -*-
"""数据导出工单 XLSX —— 大整数精度丢失 (末几位变 0) 单测

关联: docs/changelogs/2026-12-11_sql-export-xlsx-long-int-precision.md

触发工单: 生产 #63 (XLSX 导出, 车辆id/账户id/卡片id 18 位整数末几位变 0; CSV 正常)

根因: openpyxl 写数值时用 "%.16g" % value, 超过 16 位有效数字的整数被截断
      (810000000000000101 -> '8.100000000000001e+17')。
修法: 超出 Excel 数值精度 (10**15) 的整数/Decimal 以**文本**写入。

覆盖:
A. `_xlsx_cell_value()` 判定
B. ★ 真写 XLSX 再真读回来 —— 18 位整数逐字相同; 对照组 (openpyxl 原始写法) 必须被截断
C. ★ CSV 路径不受影响
D. `_save_format_file()` 走 xlsx 分支 (zip 里的 xlsx 解出来值完整)
"""
import csv
import io
import os
import tempfile
import zipfile
from decimal import Decimal
from types import SimpleNamespace

import pytest

from sql.utils.sql_export import (
    _EXCEL_EXACT_INT_LIMIT,
    _decimal_significant_digits,
    _save_csv,
    _save_format_file,
    _save_xlsx,
    _xlsx_cell_value,
)

# 构造的 18 位整数 (形态与生产 #63 一致: 18 位、> 10**15); 不含真实生产数据
REAL_VALUES = [
    810000000000000101,
    820000000000000102,
    830000000000000103,
    840000000000000104,
]

COLUMNS = ["车牌号", "车辆id", "卡号", "卡片id"]


def _rows():
    return [
        ["京A00001", REAL_VALUES[0], "9000000000000051", 820000000000000108],
        ["京A00002", REAL_VALUES[1], "9000000000000052", 830000000000000109],
    ]


# ===========================================================================
# A. 判定
# ===========================================================================
def test_xlsx_value_long_int_becomes_text():
    """★ 18 位整数 -> 文本。"""
    v = _xlsx_cell_value(810000000000000101)
    assert v == "810000000000000101"
    assert isinstance(v, str)


def test_xlsx_value_negative_long_int_becomes_text():
    v = _xlsx_cell_value(-810000000000000101)
    assert v == "-810000000000000101"


def test_xlsx_value_15_digit_int_stays_number():
    """★ 15 位及以下保持数值 (单价/次数等仍然可以求和)。"""
    for v in (15, 0, -1, 999999999999999):
        out = _xlsx_cell_value(v)
        assert out == v
        assert not isinstance(out, str)


def test_xlsx_value_threshold_boundary():
    """★ 阈值边界: 10**15 - 1 保持数值, 10**15 转文本。"""
    assert _xlsx_cell_value(_EXCEL_EXACT_INT_LIMIT - 1) == _EXCEL_EXACT_INT_LIMIT - 1
    assert _xlsx_cell_value(_EXCEL_EXACT_INT_LIMIT) == str(_EXCEL_EXACT_INT_LIMIT)


def test_xlsx_value_bool_not_treated_as_int():
    """★ bool 是 int 的子类, 必须先判。"""
    assert _xlsx_cell_value(True) is True
    assert _xlsx_cell_value(False) is False


def test_xlsx_value_none_becomes_empty_string():
    assert _xlsx_cell_value(None) == ""


def test_xlsx_value_decimal_long_becomes_text():
    """★ Decimal 精确, 但 openpyxl 同样会 %.16g -> 超限转文本。"""
    v = _xlsx_cell_value(Decimal("810000000000000101"))
    assert v == "810000000000000101"
    assert isinstance(v, str)


def test_xlsx_value_small_decimal_stays_number():
    v = _xlsx_cell_value(Decimal("15.50"))
    assert v == Decimal("15.50")
    assert not isinstance(v, str)


def test_xlsx_value_decimal_many_digits_small_magnitude_becomes_text():
    """★ 量级小但有效数字多 —— 同样存不下 (E2E 实测踩出来的)。

    DECIMAL(20,4) 的 12345678901234.5678 量级只有 1.2e13 (小于 10**15),
    但有效数字 18 位 —— 存成数值会被 %.16g 截成 12345678901234.57, 4 位小数丢 2 位。
    """
    v = _xlsx_cell_value(Decimal("12345678901234.5678"))
    assert v == "12345678901234.5678"
    assert isinstance(v, str)


def test_xlsx_value_decimal_16_sig_digits_becomes_text():
    """★ 16 位有效数字 -> 文本 (超过 Excel 的 15 位上限)。"""
    v = _xlsx_cell_value(Decimal("123456789012.3456"))
    assert v == "123456789012.3456"
    assert isinstance(v, str)


def test_xlsx_value_decimal_15_sig_digits_stays_number():
    """★ 15 位有效数字 -> 保持数值 (正好在 Excel 上限内)。"""
    v = _xlsx_cell_value(Decimal("1234567890.12345"))
    assert not isinstance(v, str)
    assert v == Decimal("1234567890.12345")


def test_xlsx_value_decimal_trailing_zeros_not_counted():
    """★ 小数末尾的 0 不是有效数字 —— 15.50 只有 3 位有效数字。"""
    assert _decimal_significant_digits(Decimal("15.50")) == 3
    assert _decimal_significant_digits(Decimal("100")) == 1
    assert _decimal_significant_digits(Decimal("0.0000001")) == 1
    assert _decimal_significant_digits(Decimal("12345678901234.5678")) == 18


def test_xlsx_value_long_non_integral_float_becomes_text():
    """★ 超限(>= 10**15)的非整数 float -> 文本 (repr 保留 Python 实际持有的值)。"""
    v = _xlsx_cell_value(1.2345678901234568e15)
    assert isinstance(v, str)
    assert v == repr(1.2345678901234568e15)


def test_xlsx_value_float_below_limit_stays_number():
    """★ 未超限的 float 保持数值。

    刻意不做「按有效数字位数」判定: 0.30000000000000004 这种计算出来的
    double 会被判成 17 位有效数字 -> 文本, 反而让普通浮点列不能求和。
    float 的精度在读库阶段就已经丢过了, 这里只保证不被 Excel 二次截断。
    """
    v = _xlsx_cell_value(12345678901234.5678)
    assert not isinstance(v, str)
    v2 = _xlsx_cell_value(0.30000000000000004)
    assert not isinstance(v2, str)
    assert v2 == 0.30000000000000004


def test_xlsx_value_long_float_becomes_text():
    """★ 超限且是整数值的 float -> 文本 (至少不被 openpyxl 二次截断)。

    注意: float 8.100000000000001e17 的**精确**整数值是 810000000000000128
    (不是 openpyxl 截断出来的 810000000000000100 —— 那个形态恰恰是缺陷本身),
    所以这里断言的是 int(value) 的精确值。
    """
    src = 8.100000000000001e17
    v = _xlsx_cell_value(src)
    assert v == str(int(src)) == "810000000000000128"
    assert isinstance(v, str)


def test_xlsx_value_small_float_stays_number():
    v = _xlsx_cell_value(15.5)
    assert v == 15.5


def test_xlsx_value_string_untouched():
    """★ 字符串原样 (VARCHAR 列的 ID 本来就走文本, 一直没问题)。"""
    v = _xlsx_cell_value("9000000000000051")
    assert v == "9000000000000051"


# ===========================================================================
# B. 真写 XLSX 再真读回来
# ===========================================================================
def _read_xlsx_col(path, col_idx, row_count):
    from openpyxl import load_workbook
    wb = load_workbook(path, read_only=True, data_only=True)
    ws = wb.active
    vals = []
    for i, row in enumerate(ws.iter_rows(values_only=True)):
        if i == 0:
            continue
        if len(row) > col_idx:
            vals.append(row[col_idx])
        if len(vals) >= row_count:
            break
    wb.close()
    return vals


def test_xlsx_long_int_roundtrip_preserved():
    """★ 正题: 写出去再读回来, 18 位整数**逐字相同**。"""
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "t.xlsx")
        _save_xlsx(path, _rows(), COLUMNS)
        got = _read_xlsx_col(path, 1, 2)   # 车辆id 列
        assert [str(g) for g in got] == [str(v) for v in REAL_VALUES[:2]], got


def test_xlsx_control_old_behavior_would_truncate():
    """★ 对照组: openpyxl 原始写法 (直接 append 原值) **必须**被截断 —— 证明缺陷真实存在。"""
    from openpyxl import Workbook
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "old.xlsx")
        wb = Workbook()
        ws = wb.active
        ws.append(COLUMNS)
        for row in _rows():
            ws.append(row)
        wb.save(path)
        got = _read_xlsx_col(path, 1, 2)
        assert [str(g) for g in got] != [str(v) for v in REAL_VALUES[:2]]
        # 截断的形态: 末位被舍成 0 (18 位 -> 16 位有效数字)
        assert str(got[0]) != str(REAL_VALUES[0])


def test_xlsx_small_numbers_stay_numeric():
    """★ 单价/次数这类小数值仍然是数值类型 (能求和)。"""
    from openpyxl import load_workbook
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "t2.xlsx")
        _save_xlsx(path, [["a", 15, 46, 690]], ["x", "单价", "次数", "金额"])
        wb = load_workbook(path)
        ws = wb.active
        assert ws.cell(row=2, column=2).value == 15
        assert ws.cell(row=2, column=3).value == 46
        assert ws.cell(row=2, column=4).value == 690
        wb.close()


def test_xlsx_decimal_money_roundtrip_preserved():
    """★ DECIMAL 金额多位小数 -> 文本, 4 位小数一个不丢。"""
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "t3.xlsx")
        _save_xlsx(path, [[Decimal("12345678901234.5678")]], ["金额"])
        got = _read_xlsx_col(path, 0, 1)
        assert str(got[0]) == "12345678901234.5678", got


def test_xlsx_decimal_control_old_behavior_would_truncate():
    """★ 对照组: 直接 append Decimal 会被 %.16g 截掉小数位。"""
    from openpyxl import Workbook
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "old2.xlsx")
        wb = Workbook()
        ws = wb.active
        ws.append(["金额"])
        ws.append([Decimal("12345678901234.5678")])
        wb.save(path)
        got = _read_xlsx_col(path, 0, 1)
        assert str(got[0]) != "12345678901234.5678"
        assert str(got[0]) == "12345678901234.57", got


# ===========================================================================
# C. CSV 不受影响
# ===========================================================================
def test_csv_long_int_unchanged():
    """★ CSV 一直是准的 (csv.writer -> str(v)), 修复不能碰坏它。"""
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "t.csv")
        _save_csv(path, _rows(), COLUMNS)
        with io.open(path, "r", encoding="utf-8-sig", newline="") as f:
            rows = list(csv.reader(f))
        assert rows[0] == COLUMNS
        assert rows[1][1] == str(REAL_VALUES[0])
        assert rows[2][1] == str(REAL_VALUES[1])


def test_csv_and_xlsx_now_agree():
    """★ 同一份数据, CSV 与 XLSX 读出来的值必须一致。"""
    with tempfile.TemporaryDirectory() as d:
        cpath = os.path.join(d, "c.csv")
        xpath = os.path.join(d, "x.xlsx")
        _save_csv(cpath, _rows(), COLUMNS)
        _save_xlsx(xpath, _rows(), COLUMNS)
        with io.open(cpath, "r", encoding="utf-8-sig", newline="") as f:
            csv_rows = list(csv.reader(f))
        xlsx_rows = _read_xlsx_col(xpath, 1, 2)
        # 逐行逐列对齐比 (csv_rows 是整行, xlsx_rows 是单列)
        csv_col = [row[1] for row in csv_rows[1:3]]
        assert csv_col == [str(v) for v in xlsx_rows]
        # 表头也要一致
        assert csv_rows[0] == COLUMNS


# ===========================================================================
# D. _save_format_file 走 xlsx 分支
# ===========================================================================
def test_save_format_file_xlsx_zip_contains_intact_values():
    """★ zip 包里的 xlsx 解出来, 大整数完好。"""
    export = SimpleNamespace(db_name="hly_accesscard", export_format="xlsx")
    with tempfile.TemporaryDirectory() as d:
        zip_name = _save_format_file(export, _rows(), COLUMNS, d)
        zip_path = os.path.join(d, zip_name)
        assert zip_name.endswith(".zip")
        with zipfile.ZipFile(zip_path) as zf:
            names = zf.namelist()
            assert len(names) == 1 and names[0].endswith(".xlsx")
            data = zf.read(names[0])
        inner = os.path.join(d, "inner.xlsx")
        with open(inner, "wb") as f:
            f.write(data)
        got = _read_xlsx_col(inner, 1, 2)
        assert [str(g) for g in got] == [str(v) for v in REAL_VALUES[:2]], got


def test_save_format_file_csv_zip_unchanged():
    export = SimpleNamespace(db_name="hly_accesscard", export_format="csv")
    with tempfile.TemporaryDirectory() as d:
        zip_name = _save_format_file(export, _rows(), COLUMNS, d)
        zip_path = os.path.join(d, zip_name)
        with zipfile.ZipFile(zip_path) as zf:
            names = zf.namelist()
            data = zf.read(names[0]).decode("utf-8-sig")
        rows = list(csv.reader(io.StringIO(data)))
        assert rows[1][1] == str(REAL_VALUES[0])
