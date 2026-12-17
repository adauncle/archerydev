# -*- coding: utf-8 -*-
"""给 rebuild_list 端点加排序支持 (白名单 ORDER BY, 排序键与展示列同口径)。

二进制精确替换 + 命中数断言 + 编译校验 (views.py 是 CRLF, 必须二进制读写)。

用法: python scripts/_patch_rebuild_sort.py [--dry-run]
"""
import io
import sys

DRY = "--dry-run" in sys.argv
PATH = "sql/extensions/ddl_gh_ost/views.py"

PATCHES = [
    # ---------------------------------------------------------------- 1. docstring 入参
    (
        "    入参:\r\n"
        "        GET ?instance_id=N  必填，archery Instance.id\r\n",
        "    入参:\r\n"
        "        GET ?instance_id=N  必填，archery Instance.id\r\n"
        "        GET ?sort_by=...    可选，排序列（默认 data_free）:\r\n"
        "                              data_free=可清理空间 | size=总大小 | pct=碎片率 | table=库.表\r\n"
        "        GET ?sort_dir=...   可选，asc | desc（默认 desc）\r\n",
        1,
        "docstring 入参",
    ),
    # ---------------------------------------------------------------- 2. 插入排序参数解析
    (
        "    # 直连 MySQL 查 INFORMATION_SCHEMA（不走 Django ORM）\r\n"
        "    import pymysql\r\n",
        "    # ====== 排序参数 (白名单, 绝不把用户输入拼进 SQL) ======\r\n"
        "    ## CUSTOM-MODIFIED: 2026-12-17 @ mavis\r\n"
        "    ## 关联: docs/changelogs/2026-12-17_gh-ost-rebuild-select-pagination-sort.md\r\n"
        "    ##\r\n"
        "    ## 排序键必须与**展示列**同口径:\r\n"
        "    ##   展示列 \"DATA_FREE\" 是 8/25 改过的**真实 free**\r\n"
        "    ##   (ibd_size - DATA_LENGTH - INDEX_LENGTH), 而原 SQL 排的是 `t.DATA_FREE`\r\n"
        "    ##   —— 8.0.22 那个字段是 tablespace 预分配, 严重虚高, 两者不是同一个数。\r\n"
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
        "    order_sql = \", \".join(order_parts)\r\n"
        "\r\n"
        "    # 直连 MySQL 查 INFORMATION_SCHEMA（不走 Django ORM）\r\n"
        "    import pymysql\r\n",
        1,
        "插入排序参数解析",
    ),
    # ---------------------------------------------------------------- 3. ORDER BY 换口径
    (
        "                  AND t.TABLE_TYPE = 'BASE TABLE'\r\n"
        "                ORDER BY t.DATA_FREE DESC\r\n"
        "                LIMIT 200\r\n",
        "                  AND t.TABLE_TYPE = 'BASE TABLE'\r\n"
        "                ORDER BY ''' + order_sql + '''\r\n"
        "                LIMIT 200\r\n",
        1,
        "ORDER BY 换真实口径",
    ),
    # ---------------------------------------------------------------- 4. 响应回显排序
    (
        "        \"instance_id\": instance.id,\r\n"
        "        \"instance_name\": instance.instance_name,\r\n"
        "        \"tables\": tables,\r\n",
        "        \"instance_id\": instance.id,\r\n"
        "        \"instance_name\": instance.instance_name,\r\n"
        "        \"sort_by\": sort_by,\r\n"
        "        \"sort_dir\": sort_dir,\r\n"
        "        \"tables\": tables,\r\n",
        1,
        "响应回显 sort_by/sort_dir",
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
    print("  %s%-22s 命中 %d 次 (期望 %d)" % (status, why, n, expect))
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
if "ORDER BY t.DATA_FREE DESC" in after:
    print("  ❌ 旧 ORDER BY 还在")
    sys.exit(1)
for token in ('sort_fields = {', '"sort_by": sort_by,', 'order_sql = ", ".join(order_parts)'):
    ok = token in after
    print("  %s 新代码在位: %s" % ("✔" if ok else "❌", token))
    if not ok:
        sys.exit(1)
print("  ✔ 旧 ORDER BY 已清除")
