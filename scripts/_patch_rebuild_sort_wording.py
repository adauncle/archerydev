# -*- coding: utf-8 -*-
"""修正 rebuild_list 里一句不准确的注释 (二进制精确替换 + 命中数断言 + 纯 CRLF 不变量)。

背景: 原注释写「8.0.22 那个字段是 tablespace 预分配, 严重虚高」。
      实测 (134 dev, 323 张 InnoDB 表) 该字段取值都是 4MB/5MB 的整数倍,
      相对**整张表的总大小**确实虚高 (workflow_audit: 原始报 5.00MB 空闲,
      而整张表总大小才 0.06MB), 但相对**真实 free**有时反而偏小
      (big_scan: 原始 7.00MB vs 真实 free 10.39MB) —— 「严重虚高」不准确。

用法: python scripts/_patch_rebuild_sort_wording.py [--dry-run]
"""
import io
import sys

DRY = "--dry-run" in sys.argv
PATH = "sql/extensions/ddl_gh_ost/views.py"

OLD = (
    "    ##   —— 8.0.22 那个字段是 tablespace 预分配, 严重虚高, 两者不是同一个数。\r\n"
)
NEW = (
    "    ##   —— 8.0.22 那个字段是 tablespace 预分配痕迹 (取值常是 4MB/5MB 整数倍),\r\n"
    "    ##      相对整张表的总大小虚高, 相对真实 free 有时反而偏小 —— 不是同一个数。\r\n"
)

print("=" * 78)
print("阶段 1: 命中数校验")
print("=" * 78)
raw = io.open(PATH, "rb").read()
text = raw.decode("utf-8")
n = text.count(OLD)
print("  %s命中 %d 次 (期望 1)" % ("OK " if n == 1 else "!! ", n))
if n != 1:
    print("❌ 校验不通过, 未写入")
    sys.exit(1)

if DRY:
    print("\n(dry-run, 未写入)")
    sys.exit(0)

text = text.replace(OLD, NEW, 1)

# 换行结构不变: 仍是**纯 CRLF**
old_lines = raw.count(b"\n")
assert text.count("\n") == text.count("\r\n"), "出现了落单 LF (不是纯 CRLF)"
assert text.count("\r") == text.count("\r\n"), "出现了落单 CR"
assert text.count("\n") - old_lines == NEW.count("\n") - OLD.count("\n"), "行数增量不对"
io.open(PATH, "wb").write(text.encode("utf-8"))
print("  ✔ 已写入")

print()
print("=" * 78)
print("阶段 2: 编译校验 + 复扫")
print("=" * 78)
import py_compile
try:
    py_compile.compile(PATH, doraise=True, cfile="/tmp/_chk.pyc")
    print("  ✔ 语法编译通过")
except Exception as exc:  # noqa: BLE001
    print("  ❌ 编译失败: %s" % exc)
    sys.exit(1)

after = io.open(PATH, encoding="utf-8").read()
if "严重虚高" in after:
    print("  ❌ 旧措辞还在")
    sys.exit(1)
for token in ("tablespace 预分配痕迹", "有时反而偏小"):
    ok = token in after
    print("  %s 新措辞在位: %s" % ("✔" if ok else "❌", token))
    if not ok:
        sys.exit(1)
print("  ✔ 旧措辞已清除")
