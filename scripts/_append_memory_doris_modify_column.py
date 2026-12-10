# -*- coding: utf-8 -*-
"""往 agent memory 追加本轮踩坑 (CRLF 文件, 必须二进制追加)"""
import io
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

P = r"C:\Users\hly\.minimax\agents\mavis\memory\MEMORY.md"

TEXT = """
### Doris 跨库同步翻译层的三条硬事实（2026-12-10 #5233 实战，134 dev Doris 4.0.8 + 生产 4.0.8 实测）

- **触发场景**：Doris 路线同步一条 MySQL 的多子句 ALTER（既有 ADD COLUMN 又有 MODIFY COLUMN）。
- **症状**：Doris 报 `errCode = 2, Can not change from nullable to non-nullable`，
  整条 ALTER 里的所有 ADD COLUMN 一起没了（生产 #5233：5 个新列全丢）。
- **三条硬事实**：
  1. **Doris 的 ALTER 是原子的** —— 一个子句分析失败，整条 ALTER 的所有子句一起回滚
     ⇒ 翻译层发出去的**每一个片段**都得自己站得住。
  2. **Doris 的 value column 不支持 NOT NULL**（Duplicate / Unique / Aggregate 的非 key 列），
     **跟列里有没有 NULL 值无关**（生产实测 NULL 计数 = 0 仍然拒）
     ⇒ 不要寄希望于「先把 NULL 洗掉再改」，也别指望 Doris 侧补这个约束。
  3. Doris **支持 `ADD COLUMN ... AFTER c`**（列位置），但**不支持 `ADD COLUMN ... FIRST`**。
- **同源 entry（翻译层的漏）**：翻译层**只剥「表选项」**（ALGORITHM/LOCK/ENGINE/ROW_FORMAT/
  FIRST/CHARSET/...），**不剥「列级子句」**（MODIFY/CHANGE/DROP/ALTER COLUMN、
  ADD INDEX/KEY/UNIQUE/PRIMARY/CONSTRAINT/...）
  ⇒ 这两类必须**按片段剥**，**不能整条语句跳过** —— 整条跳过会把同一条 ALTER 里
  本来能成功的 ADD COLUMN 全丢掉。
- **★ 翻译时机坑（最容易踩）**：Doris 翻译发生在**建镜像工单时**
  （`_sync_doris_pair` → `create_target_workflow`），**不是执行时**
  ⇒ **翻译层的修复救不了已存在的镜像工单**（它的 `sql_content` 里烙着旧的翻译结果）；
  而且 `workflow_exception` 的工单 `can_execute()` 不放行（`sql/utils/sql_review.py:27`）
  ⇒ 存量缺口只能**另提工单补**，不能指望「重跑镜像工单」。
- **防误伤**：反引号包着的头 token（`` `drop` ``）是**列名**不是关键字，必须保留。
- **Doris 其他实测**：`SHOW ALTER TABLE COLUMN` **不带库前缀**（带 `ods.` 报 mismatched input）；
  `UPDATE` 只支持 Unique 模型（Duplicate 报 `Only unique table could be updated.`）；
  `information_schema` 扫描极慢 ⇒ 用 `SHOW TABLES` + 抽样 `DESC`。

### pytest --reuse-db 遇到「模型加了新字段」（2026-12-10 踩坑）

- **触发场景**：给模型加了新字段并写了 migration，然后跑 pytest（134 dev 用了 `--reuse-db`）。
- **症状**：`Unknown column '<新字段>' in 'field list'`。
- **根因**：`--reuse-db` 复用的旧测试库**不会自动加新列**
  （`--no-migrations` 时库是当初按当时的模型建的）。
- **解法**：**不要**为了加列去掉 `--reuse-db`（134 dev 的 MySQL 装了 `connection_control`
  插件，新连接被延迟 10 分钟，见既有 entry）⇒ 直接给测试库补列：
  `ALTER TABLE <表> ADD COLUMN <字段> longtext COLLATE utf8mb4_unicode_ci NOT NULL`
  —— **要照抄 Django 真实生成的列定义**（`SHOW CREATE TABLE` 查得到）。
- **★ MySQL 的 TEXT/BLOB 不能带 DEFAULT** —— 写 `DEFAULT ''` 会报
  `BLOB, TEXT, GEOMETRY or JSON column 'xxx' can't have a default value`。
  Django 对 MySQL 的 `TextField(default="")` 生成的是 `longtext NOT NULL`（不带 DEFAULT），
  这在 5.7 / 8.0 上都能过 ⇒ 补列时照抄它，不要自己加 DEFAULT。
"""

b = io.open(P, "rb").read()
add = TEXT.replace("\n", "\r\n").encode("utf-8")
if not b.endswith(b"\r\n"):
    b = b + b"\r\n"
b = b + add
io.open(P, "wb").write(b)

b2 = io.open(P, "rb").read()
print("bytes: %d -> %d" % (len(b), len(b2)))
print("crlf=%d lf=%d bare_lf=%d U+FFFD=%d" % (
    b2.count(b"\r\n"), b2.count(b"\n"),
    b2.count(b"\n") - b2.count(b"\r\n"), b2.count(b"\xef\xbf\xbd")))
