# -*- coding: utf-8 -*-
"""更正"prod 碎片回收列表从 12-16 起就坏了"这个**错误结论**。

订正依据 (prod 近 7 天 gunicorn 访问日志, 22 次 /gh_ost/rebuild/list/ 调用):
  instance=5 -> status=200  x21   (最近一次 12-17 16:05:25, 在发布前 15 分钟)
  instance=1 -> status=302  x1     (未登录跳登录)
  => **零 500**。prod 上实际在用的实例 (instance 5) 的目标 MySQL **有**
     INNODB_TABLESPACES, 旧代码一直正常。
  => 准确结论: 1109 是「**目标 MySQL 实现**」相关, 不是「prod 整体坏」。
     实测存在两种 MySQL:
       暴露 INNODB_TABLESPACES 的      -> 旧代码正常 (dev 目标库 / prod instance 5 目标库)
       只暴露 INNODB_SYS_TABLESPACES 的 -> 旧代码 1109 (prod 本机 127.0.0.1:3306 聚合 MySQL)

改 3 个文件:
  1) docs/changelogs/2026-12-17_gh-ost-rebuild-list-tablespace-compat.md  (LF)
  2) docs/changelogs/2026-12-17_gh-ost-rebuild-select-pagination-sort.md (LF)
  3) agent MEMORY.md                                                     (CRLF)

用法: python scripts/_correct_prod_impact_wording.py
"""
import io
import os
import sys

REPO = "."

DOC1 = "docs/changelogs/2026-12-17_gh-ost-rebuild-list-tablespace-compat.md"
DOC2 = "docs/changelogs/2026-12-17_gh-ost-rebuild-select-pagination-sort.md"
MEM = r"C:\Users\hly\.minimax\agents\mavis\memory\MEMORY.md"

