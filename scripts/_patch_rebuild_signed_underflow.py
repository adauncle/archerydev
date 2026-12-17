# -*- coding: utf-8 -*-
"""修 1690 (BIGINT UNSIGNED out of range): 排序键里的减法改成**有符号**运算。

背景 (2026-12-17 推 110 prod 后, prod instance 5 拉表 500):
    pymysql.err.InternalError: (1690, "BIGINT UNSIGNED value is out of range in
      '(coalesce(`its`.`FILE_SIZE`, ...) ...")

根因: 12/17 这次把「真实 free = ibd_size - DATA_LENGTH - INDEX_LENGTH」这个减法
      **搬进了 SQL 的 ORDER BY** (原来在 Python 侧做, max(0, ...) 不会溢出)。
      但 FILE_SIZE / DATA_LENGTH / INDEX_LENGTH 三个列都是 **BIGINT UNSIGNED**,
      MySQL 的无符号整数相减在**结果为负**时直接报 1690 (sql_mode 里没有
      NO_UNSIGNED_SUBTRACTION) —— 也就是某张表满足
      **FILE_SIZE < DATA_LENGTH + INDEX_LENGTH** 时就会炸。

      旧代码这个减法在 Python 侧, 所以旧代码在同一个实例上一直正常
      => 这是 12/17 排序改动引入的**回归**, 不是历史故障。

修法: 参与减法的列一律 **CAST(... AS SIGNED)**, 让减法走有符号语义:
      负数不再报错, 由外层 GREATEST(..., 0) 夹到 0 —— 与 Python 侧 max(0, ...) 同义。

最小复现 (134 dev 实测, 与 prod 报错同型):
    旧: GREATEST(COALESCE(CAST(5 AS UNSIGNED),0) - CAST(10 AS UNSIGNED) - 0, 0)
        -> InternalError (1690, "BIGINT UNSIGNED value is out of range")
    新: GREATEST(COALESCE(CAST(5 AS SIGNED),0) - CAST(10 AS SIGNED) - 0, 0)
        -> 0 (不报错)

二进制精确替换 + 命中数断言 + 纯 CRLF 不变量 + 编译校验 (views.py 是 CRLF)。

用法: python scripts/_patch_rebuild_signed_underflow.py [--dry-run]
"""
import io
import sys

DRY = "--dry-run" in sys.argv
PATH = "sql/extensions/ddl_gh_ost/views.py"

PATCHES = [
    (
        "            if ts_table:\r\n"
        "                ibd_expr = \"COALESCE(its.FILE_SIZE, t.DATA_LENGTH + t.INDEX_LENGTH)\"\r\n"
        "                join_sql = (\r\n"
        "                    \"LEFT JOIN INFORMATION_SCHEMA.%s its \"\r\n"
        "                    \"ON its.NAME = CONCAT(t.TABLE_SCHEMA, '/', t.TABLE_NAME)\" % ts_table\r\n"
        "                )\r\n"
        "            else:\r\n"
        "                # 两张表都没有 => 拿不到 ibd 实际大小, 碎片率退化成 0 (如实显示「测不出」)\r\n"
        "                ibd_expr = \"(t.DATA_LENGTH + t.INDEX_LENGTH)\"\r\n"
        "                join_sql = \"\"\r\n"
        "            # 排序键与展示列同口径 (ibd 来源与上面 SELECT 用的是同一个表达式)\r\n"
        "            real_free_expr = \"GREATEST(%s - t.DATA_LENGTH - t.INDEX_LENGTH, 0)\" % ibd_expr\r\n",
        "            if ts_table:\r\n"
        "                # ★ 12/17 修 1690: ibd 尺寸与 DATA/INDEX 一律 **CAST AS SIGNED** ——\r\n"
        "                #   这三个列都是 BIGINT UNSIGNED, 直接相减在\r\n"
        "                #   **FILE_SIZE < DATA_LENGTH+INDEX_LENGTH** 时无符号下溢 =>\r\n"
        "                #   MySQL 报 1690 \"BIGINT UNSIGNED value is out of range\"。\r\n"
        "                #   (prod instance 5 实测踩到; 旧代码这个减法在 Python 侧做, 所以没事)\r\n"
        "                #   改成有符号后负数不再报错, 由外层 GREATEST(..., 0) 夹到 0,\r\n"
        "                #   与 Python 侧 max(0, ...) 同义。\r\n"
        "                ibd_expr = (\r\n"
        "                    \"COALESCE(CAST(its.FILE_SIZE AS SIGNED), \"\r\n"
        "                    \"CAST(t.DATA_LENGTH AS SIGNED) + CAST(t.INDEX_LENGTH AS SIGNED))\"\r\n"
        "                )\r\n"
        "                join_sql = (\r\n"
        "                    \"LEFT JOIN INFORMATION_SCHEMA.%s its \"\r\n"
        "                    \"ON its.NAME = CONCAT(t.TABLE_SCHEMA, '/', t.TABLE_NAME)\" % ts_table\r\n"
        "                )\r\n"
        "            else:\r\n"
        "                # 两张表都没有 => 拿不到 ibd 实际大小, 碎片率退化成 0 (如实显示「测不出」)\r\n"
        "                ibd_expr = (\r\n"
        "                    \"(CAST(t.DATA_LENGTH AS SIGNED) + CAST(t.INDEX_LENGTH AS SIGNED))\"\r\n"
        "                )\r\n"
        "                join_sql = \"\"\r\n"
        "            # 排序键与展示列同口径 (ibd 来源与上面 SELECT 用的是同一个表达式)\r\n"
        "            # ★ 减法两边同样 CAST AS SIGNED —— 见上面的 1690 说明\r\n"
        "            real_free_expr = (\r\n"
        "                \"GREATEST((%s) - CAST(t.DATA_LENGTH AS SIGNED) \"\r\n"
        "                \"- CAST(t.INDEX_LENGTH AS SIGNED), 0)\" % ibd_expr\r\n"
        "            )\r\n",
        1,
        "减法改有符号 (CAST AS SIGNED)",
    ),
]

