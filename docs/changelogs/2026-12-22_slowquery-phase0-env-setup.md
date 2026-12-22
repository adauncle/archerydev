# 慢查分析 Phase 0 —— 134 dev 环境补齐 + 设计稿三处订正

> 日期：2026-12-22
> 类型：环境补齐（**无产品代码改动**）+ 设计稿订正
> 关联设计：`docs/designs/2026-12-22_slowquery-analysis-export-design.md`（§10 Phase 0 完成记录）

---

## 1. 本次做了什么

在 **134 dev**（唯一真跑场地）补齐慢查分析的运行环境，并据此订正设计稿中三处被实测证伪的写法。

| 项 | 动作 | 结果 |
|---|---|---|
| soar 二进制 | 从 prod 拷同版本（`/opt/archery/bin/soar`，md5 `41c698831dfd6b842d34b2a3824cdfad`） | ✅ dev 版本 `0.11.0-16-gc12ae96`，与 prod **逐字节一致** |
| sqladvisor | 从 prod 拷 + 补依赖 `libsqlparser-debug.so`（`/usr/local/sqlparser/lib/` + `ldconfig`） | ✅ 可执行（`errmsg.sys` 缺失的 ERROR 与 prod 一致，无害） |
| 两张慢日志表 | 用 prod 的 `SHOW CREATE TABLE` 导出 DDL，在 dev 的 `archery_prod` 库建表 | ✅ `mysql_slow_query_review` 11 列 / `mysql_slow_query_review_history` 105 列，结构与 prod 一致 |
| 样例数据 | 14 条，覆盖 M01~M11 每条规则 + soar 各类命中 + `ERR.000` + 健康基线 | ✅ 两表各 14 行；`hostname_max = 172.20.2.134:3306`（对齐设计稿 G4 的实例一致性校验口径） |
| demo 表 | `sqdemo` 库：`t_order` / `t_user` / `t_big_table` | ✅ 给 Phase 2 的 EXPLAIN 用（可直接执行） |
| `sys_config` | `soar` / `sqladvisor` / `soar_test_dsn` | ✅ 全部指向 dev 本机 |

**未入库 / 未改动**：产品代码一行未改、仓库配置未改；**110 prod 未做任何变更**
（prod 侧只跑了 `SHOW CREATE TABLE` / `EXPLAIN` / `information_schema` 只读查询，
以及往 prod 的 `/tmp` 写了一个 DDL 导出文件，用完已在本地删除）。

## 2. G2 前置验证结论（设计稿 §9 的 G2 项）

> G2 原文：prod 的 soar 是 2019-01-21 的 v0.11.0，能否解析 MySQL 8.0 语法未知，
> 全失败则 L2 出局，报告质量全靠 L1。

**实测 7 条语法，结论：L2 保留，但能力边界收窄。**

| 语法 | soar v0.11.0 表现 |
|---|---|
| 普通 SELECT / JOIN / UPDATE / 函数调用 | ✅ 正常解析并给出规则 |
| JSON 函数（`JSON_EXTRACT`） | ✅ 能解析 |
| **CTE（`WITH`）** | ❌ `ERR.000`（`build-in sql parse failed`） |
| **窗口函数（`OVER` / `RANK` / `ROW_NUMBER`）** | ❌ `ERR.000` |

⇒ **L2 的覆盖范围收窄为「不用 CTE、不用窗口函数」的 SQL**；
平台必须能表达"这条 SQL soar 看不了"，而不是当成"没问题"或"有错"。

## 3. 顺带修掉的三个设计稿错误（E4 / E5 / E6）

| # | 错误 | 修法 | 落点 |
|---|---|---|---|
| **E4** | `M11_buffer_miss` 的判据写的是 `InnoDB_pages_distinct_max` 远大于 `InnoDB_buffer_pool_pages` —— **该字段在慢日志表里根本不存在**（105 列逐列核对过，与 buffer pool 相关的只有 `InnoDB_pages_distinct_*` 四个聚合列） | 分母改为从目标实例现场取（`@@innodb_buffer_pool_size / @@innodb_page_size`）⇒ **M11 变成 `online` 档专属规则**，`static` 档不判定；报告要写明"该规则需要连接实例，未在本次分析中判定" | §3.2.2 |
| **E5** | 解析器只过滤了 `Item == "OK"`，**漏了 `ERR.000`** | 过滤条件改为 `Item in ("OK", "ERR.000")`；`ERR.000` 表示 soar 内置解析器解析不了这条 SQL（markdown 形态 `0分` + `## MySQL execute failed`），不过滤会变成一条**标题为「MySQL execute failed」的误导性告警** —— 比 `OK` 更危险 | §3.7.3 |
| **E6** | 误报治理只列了 `CLA.001` 一条 | 增至 **5 条**治理，并给出**已知误报规则清单**供代码层写断言：`CLA.001`（`NOT IN (子查询)` 被误报"未指定 WHERE"）、`FUN.001`（`HAVING COUNT(*)` 被误报"WHERE 中使用函数"）、`ALI.001`（别名风格建议，`Severity=L0`） | §3.7.8 |

