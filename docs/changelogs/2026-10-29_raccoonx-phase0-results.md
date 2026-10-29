# 2026-10-29 RaccoonX Phase 0 门槛验证 · 实测结果（生死线判定）

## 一句话

Phase 0 在 **134 dev 真跑**完成：装起 RaccoonX v26.10.27.1、配数据源、造 50 万行无索引表、
跑真实巡检、拆 Word 报告、抄 API 契约、实测资源。
**生死线判定 = 结局 C** —— RaccoonX 在 MySQL 8.0 上**给不出"加索引"结论**（两条采集路径均断），
按 runbook 纪律**停下来重新评估**，给出三条路待决策人拍板。
**Phase 0 没白做**：把"能不能做"从推测变成了有据可依的判断，避免 8/19「装上了、报告能出、业务上没用」重演。

---

## 一、实测环境

| 项 | 值 |
|---|---|
| 机器 | 134 dev（`root@172.20.2.134`），**只动它**，110 prod 一个字节没碰 |
| RaccoonX | v26.10.27.1，tarball 部署 `/opt/raccoonx/`（947 MB）|
| Python | 3.11.6（venv）· 22 个包全锁版本 · 另编 3.11.10 独立 prefix 仅提供 `_sqlite3.so` |
| systemd | `raccoonx.service`，enabled + active，独立用户 `raccoonx`(uid 993)，端口 5003 |
| 被巡检库 | MySQL **8.0.22** @ `172.20.2.134:3306`（Archery instance id=1，user=dbops）|
| 测试场景 | 新建库 `raccoonx_probe` · 表 `big_scan` **50 万行** · `create_time` **故意不建索引** |
| 巡检耗时 | 3~11 秒 |

---

## 二、生死线判定：结局 C（runbook §1 矩阵）

| 结局 | 判据 | 实测 |
|---|---|---|
| A | 库级能发现缺索引 | ❌ **不能** |
| B | 还能对具体 SQL 给加索引建议 | ❌ 不能 |
| **C** | **库级不能，只给通用规则** | ✅ **命中**（基线/锁等待/刷盘策略/字符集/冗余索引 —— 比通用规则丰富，但恰恰给不出 8/19 要的加索引建议）|
| D | 工具没用 | ❌ 不是 |

### 2.1 "给不出加索引"的三条路径，全部实测断掉

| 路径 | 断点 | 实测证据 |
|---|---|---|
| A · `index_health.analyze_mysql_indexes` 的 `missing_indexes` | `performance_schema.table_statistics` **在 MySQL 8.0 已被移除**（5.7 才有）| `ERROR 1146: Table 'performance_schema.table_statistics' doesn't exist` → 被 `except` 吞掉 → `high_access_tables=[]` → 缺索引循环永不执行 |
| B · MySQL 巡检路径不调 index_health | `engine.py:1084` 的 `index_health_result` **只对 DM8 赋值** | `grep index_health engine.py` 只有 `analyze_dm_indexes` |
| C · `smart_analyze_mysql` 的"全表扫描 SQL"规则 | 采集 SQL 用**无符号整数相减**，任意一行 examined < sent 就整条查询溢出 | `ERROR 1690: BIGINT UNSIGNED value is out of range in (SUM_ROWS_EXAMINED - SUM_ROWS_SENT)` → `full_table_scan_sql` 恒空 → 规则永不触发 |

**端到端复验（真实巡检，非构造）**：5 条 issue，**索引相关结论 = False**
（基线×3、锁等待×1、刷盘策略×1）。

### 2.2 但"分析层是对的，断的是采集层"

用构造的正确 context 直接调 `smart_analyze_mysql` → 产出正确结论：
```
col1: 发现 1 条全表扫描 SQL
col3: 最严重 SQL 扫描了 1500000 行但只返回 1241190 行，过滤率 17.3%，建议添加合适索引
col2: 高风险   col5: DBA
```
→ **要修的是两处采集 SQL（各一行），不是分析逻辑。**

### 2.3 能做到的（不能一笔抹杀）

| 能力 | 实测 |
|---|---|
| **冗余索引检出** | ✅ **20 条**，精准命中真冗余（`archery_dev.accesscard_black_detail`、`archery_prod.ext_ddl_ghost_task` 等）|
| 基线检查 | ✅ `innodb_flush_log_at_trx_commit` / `expire_logs_days` / `validate_password.policy` |
| 锁等待 | ✅ 「发现 10 条高锁等待 SQL，最严重累计 17.518 秒」|
| 配置 / 字符集 / 刷盘策略 | ✅ |
| Word 报告 | ✅ 21+ 章真实内容（datadir / version / 缓冲池 / 锁等待 / 长事务 / 系统变量）|

---

## 三、⚠️ 实测发现的 API 契约缺口（设计 v2 完全没料到）

### 3.1 `findings` 恒空、`total_score` 恒 100 —— **不可信**

