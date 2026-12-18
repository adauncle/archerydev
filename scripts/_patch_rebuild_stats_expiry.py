# -*- coding: utf-8 -*-
"""rebuild_list: 查 I_S 前把 information_schema_stats_expiry 设为 0 (强制实时统计)。

背景 (2026-12-17 用户在 110 prod 反馈):
    选中多个表 -> 执行碎片回收 -> 完成后重新拉列表 -> **碎片率还是没更新**
    (回收前后都显示 99.8% / 99.6% ...)

根因: MySQL 8.0 的 INFORMATION_SCHEMA.TABLES 统计默认走**数据字典缓存**,
      `information_schema_stats_expiry` 默认 **86400 秒 (24 小时)**。
      => 回收完 (gh-ost 已把表重写压缩) 后, 列表读到的还是**回收前**的
         DATA_LENGTH / INDEX_LENGTH / TABLE_ROWS, 碎片率看起来一点没变。

      实测 (110 prod instance 5, 同一连接只差这一个 session 变量):
          缓存口径: DATA_LENGTH=98304   TABLE_ROWS=516      -> 碎片率 99.8%
          实时口径: DATA_LENGTH=35209216 TABLE_ROWS=269063  -> 碎片率 16.5%
      且 SHOW TABLE STATUS 显示 Create_time = 回收时刻, Rows = 269063
      => 回收**确实成功了**, 只是列表读的是旧缓存。

修法: 连上目标 MySQL 后立刻 `SET SESSION information_schema_stats_expiry = 0`,
      让 I_S 每次都实时从存储引擎读统计。
      - MySQL 5.7 没有这个变量 => SET 报错就忽略, 5.7 的默认行为保持不变;
      - 这是**会话级**变量, 只影响这一条连接, 不改任何服务器配置。

二进制精确替换 + 命中数断言 + 纯 CRLF 不变量 + 编译校验 (views.py 是 CRLF)。

用法: python scripts/_patch_rebuild_stats_expiry.py [--dry-run]
"""
import io
import sys

DRY = "--dry-run" in sys.argv
PATH = "sql/extensions/ddl_gh_ost/views.py"

PATCHES = [
    (
        "    except Exception as exc:  # noqa: BLE001\r\n"
        "        return JsonResponse({\r\n"
        "            \"ok\": False,\r\n"
        "            \"error\": f\"连 MySQL 失败：{exc}\",\r\n"
        "            \"host\": host, \"port\": port,\r\n"
        "        }, status=500)\r\n"
        "\r\n"
        "    try:\r\n"
        "        with conn.cursor() as cur:\r\n",
        "    except Exception as exc:  # noqa: BLE001\r\n"
        "        return JsonResponse({\r\n"
        "            \"ok\": False,\r\n"
        "            \"error\": f\"连 MySQL 失败：{exc}\",\r\n"
        "            \"host\": host, \"port\": port,\r\n"
        "        }, status=500)\r\n"
        "\r\n"
        "    # ★ 12/17 修: MySQL 8.0 的 INFORMATION_SCHEMA.TABLES 统计默认走**数据字典缓存**,\r\n"
        "    #   information_schema_stats_expiry 默认 **86400 秒 (24 小时)**\r\n"
        "    #   => 碎片回收完成后重新拉列表, 读到的还是**回收前**的 DATA_LENGTH/INDEX_LENGTH,\r\n"
        "    #      碎片率看起来一点没变 (实测 prod instance 5: 缓存口径 99.8% / 实时口径 16.5%,\r\n"
        "    #      而 SHOW TABLE STATUS 显示 Create_time 就是回收时刻、Rows=269063 —— 回收确实成功)。\r\n"
        "    #   设为 0 = 每次都实时从存储引擎读统计。\r\n"
        "    #   - MySQL 5.7 没有这个变量 => SET 报错就忽略, 5.7 行为保持不变;\r\n"
        "    #   - 这是**会话级**变量, 只影响本连接, 不改任何服务器配置。\r\n"
        "    try:\r\n"
        "        with conn.cursor() as _stat_cur:\r\n"
        "            _stat_cur.execute(\"SET SESSION information_schema_stats_expiry = 0\")\r\n"
        "    except Exception:  # noqa: BLE001  (5.7 没这个变量, 忽略即可)\r\n"
        "        pass\r\n"
        "\r\n"
        "    try:\r\n"
        "        with conn.cursor() as cur:\r\n",
        1,
        "查 I_S 前 SET SESSION stats_expiry=0",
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
    print("  %s%-32s 命中 %d 次 (期望 %d)" % (status, why, n, expect))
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
for token in (
    "SET SESSION information_schema_stats_expiry = 0",
    "_stat_cur.execute(\"SET SESSION information_schema_stats_expiry = 0\")",
):
    ok = token in after
    print("  %s 新代码在位: %s" % ("✔" if ok else "❌", token))
    if not ok:
        sys.exit(1)
print("  ✔ 补丁完成")