**⇒ 附带强化了一条已有结论**：`L0` 实测同时承担**三种**语义 ——
伪建议（`OK`）/ 真高危（`ALT.003` `ALT.004` `SEC.001` `SEC.003`）/ 风格建议（`ALI.001`）。
**过滤判据只能是 `Item`，绝不能是 `Severity`** —— 按 Severity 丢 L0 会同时误杀两类有效内容。

## 4. Phase 0 验收结果

| 项 | 结果 |
|---|---|
| 慢日志页查询（复刻 `sql/slowlog.py::slowquery_review` 的 annotate 逻辑） | ✅ 能出数据 |
| **M01~M11 每条规则是否都能命中** | ✅ **11/11 全部命中**（M01×2 M02×9 M03×1 M04×1 M05×1 M06×1 M07×1 M08×3 M09×1 M10×1 M11×1） |
| soar 静态对 14 条样例的输出分布 | `OK`（伪建议）**5** 条 / `ERR.000`（解析不了）**1** 条 / 真实规则命中 **14** 条，涉及 12 个规则码 |
| 健康基线样例 | ✅ 未命中任何指标规则、soar 返回 `OK` ⇒ 正好用来验证报告里「**未发现可自动判定的问题**」的正确表达 |

**`soar_test_dsn` 的验证（一个容易漏的点）**

dev 的 MySQL 密码里**含 `@`**，而 DSN 是 `user:pass@host:port/db` 直接拼接 ⇒ 拼接后 `@` 出现两次。
实测：Go 的 `mysql.ParseDSN` **从右往左**找最后一个 `@`，构造上正确；
但**静态模式下 soar 压根不连接 test-dsn**（好 DSN 与故意写坏的 DSN 输出完全一样），
所以"soar 没报错"**不能证明 DSN 可用** ⇒ 补了一次**直连验证**：
用 DSN 里的凭据连 dev MySQL 成功（`CURRENT_USER = dbops@%`，库 `archery_prod`），
且该账号能读到 `mysql_slow_query_review`（14 行）。

> ⚠ **本功能（慢查分析）一律不带 `online-dsn` / `test-dsn`**（设计稿 §3.3 硬约束 6.1、§3.8.3）——
> `soar_test_dsn` 只服务于**既有的「优化工具」入口**（`sql/sql_optimize.py::optimize_soar`），
> 在 dev 配它是为了让那个入口与 prod 行为对齐，不是本功能的依赖。

## 5. 踩坑记录

| 坑 | 现象 | 解决 |
|---|---|---|
| DDL 按 `;` 分句时整块被跳过 | 导出的 DDL 每条 `CREATE TABLE` 前面带 `-- ---------- 表名 ----------` 注释行，按 `startswith("--")` 判断整块跳过 ⇒ 建表静默失败，报错却是"表不存在" | 改成**逐行剥掉注释**再判断空块，不能整块判断 |
| `mysql_slow_query_history` 表名笔误 | 少写了 `_review`，建表成功但灌数据报 1146 | 修表名（两处表名不要手写，用常量） |
| `ts_cnt` 重复指定 | 基础列里已有 `ts_cnt`，指标字典里又有一个 ⇒ `Column 'ts_cnt' specified twice` | 遍历指标时跳过已在基础列里的键 |
| `USE sqdemo` 后没切回 | 建 demo 表时 `USE` 了别的库，`sys_config` 写到 `sqdemo.sql_config` ⇒ 1146 | demo 表建完后 `USE` 回 archery 库 |
| sqladvisor 缺动态库 | 从 prod 拷过来直接跑报 `libsqlparser-debug.so: cannot open shared object file` | 连带拷 `.so` 到 `/usr/local/sqlparser/lib/` 并 `ldconfig` |
| **PowerShell `>` 写 UTF-16LE** | 拉下来的 DDL 文件若用 `>` 重定向会变 UTF-16LE | 用 `scp` 直接拉，不用重定向 |

## 6. 下一步

Phase 0 已完成 ⇒ 可进入 **Phase 0.5**（指标阈值摸底 + 建议质量基线，只读、零风险，
用一次性脚本拿 prod 6,671 条真实 fingerprint 统计 M01~M11 命中率 + L2 实际命中率 + 伪建议出现频率）。
**开工前需确认。**