根因是上游 key 名错配：
```
collect_issues()  →  清单放在 context['auto_analyze']
_parse_inspect_result()  →  只找 risk_data['findings'] 或 risk_data['issues']  ← 两个都不存在
```
实测 API 返回：`total_score=100, risk_level=pass, findings=0, categories=0`，
而同一时刻的巡检历史里明明有 **5 条 issue（含 1 个 HIGH）**。

**真实 issue 清单在两处**（实测可取）：
- ✅ **推荐**：`data/pro_data/pro_history.db` → `inspection_history` → `auto_analyze`（JSON 数组，含 `fix_sql`）
- 备选：Word 报告「第 25 章 风险与建议 → 智能分析问题明细」表

### 3.2 finding 字段名 —— 设计 v2 **全部写错**

| 设计 v2 假设 | 实测真值 |
|---|---|
| `title`/`description`/`severity`/`category`/`repair_sql` | **`col1`/`col3`/`col2`/`col4`/`fix_sql`**（`col4`=处理优先级，`col5`=负责人）|
| severity 三档 | **两套并存**：中文档位（`高风险`/`中风险`/`低风险`/`建议`）+ 英文（`HIGH`/`LOW`/`MEDIUM`）|

### 3.3 其他修正

| # | 设计 v2 | 实测 |
|---|---|---|
| 1 | 健康分"无则 Archery 侧自算" | **上游有** `total_score` + `risk_breakdown`（四档）—— 但 MySQL 上恒 100 不可信 → 仍需自算 |
| 2 | payload 带 `db_name` | **不存在**；**MySQL 是实例级巡检**（`database` 只对 pg/tidb/oracle/oceanbase 生效）→ 「库选择」下拉框做不了 |
| 3 | API 响应含完整 findings | **恒空** → 数据源改为 `pro_history.auto_analyze` |
| 4 | — | **API Key 机制**：SQLite + sha256，格式 `dk-` + hex48，`user_id` 未绑定时 MCP 侧拒绝 |
| 5 | — | 另有 `api_keys.db`（`pro_data/` 下），共 **8 个 SQLite**（设计 v2 记的 7 个不全）|

---

## 四、资源实测（**替换估算，且结论方向相反**）

| 项 | 原估算 | **实测** |
|---|---|---|
| 常驻内存 | 400~700 MB | **120.1 MB** |
| 巡检峰值内存 | 1.0~1.5 GB | **253.0 MB**（巡检后不回落）|
| 磁盘 | ~1.1~1.7 GB | **947 MB** |
| `data/` 初始 | < 50 MB | **~1.3 MB** |
| CPU | 峰值约 1 核 | 巡检 3~11 秒完成，不构成瓶颈 |

### 4.1 ★ 回填 110 prod 同机判定表 → **✅ 同机可行**

| 判定表（决策 changelog §2.1） | 实测落点 | 结论 |
|---|---|---|
| 空载 < 400 MB / 峰值 < 896 MB | 空载 **120 MB** / 峰值 **253 MB** | ✅ **同机可行，3.5 倍余量**（余量约 643 MB）|

> **决策 ②「不做内存腾挪」不影响同机结论** —— 原估算把需求夸大了 4~6 倍。
> 这条正好印证「用实测替代估算」的价值：按估算做决策会**误判为不可行**。

---

## 五、重新评估：三条路（结局 C 的处置 = 停下来重新评估）

| 路 | 做法 | 成本 | 价值 | 风险 |
|---|---|---|---|---|
| **1 · 停手** | 不做 RaccoonX 接入 | 0 | 0 | 8/19 痛点**仍无解** |
| **2 · Archery 侧自算建议** | RaccoonX 只当**巡检事实来源**；"加索引"由 Archery 从 `performance_schema.events_statements_summary_by_digest` 自己算 → 查 `information_schema.STATISTICS` → 生成 `CREATE INDEX` DDL | 中 | ✅ **直击 8/19 痛点**，DDL 走 Archery 现有 DDL 工单 + goinception | RaccoonX 独特价值缩水；**但它那两段逻辑可直接照抄** |
| **3 · 修上游** | 提 PR 修两处采集 SQL + 让 MySQL 路径调 index_health | 小（2~3 行）| ✅ RaccoonX 恢复"能建议" | ❌ **违反 AGENTS.md「不改上游」**；上游当天仍在推 tag → **每次升级重打补丁** |

**关键**：路 2 里"解析 WHERE 列 + 生成 DDL"这一步，**正是 runbook §1 判定结局 A 时说的
「Archery 侧把'表缺索引'转成可执行的建索引 DDL（这是 Archery 的强项）」**
→ **原本设想由 RaccoonX 承担的价值，实测证明它承担不了，只能由 Archery 承担。**

---

## 六、本轮新踩的坑（Phase 0 实测，非抄录）