print("=" * 78)
print("阶段 1: 命中数校验")
print("=" * 78)
raw = io.open(PATH, "rb").read()
text = raw.decode("utf-8")
for old, new, expect, why in PATCHES:
    n = text.count(old)
    status = "OK " if n == expect else "!! "
    print("  %s%-24s 命中 %d 次 (期望 %d)" % (status, why, n, expect))
    if n != expect:
        print("❌ 校验不通过, 未写入")
        sys.exit(1)

if DRY:
    print("\n(dry-run, 未写入)")
    sys.exit(0)

print()
print("=" * 78)
print("阶段 2: 写入")
print("=" * 78)
for old, new, expect, why in PATCHES:
    text = text.replace(old, new, 1)
    print("  ✔ %s" % why)

old_text = raw.decode("utf-8")
old_lines = old_text.count("\n")
assert text.count("\n") == text.count("\r\n"), "出现了落单 LF (不是纯 CRLF)"
assert text.count("\r") == text.count("\r\n"), "出现了落单 CR"
added_lines = sum(new.count("\n") - old.count("\n") for old, new, _, _ in PATCHES)
assert text.count("\n") - old_lines == added_lines, (
    "行数增量 %d != 预期新增 %d" % (text.count("\n") - old_lines, added_lines))
io.open(PATH, "wb").write(text.encode("utf-8"))

print()
print("=" * 78)
print("阶段 3: 编译校验 + 复扫")
print("=" * 78)
import py_compile
try:
    py_compile.compile(PATH, doraise=True, cfile="/tmp/_chk.pyc")
    print("  ✔ 语法编译通过")
except Exception as exc:  # noqa: BLE001
    print("  ❌ 编译失败: %s" % exc)
    sys.exit(1)

after = io.open(PATH, encoding="utf-8").read()
# 旧的无符号减法写法必须已经不在了
for bad in (
    "GREATEST(%s - t.DATA_LENGTH - t.INDEX_LENGTH, 0)",
    'ibd_expr = "COALESCE(its.FILE_SIZE, t.DATA_LENGTH + t.INDEX_LENGTH)"',
):
    if bad in after:
        print("  ❌ 旧写法还在: %s" % bad)
        sys.exit(1)
for token in (
    "CAST(its.FILE_SIZE AS SIGNED)",
    "CAST(t.DATA_LENGTH AS SIGNED)",
    "CAST(t.INDEX_LENGTH AS SIGNED)",
    "GREATEST((%s) - CAST(t.DATA_LENGTH AS SIGNED)",
):
    ok = token in after
    print("  %s 新写法在位: %s" % ("✔" if ok else "❌", token))
    if not ok:
        sys.exit(1)
print("  ✔ 旧的无符号减法已清除")
