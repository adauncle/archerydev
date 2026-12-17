#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Python 3.9 兼容性检查 (110 prod = Python 3.9.10 / Django 4.2.30)

背景
----
134 dev 是 Python 3.11 + Django 5.2, 110 prod 是 **Python 3.9.10 + Django 4.2.30**。
本地跑通的代码发到 prod 可能直接 SyntaxError, 所以发版前必须过这道闸。

检查两件事
----------
1. **语法**: `ast.parse(src, feature_version=(3, 9))`
   → 抓出 3.10+ 才有的语法 (match/case、PEP 604 的 `X | Y` 注解、PEP 604 之外的新语法)。
2. **运行时 API**: 3.10/3.11 才新增的标准库 API (itertools.pairwise / int.bit_count /
   dataclasses(slots=True) / zip(strict=True) / asyncio.timeout ...)。

用法
----
    python scripts/check_py39_compat.py                    # 扫默认目标
    python scripts/check_py39_compat.py <目录> [...]        # 指定目录
退出码: 0 = 通过; 1 = 有不兼容项
"""
import ast
import os
import re
import sys

DEFAULT_TARGETS = [
    # 二次开发代码是要发 110 prod 的, 默认就查它 (prod 是 Python 3.9.10 / Django 4.2)
    "sql/extensions",
]

# 3.10 / 3.11 才有的运行时 API → (正则, 说明)
RUNTIME_APIS = [
    (r"\bitertools\.pairwise\b", "itertools.pairwise 是 3.10+"),
    (r"\.bit_count\(\)", "int.bit_count() 是 3.10+"),
    (r"@dataclasses\.dataclass\([^)]*slots\s*=", "dataclass(slots=True) 是 3.10+"),
    (r"\bzip\([^)]*strict\s*=", "zip(strict=True) 是 3.10+"),
    (r"\basyncio\.timeout\b", "asyncio.timeout 是 3.11+"),
    (r"\bExceptionGroup\b", "ExceptionGroup 是 3.11+"),
    (r"\btomllib\b", "tomllib 是 3.11+"),
    (r"\bStrEnum\b", "enum.StrEnum 是 3.11+"),
    (r"\bdatetime\.UTC\b", "datetime.UTC 是 3.11+"),
    (r"\btyping\.Self\b", "typing.Self 是 3.11+"),
    (r"\btyping\.NotRequired\b", "typing.NotRequired 是 3.11+"),
    (r"\btyping\.Required\b", "typing.Required 是 3.11+"),
    (r"\bTypeAliasType\b", "TypeAliasType 是 3.12+"),
    (r"\bGenericAlias\b", "types.GenericAlias 别名用法需人工确认"),
]

# Django 5.x 才有的 API (110 prod = Django 4.2)
# ⚠️ 判据必须写死"真的是 Django 的 Field(...)" —— 否则会把**同名普通函数关键字参数**
#    (RaccoonX 源码里 `def _ct_pg(data, flavor, db_default='postgres')` 这种) 误判成不兼容。
DJANGO5_APIS = [
    (r"models\.CheckConstraint\(\s*condition\s*=", "CheckConstraint(condition=) 是 Django 5.1+, 4.2 要用 check="),
    (r"\bField\([^)]*\bcondition\s*=", "Field(condition=) 是 Django 5.1+, 4.2 要用 check="),
    (r"\bGenerateConstraint\b", "django.db.models.functions.GenerateConstraint 是 Django 5.0+"),
    (r"\bCompositePrimaryKey\b", "CompositePrimaryKey 是 Django 5.2+"),
    (r"\bField\([^)]*\bdb_default\s*=", "Field(db_default=) 是 Django 5.0+"),
    (r"\bGeneratedField\b", "GeneratedField 是 Django 5.0+"),
    (r"\brequest\.headers\b", "确认 Django 4.2 下 request.headers 可用"),
]


def iter_py_files(targets):
    for t in targets:
        if os.path.isfile(t):
            yield t
            continue
        for root, dirs, files in os.walk(t):
            dirs[:] = [d for d in dirs if d not in ("__pycache__", ".git", "node_modules")]
            for fn in files:
                if fn.endswith(".py"):
                    yield os.path.join(root, fn)


def check_syntax(path, src):
    """返回问题列表"""
    problems = []
    # ⚠️ UTF-8 BOM: Python 编译器**接受**带 BOM 的源文件 (按 bytes 读时),
    #    但把文本读成 str 再 ast.parse 会报 U+FEFF 错 → 必须先剥掉, 否则误报。
    #    (RaccoonX 源码里有 5 个文件带 BOM, 全部是误报)
    if src.startswith("\ufeff"):
        src = src[1:]
    try:
        ast.parse(src, filename=path, feature_version=(3, 9))
    except SyntaxError as e:
        problems.append("语法不兼容 Python 3.9: %s (行 %s)" % (e.msg, e.lineno))
    except ValueError as e:
        problems.append("无法按 3.9 解析: %s" % e)
    return problems


def check_regex(path, src, patterns, label):
    problems = []
    lines = src.splitlines()
    for pat, desc in patterns:
        rx = re.compile(pat)
        for i, line in enumerate(lines, 1):
            # 跳过注释行
            st = line.strip()
            if st.startswith("#"):
                continue
            if rx.search(line):
                problems.append("%s: %s (行 %d)" % (label, desc, i))
    return problems


def main():
    targets = sys.argv[1:] or DEFAULT_TARGETS
    files = sorted(iter_py_files(targets))
    if not files:
        print("没有找到待检查的 .py 文件")
        sys.exit(1)

    print("=" * 70)
    print("Python 3.9 / Django 4.2 兼容性检查 (%d 个文件)" % len(files))
    print("=" * 70)

    failed = 0
    for path in files:
        with open(path, "r", encoding="utf-8") as f:
            src = f.read()
        problems = []
        problems += check_syntax(path, src)
        problems += check_regex(path, src, RUNTIME_APIS, "运行时 API")
        problems += check_regex(path, src, DJANGO5_APIS, "Django 版本")
        if problems:
            failed += 1
            print("[FAIL] %s" % path)
            for p in problems:
                print("       - %s" % p)
        else:
            print("[OK]   %s" % path)

    print("-" * 70)
    if failed:
        print("[FAIL] %d / %d 个文件存在 3.9 / Django 4.2 不兼容项" % (failed, len(files)))
        sys.exit(1)
    print("[PASS] 全部 %d 个文件兼容 Python 3.9 + Django 4.2" % len(files))
    sys.exit(0)


if __name__ == "__main__":
    main()