| # | 坑 | 现象 | 解法 |
|---|---|---|---|
| 15 | **Python 3.11.6 没有 `_sqlite3`** | `import sqlite3` → ModuleNotFoundError | 源码编译时 `pkg-config` 找不到 `sqlite3.pc` → configure 判 `MODULE__SQLITE3_STATE=disabled` → `Setup` 里 `# _sqlite3` |
| 16 | **重编 Python 会丢 `_ssl`** | CentOS 7 的 `openssl-devel` 是 1.0.2k，Python 3.11 要 ≥1.1.1 | **两者不可兼得** → 零侵入注入：把新编的 `_sqlite3.so` 放进 venv 的 site-packages（sys.path 能找到扩展模块），保留原 3.11.6 的 `_ssl` |
| 17 | **CentOS 7 上 pkg-config 找不到 sqlite3** | `sqlite-devel` 装了但 `.pc` 不在默认搜索路径 → configure 静默 disable | `export PKG_CONFIG_PATH=/usr/lib64/pkgconfig`；**configure 后必须查 `config.status` 里 `MODULE__SQLITE3_STATE`** |
| 18 | **全局 `CC`/`CXX` 指向已卸载的 devtoolset-9** | `/etc/profile.d/devtoolset-9.sh` 指向不存在路径 → 任何编译立刻 `Errno 2` | 只在本次命令内覆写 devtoolset-8；**不改机器级配置** |
| 19 | **pip 在 CentOS 7 上选错版本回退编译** | 选了需 glibc 2.28 的新版 → 回退源码编译 → 撞坑 18 → 21 包全军覆没 | 锁版本 + `--only-binary=:all:` |
| 20 | **`api_keys.db` 属主不是服务用户** | API 全 500（readonly database）| `chown -R raccoonx:raccoonx /opt/raccoonx/data` |
| 21 | **自建 API Key 表结构与上游不一致** | 上游 `_get_key_db()` 会 `ALTER TABLE` 补列 → 炸 | **直接调上游的 `_get_key_db()`/`_generate_key()`/`_hash_key()`** |
| 22 | **首次启动要建 24 套模板 / 830 条查询** | 5003 要 **2~3 分钟**才监听 | systemd `Restart=always` + 启动后等 30 秒再探活 |
| 23 | **GitHub tag tarball 解压目录名去掉 `v` 前缀** | 得到 `/opt/DBCheck-26.10.27.1`，按 `v26.10.27.1` mv 会 `cannot stat` | 解压后先 `ls -d /opt/DBCheck*` 确认 |
| 24 | **`requirements.txt` 在 `deploy/` 下，仓库根没有** | `pip install -r requirements.txt` 找不到文件 | 用 `deploy/requirements-docker.txt` |
| 25 | **完整 requirements 里有装不上的驱动** | `dmpython`（需 DM8 库）、`gbase8sdb`（需 GBase SDK）、`yasdb`（本地 wheel）| 走 docker 版清单；只巡检 MySQL 时连 JDBC/ODBC 系列都不要 —— 省的不只是安装时间，还有常驻 JVM 的 250~400 MB |

---

## 七、产出

| 文件 | 类型 | 说明 |
|---|---|---|
| `docs/designs/2026-10-29_raccoonx-api-probe.md` | 新增 | **Phase 0 主产出**：API 契约实测 + 生死线判定 + 资源实测 + 11 条实测坑（9 章，23KB）|
| `docs/changelogs/2026-10-29_raccoonx-phase0-results.md` | 新增 | 本 changelog |
| `docs/changelogs/2026-10-29_raccoonx-deployment-decisions.md` | 修改 | 实测值回填 §2.1 判定表（→ 同机可行）|
| `docs/plans/2026-10-28_raccoonx-110prod-colocation-assessment.md` | 修改 | §4 资源表：估算 → 实测 |
| `docs/designs/2026-10-28_raccoonx-integration-design-v2.md` | 修改 | 6 处 🔶待实测 → 实测值 |

---

## 八、134 dev 现状（保留供复测）

| 项 | 值 |
|---|---|
| 目录 | `/opt/raccoonx/`（947 MB）· venv `/opt/raccoonx/venv`（3.11.6）· 补编 Python `/opt/raccoonx/python3.11`（3.11.10，仅供 `_sqlite3.so`）|
| 服务 | `raccoonx.service` enabled + active · 5003 · health healthy |
| 凭据（root-only 600）| `/root/raccoonx_admin_pwd.txt`（admin 密码，演示账号 viewer/operator 已删）· `/root/.rx_apikey` · `/root/.rx_dbpwd` |
| 测试库 | `raccoonx_probe.big_scan`（50 万行，create_time 无索引）|
| **Archery 影响** | ✅ **零** —— `find /opt/archery/prod -newermt '2026-10-29 10:30'` 为空；两个 service active；9003 → 302 |

---

## 九、边界说明

本次**只动 134 dev**：未在 110 prod 安装任何东西、未改任何配置、未重启任何服务。
`/usr/local/bin/python3.11`（3.11.6）与 Archery 的 venv、代码、settings **一个字节未改**
（补的 `_sqlite3.so` 只落在 RaccoonX 自己的 venv site-packages 内）。
未修改 RaccoonX 上游任何文件（**未改上游**原则保持）。
