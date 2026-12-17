# -*- coding: utf-8 -*-
"""rebuild_list: 表空间来源表**运行时探测**, 修 prod (MySQL 5.7.44 聚合实现) 的 1109。

背景 (2026-12-17 推 110 prod 时撞出来的既有故障):
  8/25 改碎片率算法时, SQL 写死了 `LEFT JOIN INFORMATION_SCHEMA.INNODB_TABLESPACES`,
  但**不同 MySQL 实现暴露的 I_S 表不一样**:
      134 dev (MySQL 8.0.22)          有 INFORMATION_SCHEMA.INNODB_TABLESPACES
      110 prod (MySQL 5.7.44 聚合实现) 有 INFORMATION_SCHEMA.INNODB_SYS_TABLESPACES
  写死任一个, 另一端都直接 1109 "Unknown table ... in information_schema"
  ⇒ 碎片回收列表在 prod 上从 12-16 发布起就 500 (既有故障, 非本次排序改动引入)。

修法: 运行时探测 —— 挨个试, 用第一个能 `SELECT FILE_SIZE` 的表;
      排序键里的 ibd 来源表达式也跟着变 (排序键必须与展示列同口径);
      两张表都没有 => 降级 (碎片率恒 0), 如实显示"测不出"。

二进制精确替换 + 命中数断言 + 纯 CRLF 不变量 + 编译校验 (views.py 是 CRLF)。

用法: python scripts/_patch_rebuild_tablespace_compat.py [--dry-run]
"""
import io
import sys

DRY = "--dry-run" in sys.argv
PATH = "sql/extensions/ddl_gh_ost/views.py"