# ---------------------------------------------------------------- doc1
DOC1_PATCHES = [
    # --- §1 症状
    (
        "110 prod 上打开碎片回收选表页 `/gh_ost/rebuild/select/`，点「拉取表列表」→ 后端 500：\n"
        "\n"
        "```\n"
        "pymysql.err.InternalError: (1109, \"Unknown table 'innodb_tablespaces' in information_schema\")\n"
        "```\n"
        "\n"
        "⇒ **prod 的碎片回收列表根本拉不出来**（选表页第 2 步一直是空的）。\n",
        "**当目标 MySQL 不暴露 `INNODB_TABLESPACES` 时**，碎片回收选表页点「拉取表列表」→ 后端 500：\n"
        "\n"
        "```\n"
        "pymysql.err.InternalError: (1109, \"Unknown table 'innodb_tablespaces' in information_schema\")\n"
        "```\n"
        "\n"
        "⇒ 该实例的表列表根本拉不出来（选表页第 2 步一直是空的）。\n"
        "\n"
        "实测存在**两种 MySQL 实现**（详见 §2）—— 暴露 `INNODB_TABLESPACES` 的目标库正常，\n"
        "只暴露 `INNODB_SYS_TABLESPACES` 的目标库 1109。\n",
        1,
        "§1 症状",
    ),
    # --- §2.1 影响面
    (
        "### 2.1 这个故障从什么时候开始\n"
        "\n"
        "**不是本次排序改动引入的**。prod 上 12-16 发布的那版文件\n"
        "（md5 `99e0773b1712f8664b5d3ade8d11653c`，2026-12-16 16:36 上线）里\n"
        "**已经带这个 JOIN**（3 处），且 `sort_by` 出现 **0** 次 —— 即写死的表名是 8/25 带进去的，\n"
        "12-16 那次发布原样带上了 prod。\n"
        "\n"
        "直接验证（prod 上跑**改前**那份 SQL）：\n"
        "\n"
        "```\n"
        "SELECT ... FROM INFORMATION_SCHEMA.TABLES t\n"
        "LEFT JOIN INFORMATION_SCHEMA.INNODB_TABLESPACES its ON ...\n"
        "  -> InternalError: (1109, \"Unknown table 'innodb_tablespaces' in information_schema\")\n"
        "```\n"
        "\n"
        "⇒ **prod 的碎片回收列表从 12-16 发布起就是坏的**，此前没人报是因为这个页面在 prod 上用得少。\n",
        "### 2.1 影响面到底有多大（prod 访问日志实测）\n"
        "\n"
        "写死的表名是 8/25 引进的，12-16 那次发布原样带上了 prod —— 但**这不是「prod 整体坏」**。\n"
        "\n"
        "prod 近 7 天的 gunicorn 访问日志里，`/gh_ost/rebuild/list/` 一共 **22 次调用**：\n"
        "\n"
        "| instance | status | 次数 |\n"
        "|---|---|---|\n"
        "| 5（prod core for etc变更） | 200 | **21** |\n"
        "| 1 | 302 | 1（未登录跳登录） |\n"
        "\n"
        "⇒ **零 500**。prod 上实际在用的那个实例（instance 5）的目标 MySQL **有**\n"
        "`INNODB_TABLESPACES`，旧代码一直正常跑（最近一次 12-17 16:05:25，在本次发布前 15 分钟）。\n"
        "\n"
        "⇒ 准确的结论是：**1109 是「目标 MySQL 实现」相关的问题**，不是「prod 整体坏」。\n"
        "实测的两种 MySQL：\n"
        "\n"
        "- 暴露 `INNODB_TABLESPACES` 的（dev 目标库、prod instance 5 的目标库）→ 旧代码正常；\n"
        "- 只暴露 `INNODB_SYS_TABLESPACES` 的（prod 本机 127.0.0.1:3306，实测 1529 张表、\n"
        "  schema 名带实例号，是聚合实现）→ 旧代码 1109。\n"
        "\n"
        "「改前」那份 SQL 在 prod 本机这个聚合 MySQL 上确实报 1109\n"
        "（探针 `scripts/_probe_110_is_compat.py` §3 实测）。\n"
        "\n"
        "⇒ 本次修复的价值 = 让 SQL **不再依赖具体实现**，两种都能跑（行为只增不减）。\n",
        1,
        "§2.1 影响面",
    ),
    # --- §3 判据表
    (
        "| 110 prod（5.7.44 聚合） | **1109 500** | 运行时探测 → 选中 `INNODB_SYS_TABLESPACES`，能跑 |\n",
        "| 目标库不暴露 `INNODB_TABLESPACES`（实测 prod 本机聚合 MySQL） | **1109 500** | 运行时探测 → 选中 `INNODB_SYS_TABLESPACES`，能跑 |\n"
        "| 目标库暴露 `INNODB_TABLESPACES`（实测 prod instance 5 的目标库） | 正常 | 运行时探测 → 仍选中 `INNODB_TABLESPACES`，行为不变 |\n",
        1,
        "§3 判据表",
    ),
    # --- §6 影响面
    (
        "- dev 行为**完全不变**（探测到的还是 `INNODB_TABLESPACES`）；\n"
        "- prod 从\"整个列表 500\"变成\"能正常出列表\"。\n",
        "- dev 行为**完全不变**（探测到的还是 `INNODB_TABLESPACES`）；\n"
        "- 对**原本能跑**的目标库行为完全不变（prod instance 5 不受影响）；\n"
        "- 对**不暴露该表**的目标库：从 500 变成能正常出列表。\n",
        1,
        "§6 影响面",
    ),
    # --- §5.1 前言
    (
        "脚本：`scripts/_probe_110_rebuild_sort_preflight.py` —— 在 prod 上跑，\n"
        "MySQL 落点用 monkeypatch 指向 **prod 本机 Archery 元数据库**（不是任何业务库），\n"
        "**不建账号、不写 session、不触发工单**。\n",
        "脚本：`scripts/_probe_110_rebuild_sort_preflight.py` —— 在 prod 上跑，\n"
        "MySQL 落点用 monkeypatch 指向 **prod 本机 Archery 元数据库**（不是任何业务库），\n"
        "**不建账号、不写 session、不触发工单**。\n"
        "\n"
        "> 这个落点恰好就是「不暴露 `INNODB_TABLESPACES`」的那种实现 ⇒\n"
        "> 预检跑通 = **修复真的在坏的那种实现上验证过**，不是只验了没坏的那个。\n",
        1,
        "§5.1 前言",
    ),
]