PATCHES = [
    # ---------------------------------------------------------------- 1. 插 helper
    (
        "# ===========================================================================\r\n"
        "# CUSTOM-MODIFIED: v0.4.5-alpha 视图 —— 碎片回收 @ 2026-08-06 @ mavis\r\n"
        "# 关联设计: docs/designs/2026-08-05_gh-ost-product-design.html v0.4.5 §5\r\n"
        "# ===========================================================================\r\n",
        "# ===========================================================================\r\n"
        "# CUSTOM-MODIFIED: 12/17 表空间来源表运行时探测 @ mavis\r\n"
        "# 关联: docs/changelogs/2026-12-17_gh-ost-rebuild-list-tablespace-compat.md\r\n"
        "# ===========================================================================\r\n"
        "def _detect_tablespace_table(cur) -> Optional[str]:\r\n"
        "    \"\"\"探测目标 MySQL 暴露的 I_S 表空间表名, 返回第一个能用的。\r\n"
        "\r\n"
        "    不同 MySQL 实现暴露的表**不一样**, 写死表名会让另一端直接报\r\n"
        "    1109 \"Unknown table 'innodb_tablespaces' in information_schema\":\r\n"
        "\r\n"
        "      - 134 dev (MySQL 8.0.22)          -> INFORMATION_SCHEMA.INNODB_TABLESPACES\r\n"
        "      - 110 prod (MySQL 5.7.44 聚合实现) -> INFORMATION_SCHEMA.INNODB_SYS_TABLESPACES\r\n"
        "\r\n"
        "    两张表都有 NAME (= '库/表') 与 FILE_SIZE (= ibd 实际大小) 两列, 语义一致。\r\n"
        "\r\n"
        "    Args:\r\n"
        "        cur: 已打开的 pymysql cursor\r\n"
        "\r\n"
        "    Returns:\r\n"
        "        表名 (字符串); 两张都没有时返回 None (调用方降级: 碎片率恒 0)\r\n"
        "    \"\"\"\r\n"
        "    for candidate in (\"INNODB_TABLESPACES\", \"INNODB_SYS_TABLESPACES\"):\r\n"
        "        try:\r\n"
        "            cur.execute(\r\n"
        "                \"SELECT FILE_SIZE FROM INFORMATION_SCHEMA.%s LIMIT 1\" % candidate\r\n"
        "            )\r\n"
        "            cur.fetchall()\r\n"
        "            return candidate\r\n"
        "        except Exception:  # noqa: BLE001  (表不存在 -> 换下一张)\r\n"
        "            continue\r\n"
        "    return None\r\n"
        "\r\n"
        "\r\n"
        "# ===========================================================================\r\n"
        "# CUSTOM-MODIFIED: v0.4.5-alpha 视图 —— 碎片回收 @ 2026-08-06 @ mavis\r\n"
        "# 关联设计: docs/designs/2026-08-05_gh-ost-product-design.html v0.4.5 §5\r\n"
        "# ===========================================================================\r\n",
        1,
        "插入 _detect_tablespace_table",
    ),
    # ---------------------------------------------------------------- 2. 排序块只留白名单
    (
        "    ## 关联: docs/changelogs/2026-12-17_gh-ost-rebuild-select-pagination-sort.md\r\n"
        "    ##\r\n"
        "    ## 排序键必须与**展示列**同口径:\r\n"
        "    ##   展示列 \"DATA_FREE\" 是 8/25 改过的**真实 free**\r\n"
        "    ##   (ibd_size - DATA_LENGTH - INDEX_LENGTH), 而原 SQL 排的是 `t.DATA_FREE`\r\n"
        "    ##   —— 8.0.22 那个字段是 tablespace 预分配痕迹 (取值常是 4MB/5MB 整数倍),\r\n"
        "    ##      与真实 free 不是同一个数 (时大时小)。\r\n"
        "    ##   实测 (134 dev, 323 张 InnoDB 表): 两种排序的 TOP200 只有 163/200 张相同,\r\n"
        "    ##   真实可清理空间最大的 django_q_task (18.6MB) 在原排序里只排第 11 位。\r\n"
        "    ## => 排序键与展示列不一致 => 点了表头排序, 页面顺序和箭头方向对不上。\r\n"
        "    sort_fields = {\r\n"
        "        # 真实可清理空间 (bytes)\r\n"
        "        \"data_free\": (\r\n"
        "            \"GREATEST(COALESCE(its.FILE_SIZE, t.DATA_LENGTH + t.INDEX_LENGTH) \"\r\n"
        "            \"- t.DATA_LENGTH - t.INDEX_LENGTH, 0)\",\r\n"
        "        ),\r\n"
        "        # 总大小 (bytes)\r\n"
        "        \"size\": (\"(t.DATA_LENGTH + t.INDEX_LENGTH)\",),\r\n"
        "        # 真实碎片率 (%)\r\n"
        "        \"pct\": (\r\n"
        "            \"GREATEST(COALESCE(its.FILE_SIZE, t.DATA_LENGTH + t.INDEX_LENGTH) \"\r\n"
        "            \"- t.DATA_LENGTH - t.INDEX_LENGTH, 0) \"\r\n"
        "            \"/ NULLIF(COALESCE(its.FILE_SIZE, t.DATA_LENGTH + t.INDEX_LENGTH), 0) * 100\",\r\n"
        "        ),\r\n"
        "        # 库.表 名字排序 (两列同方向)\r\n"
        "        \"table\": (\"t.TABLE_SCHEMA\", \"t.TABLE_NAME\"),\r\n"
        "    }\r\n"
        "    sort_by = (request.GET.get(\"sort_by\") or \"data_free\").strip()\r\n"
        "    if sort_by not in sort_fields:\r\n"
        "        sort_by = \"data_free\"\r\n"
        "    sort_dir = (request.GET.get(\"sort_dir\") or \"desc\").strip().lower()\r\n"
        "    if sort_dir not in (\"asc\", \"desc\"):\r\n"
        "        sort_dir = \"desc\"\r\n"
        "    direction = \"ASC\" if sort_dir == \"asc\" else \"DESC\"\r\n"
        "    order_parts = [\"%s %s\" % (expr, direction) for expr in sort_fields[sort_by]]\r\n"
        "    if sort_by != \"table\":\r\n"
        "        # 排序键并列时用 库.表 兜底 => 顺序稳定 (前端分页不会重复行或漏行)\r\n"
        "        order_parts.append(\"t.TABLE_SCHEMA ASC\")\r\n"
        "        order_parts.append(\"t.TABLE_NAME ASC\")\r\n"
        "    order_sql = \", \".join(order_parts)\r\n",
        "    ## 关联: docs/changelogs/2026-12-17_gh-ost-rebuild-select-pagination-sort.md\r\n"
        "    ## 关联: docs/changelogs/2026-12-17_gh-ost-rebuild-list-tablespace-compat.md\r\n"
        "    ##\r\n"
        "    ## 排序键必须与**展示列**同口径:\r\n"
        "    ##   展示列 \"DATA_FREE\" 是 8/25 改过的**真实 free**\r\n"
        "    ##   (ibd_size - DATA_LENGTH - INDEX_LENGTH), 而原 SQL 排的是 `t.DATA_FREE`\r\n"
        "    ##   —— 8.0.22 那个字段是 tablespace 预分配痕迹 (取值常是 4MB/5MB 整数倍),\r\n"
        "    ##      与真实 free 不是同一个数 (时大时小)。\r\n"
        "    ##   实测 (134 dev, 323 张 InnoDB 表): 两种排序的 TOP200 只有 163/200 张相同,\r\n"
        "    ##   真实可清理空间最大的 django_q_task (18.6MB) 在原排序里只排第 11 位。\r\n"
        "    ## => 排序键与展示列不一致 => 点了表头排序, 页面顺序和箭头方向对不上。\r\n"
        "    ##\r\n"
        "    ## ★ 这里只做**白名单校验** (排哪一列 / 什么方向);\r\n"
        "    ##   真正的 ORDER BY 表达式在连上目标 MySQL **之后**才拼 ——\r\n"
        "    ##   因为排序键里的 ibd 来源表要运行时探测 (不同 MySQL 实现暴露的 I_S 表不一样),\r\n"
        "    ##   见 _detect_tablespace_table()。\r\n"
        "    SORT_KEYS = (\"data_free\", \"size\", \"pct\", \"table\")\r\n"
        "    sort_by = (request.GET.get(\"sort_by\") or \"data_free\").strip()\r\n"
        "    if sort_by not in SORT_KEYS:\r\n"
        "        sort_by = \"data_free\"\r\n"
        "    sort_dir = (request.GET.get(\"sort_dir\") or \"desc\").strip().lower()\r\n"
        "    if sort_dir not in (\"asc\", \"desc\"):\r\n"
        "        sort_dir = \"desc\"\r\n"
        "    direction = \"ASC\" if sort_dir == \"asc\" else \"DESC\"\r\n",
        1,
        "排序块只留白名单 (表达式挪到连接后)",
    ),
    # ---------------------------------------------------------------- 3. 动态 SQL
    (
        "            # 8/25 改: LEFT JOIN INNODB_TABLESPACES 拿 FILE_SIZE (ibd 实际大小),\r\n"
        "            #       8.0.22 INFORMATION_SCHEMA.TABLES.DATA_FREE 字段严重虚高\r\n"
        "            #       (返回 tablespace 预分配, 不是真可清理碎片, 误导 DBA 看到 99.3% 假象).\r\n"
        "            #       真实碎片率 = (FILE_SIZE - DATA - INDEX) / FILE_SIZE\r\n"
        "            cur.execute('''\r\n"
        "                SELECT t.TABLE_SCHEMA, t.TABLE_NAME,\r\n"
        "                       t.DATA_FREE, t.DATA_LENGTH, t.INDEX_LENGTH,\r\n"
        "                       COALESCE(its.FILE_SIZE, t.DATA_LENGTH + t.INDEX_LENGTH) AS ibd_size\r\n"
        "                FROM INFORMATION_SCHEMA.TABLES t\r\n"
        "                LEFT JOIN INFORMATION_SCHEMA.INNODB_TABLESPACES its\r\n"
        "                  ON its.NAME = CONCAT(t.TABLE_SCHEMA, '/', t.TABLE_NAME)\r\n"
        "                WHERE t.ENGINE = 'InnoDB'\r\n"
        "                  AND t.TABLE_SCHEMA NOT IN ('mysql', 'information_schema',\r\n"
        "                                           'performance_schema', 'sys')\r\n"
        "                  AND t.TABLE_TYPE = 'BASE TABLE'\r\n"
        "                ORDER BY ''' + order_sql + '''\r\n"
        "                LIMIT 200\r\n"
        "            ''')\r\n",
        "            # 8/25 改: LEFT JOIN <表空间表> 拿 FILE_SIZE (ibd 实际大小),\r\n"
        "            #       8.0.22 INFORMATION_SCHEMA.TABLES.DATA_FREE 字段严重虚高\r\n"
        "            #       (返回 tablespace 预分配, 不是真可清理碎片, 误导 DBA 看到 99.3% 假象).\r\n"
        "            #       真实碎片率 = (FILE_SIZE - DATA - INDEX) / FILE_SIZE\r\n"
        "            #\r\n"
        "            # 12/17 改 (prod 兼容): 表空间表的**名字在不同 MySQL 实现上不一样**, 不能写死 ——\r\n"
        "            #       134 dev (MySQL 8.0.22)          有 INFORMATION_SCHEMA.INNODB_TABLESPACES\r\n"
        "            #       110 prod (MySQL 5.7.44 聚合实现) 有 INFORMATION_SCHEMA.INNODB_SYS_TABLESPACES\r\n"
        "            #       写死任一个, 另一端都直接 1109 \"Unknown table ... in information_schema\"\r\n"
        "            #       => 运行时探测, 用第一个能 SELECT FILE_SIZE 的; 都没有就降级 (碎片率恒 0)。\r\n"
        "            #       关联: docs/changelogs/2026-12-17_gh-ost-rebuild-list-tablespace-compat.md\r\n"
        "            ts_table = _detect_tablespace_table(cur)\r\n"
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
        "            real_free_expr = \"GREATEST(%s - t.DATA_LENGTH - t.INDEX_LENGTH, 0)\" % ibd_expr\r\n"
        "            sort_fields = {\r\n"
        "                # 真实可清理空间 (bytes)\r\n"
        "                \"data_free\": (real_free_expr,),\r\n"
        "                # 总大小 (bytes)\r\n"
        "                \"size\": (\"(t.DATA_LENGTH + t.INDEX_LENGTH)\",),\r\n"
        "                # 真实碎片率 (%)\r\n"
        "                \"pct\": (real_free_expr + \" / NULLIF(%s, 0) * 100\" % ibd_expr,),\r\n"
        "                # 库.表 名字排序 (两列同方向)\r\n"
        "                \"table\": (\"t.TABLE_SCHEMA\", \"t.TABLE_NAME\"),\r\n"
        "            }\r\n"
        "            order_parts = [\"%s %s\" % (expr, direction) for expr in sort_fields[sort_by]]\r\n"
        "            if sort_by != \"table\":\r\n"
        "                # 排序键并列时用 库.表 兜底 => 顺序稳定 (前端分页不会重复行或漏行)\r\n"
        "                order_parts.append(\"t.TABLE_SCHEMA ASC\")\r\n"
        "                order_parts.append(\"t.TABLE_NAME ASC\")\r\n"
        "            order_sql = \", \".join(order_parts)\r\n"
        "            cur.execute('''\r\n"
        "                SELECT t.TABLE_SCHEMA, t.TABLE_NAME,\r\n"
        "                       t.DATA_FREE, t.DATA_LENGTH, t.INDEX_LENGTH,\r\n"
        "                       ''' + ibd_expr + ''' AS ibd_size\r\n"
        "                FROM INFORMATION_SCHEMA.TABLES t\r\n"
        "                ''' + join_sql + '''\r\n"
        "                WHERE t.ENGINE = 'InnoDB'\r\n"
        "                  AND t.TABLE_SCHEMA NOT IN ('mysql', 'information_schema',\r\n"
        "                                           'performance_schema', 'sys')\r\n"
        "                  AND t.TABLE_TYPE = 'BASE TABLE'\r\n"
        "                ORDER BY ''' + order_sql + '''\r\n"
        "                LIMIT 200\r\n"
        "            ''')\r\n",
        1,
        "SQL 改成运行时探测表名",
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
    print("  %s%-28s 命中 %d 次 (期望 %d)" % (status, why, n, expect))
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

# 换行结构不变: 仍是**纯 CRLF** (每个 LF 前面都有 CR, 没有落单的 CR/LF),
# 且行数增量 == 新增行数 (不多不少)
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
if "LEFT JOIN INFORMATION_SCHEMA.INNODB_TABLESPACES its" in after:
    print("  ❌ 写死的表名还在")
    sys.exit(1)
for token in (
    "def _detect_tablespace_table(cur) -> Optional[str]:",
    "ts_table = _detect_tablespace_table(cur)",
    '"INNODB_TABLESPACES", "INNODB_SYS_TABLESPACES"',
    "SORT_KEYS = (\"data_free\", \"size\", \"pct\", \"table\")",
    "real_free_expr = \"GREATEST(%s - t.DATA_LENGTH - t.INDEX_LENGTH, 0)\" % ibd_expr",
):
    ok = token in after
    print("  %s 新代码在位: %s" % ("✔" if ok else "❌", token))
    if not ok:
        sys.exit(1)
print("  ✔ 写死的表名已清除")