# ---------------------------------------------------------------- doc2
DOC2_PATCHES = [
    (
        "prod 的 MySQL 5.7.44 暴露的 I_S 表跟 dev 的 8.0.22 **不一样** ⇒ 8/25 写死的\n"
        "`INNODB_TABLESPACES` 在 prod 上报 1109，\n"
        "**碎片回收列表从 12-16 发布起就是坏的**（不是本次排序改动引入的）。\n"
        "\n"
        "本批发布**连带修掉**它（改成运行时探测表空间表名），详见\n"
        "`docs/changelogs/2026-12-17_gh-ost-rebuild-list-tablespace-compat.md`。\n",
        "写死的 `INFORMATION_SCHEMA.INNODB_TABLESPACES`（8/25 引入）在**不暴露这张表**的目标 MySQL 上\n"
        "会报 1109 —— prod 本机那个聚合实现的 MySQL 就是这种（不是本次排序改动引入的）。\n"
        "\n"
        "影响面按 prod 访问日志实测：近 7 天 `/gh_ost/rebuild/list/` 共 22 次调用\n"
        "（instance 5 → 200 ×21，instance 1 → 302 ×1），**零 500** ⇒ prod 上实际在用的实例\n"
        "一直是好的，本批发布**没有修复一个「prod 整体坏」的故障**。\n"
        "\n"
        "本批发布**顺带把 SQL 改成不依赖具体实现**（运行时探测表空间表名），两种实现都能跑，\n"
        "行为只增不减。详见\n"
        "`docs/changelogs/2026-12-17_gh-ost-rebuild-list-tablespace-compat.md`。\n",
        1,
        "§8.1",
    ),
]

# ---------------------------------------------------------------- memory
MEM_PATCHES = [
    (
        "  ⇒ 写死任一个，另一端都直接 `1109 Unknown table ... in information_schema`\r\n"
        "  ⇒ **prod 的碎片回收列表从 12-16 发布起就 500**，dev 一直正常所以没人发现。\r\n"
        "  修法：挨个试 `SELECT FILE_SIZE FROM INFORMATION_SCHEMA.<候选> LIMIT 1`，用第一个能用的；都没有就降级。\r\n",
        "  ⇒ 写死任一个，另一端都直接 `1109 Unknown table ... in information_schema`。\r\n"
        "  ⇒ ★ **但这不是「prod 整体坏」**：按 prod 近 7 天访问日志实测，`/gh_ost/rebuild/list/` 共 22 次调用\r\n"
        "  （instance 5 → 200 ×21、instance 1 → 302 ×1），**零 500** —— prod 上实际在用的实例的目标库\r\n"
        "  **有** `INNODB_TABLESPACES`，旧代码一直正常。\r\n"
        "  ⇒ 准确说法：**1109 是「目标 MySQL 实现」相关**，只在不暴露该表的目标库上发生。\r\n"
        "  修法：挨个试 `SELECT FILE_SIZE FROM INFORMATION_SCHEMA.<候选> LIMIT 1`，用第一个能用的；都没有就降级。\r\n",
        1,
        "MEMORY 事实更正",
    ),
]


def apply(path, patches, newline):
    raw = io.open(path, "rb").read()
    text = raw.decode("utf-8")
    for old, new, expect, why in patches:
        n = text.count(old)
        if n != expect:
            print("  !! %-22s 命中 %d 次 (期望 %d) —— %s" % (why, n, expect, path))
            print("     未写入")
            sys.exit(1)
        print("  ✔ %s" % why)
        text = text.replace(old, new, 1)
    if newline == "\r\n":
        assert text.count("\n") == text.count("\r\n"), "MEMORY.md 换行被改坏"
    io.open(path, "wb").write(text.encode("utf-8"))
    print("  -> 已写入 %s" % path)


print("=" * 78)
print("订正「prod 整体坏」这个错误结论")
print("=" * 78)
apply(os.path.join(REPO, DOC1), DOC1_PATCHES, "\n")
apply(os.path.join(REPO, DOC2), DOC2_PATCHES, "\n")
apply(MEM, MEM_PATCHES, "\r\n")

print()
print("=" * 78)
print("复扫: 不应再有「prod 的碎片回收列表从 12-16 发布起就是坏的」这类表述")
print("=" * 78)
bad_phrases = [
    "prod 的碎片回收列表从 12-16 发布起就 500",
    "prod 的碎片回收列表从 12-16 发布起就是坏的",
    "碎片回收列表从 12-16 发布起就是坏的",
    "prod 的碎片回收列表根本拉不出来",
]
targets = [os.path.join(REPO, DOC1), os.path.join(REPO, DOC2), MEM]
bad = 0
for t in targets:
    body = io.open(t, encoding="utf-8").read()
    for p in bad_phrases:
        if p in body:
            print("  ❌ %s 里仍有: %r" % (t, p))
            bad += 1
if bad:
    sys.exit(1)
print("  ✔ 错误表述已全部清除")
