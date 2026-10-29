# RaccoonX × 110 prod 同机部署可行性评估

> **日期**：2026-10-28（**2026-10-29 决策落地**）
> **核实版本**：`fiyo/DBCheck` **v26.10.27.1**（2026-10-28 当天仍在推送的最新 tag，默认分支 `main`）
> **现网实测**：110 prod（`172.20.2.110`），全部只读探测，未做任何变更
> **状态**：**同机方案已拍板采纳**（2026-10-29）。但**内存腾挪不做**，
> 因此 §5.2 的前提消失 —— **同机能否成立改由 134 dev 实测 RSS 决定**。

---

## 0. 2026-10-29 决策落地

| # | 决策 | 判定 | 对本评估的影响 |
|---|---|---|---|
| 1 | **同机** —— RaccoonX 与 Archery 在 110 prod 同机 | ✅ 采纳 | 本评估从"备选方案"升为**采用方案**；v2 §9 部署拓扑由双机改同机 |
| 2 | **不做** —— 不执行 qcluster 8→3 + gunicorn 4→3 的内存腾挪 | ✅ 不做 | **§5.2 的 1.4 GB 腾挪额度归零 → §5.1 判定条件失效** |
| 3 | **AI 不做** —— 不装 Ollama | ✅ 不做 | 省 ~18 GB 磁盘 + ~3~4 GB 内存；Phase 0 须验证巡检主流程不受 AI 关闭影响 |
| 4 | **允许在 110 prod 装 Python 3.11，但不能影响 Archery 代码** | ✅ 允许 | 新增隔离红线（见下表），**`/usr/local/bin/python3` 软链绝对不能动** |
| 5 | **先从 134 dev 测试** | ✅ 执行 | Phase 0 授权启动；**同机 vs 分机由实测 RSS 决定** |

### 0.1 决策 ② 与决策 ① 相互抵消 → 判定改用实测

§5.2 原本靠"腾挪 1.4 GB"把可用内存抬到 2.3 GB 才够放 RaccoonX。
决策 ② = 不腾挪 → 可用内存**仍是 896 MB** → **§5.1 的判定失去依据**。

所以改为：**先在 134 dev 实测，再回填判定**（判定表见
[`../changelogs/2026-10-29_raccoonx-deployment-decisions.md`](../changelogs/2026-10-29_raccoonx-deployment-decisions.md) §2.1）：

| 134 dev 实测空载常驻 RSS | 实测峰值 | 110 prod 同机判定 |
|---|---|---|
| < 400 MB | < 896 MB | ✅ 同机可行 |
| 400~700 MB | < 896 MB | ⚠️ 临界 |
| 700~900 MB | — | ❌ 同机不可行 → 回双机拓扑 |
| > 900 MB | — | ❌ 必须分机 |

> 这就是决策 ⑤ 的真正意义：**用实测替代估算，去决定 110 prod 的部署形态**。

### 0.2 决策 ④ 的十条隔离红线（110 prod 部署时逐条检查）

| # | 红线 |
|---|---|
| 1 | 不动 `/dbdata/archery_v114_c9236a0/` 下任何文件 |
| 2 | 不动 Archery 的 venv（3.9.10，`venv/bin/python` 软链到 `/usr/local/bin/python3.9`）|
| 3 | ⚠️ **绝对不改 `/usr/local/bin/python3`** —— 新 Python 必须装成 `/usr/local/bin/python3.11` |
| 4 | 独立目录 `/dbdata/raccoonx/` |
| 5 | 独立 venv `/dbdata/raccoonx/venv`（Python 3.11）|
| 6 | 独立 systemd unit `raccoonx.service` |
| 7 | 独立运行用户 `raccoonx` |
| 8 | 独立端口 5003 |
| 9 | 不共用 MySQL 库（RaccoonX SQLite 落 `/dbdata/raccoonx/data/`）|
| 10 | 资源限额 `MemoryMax=` / `CPUQuota=` / `Nice=` |
| **11** | **⚠️ Python 3.11 必须带 `_sqlite3`** —— RaccoonX 全靠 SQLite 存储，没编出 `_sqlite3` 就 `import sqlite3` 直接挂，服务起不来。装完必须 `python3.11 -c "import sqlite3"` 验证（134 dev 上那个"现成的 3.11.6"就是缺这个的）|

> 红线 3 后果最严重：110 prod 的 Archery venv 是 3.9 建的，
> 新装 Python 时若改 `python3` 这个不带版本号的软链，**Archery 下次重启即失败**。
>
> 红线 11 是 134 dev 实测踩出来的：`/usr/local/bin/python3.11`（3.11.6）是源码编译装的，
> 当年 `pkg-config` 找不到 `sqlite3.pc` → configure 判定 `MODULE__SQLITE3_STATE=disabled`
> → `Setup` 里被写成 `# _sqlite3 _tkinter _curses pyexpat`。
> **不能假设"装完 Python 就有 sqlite3"，必须显式验证。**

---

## 1. 结论摘要

| 问题 | 结论 |
|---|---|
| **RaccoonX 能否复用 110 prod 的 Archery MySQL 实例？** | ❌ **不能，且不应该做。** 上游自身存储硬编码 Python 标准库 `sqlite3`（7 个 `.db` 文件），**没有 MySQL 后端选项**；要改成 MySQL 需改多个模块 + 换 SQL 方言 + 每次上游升级重打补丁。 |
| **RaccoonX 部署需要多少资源？** | **内存 400~700 MB 常驻 / 1.0~1.5 GB 巡检峰值**；磁盘约 **8 GB**（含报告与日志滚动）；CPU **不构成瓶颈**。 |
| **110 prod 现在装得下吗？** | ⚠️ **磁盘、CPU、端口都够，内存不够。** 当前 available 仅 **896 MB**，swap 已用 **4.78 GB**。先腾挪 ~1.4 GB 后同机可行。 |

**一句话建议**：RaccoonX 的库留在本地 SQLite，**不合并**到 Archery 的 MySQL；
110 prod 同机部署**可行但有前置条件** —— 先做 qcluster 8→3 + gunicorn 4→3 腾出 ~1.4 GB。

---

## 2. 问题一：RaccoonX 能否复用 Archery 所在数据库实例

### 2.1 上游自身存储 = SQLite，逐行核实

RaccoonX 有 7 个 SQLite 文件，全部硬编码 Python 标准库 `sqlite3`（不是可配置后端）：

| 文件 | 内容 | 代码位置（逐个读过） |
|---|---|---|
| `data/user_db/um_rbac.db` | RBAC 12 表：用户 / 角色 / 权限 / 菜单 / 角色菜单 / 用户资产 / 用户模块 / 审计日志 / 租户 / 部门 / 资源归属 | `modules/user_management/models/db_manager.py` |
| `data/inspection.db` | 巡检模板 / 章节 / 查询 / 基线 / 服务器巡检阈值 | `modules/inspection/dal.py` |
| `data/history.db` | 巡检快照历史（`history_instances` + `snapshots`） | `modules/inspection/db_history.py` |
| `data/server_history.db` | 服务器巡检历史 | `modules/web/data_manager.py` → `CRITICAL_FILES` |
| `data/doc_kb.db` | 官方数据库文档知识库（DocKB） | `modules/core/paths.py` → `DOC_KB_DB` |
| `data/pro_data/` | 数据源库 `instances.db`（密码 Fernet 加密） | `modules/core/paths.py` → `PRO_DATA_DIR` |
| `data/.db_key` | 数据源密码加密密钥 | `modules/core/paths.py` → `DB_KEY_PATH` |

另有 `data/scheduler_jobs.json`（定时任务）、`data/reports/`、`data/backups/`、`data/logs/`、`data/awr_uploads/`。

### 2.2 六条独立证据（互相印证）

**证据 1 —— schema 文件头部直接写死**

```sql
-- db/user_management_schema.sql
-- 数据库: SQLite (pro_data/um_rbac.db)
```

**证据 2 —— schema 全是 SQLite 方言**

```sql
id INTEGER PRIMARY KEY AUTOINCREMENT,
username VARCHAR(64) NOT NULL UNIQUE,
INSERT OR IGNORE INTO um_permission(perm_code, perm_name, perm_level) VALUES ('access', ...);
```

**证据 3 —— DBManager 是裸 sqlite3**

```python
# modules/user_management/models/db_manager.py
conn = sqlite3.connect(self._db_path)
conn.row_factory = sqlite3.Row
conn.execute("PRAGMA journal_mode=WAL")
conn.execute("PRAGMA foreign_keys=ON")
```

**证据 4 —— 巡检配置 DAL 同样**

```python
# modules/inspection/dal.py
DEFAULT_DB_PATH = str(INSPECTION_DB)     # <项目根>/data/inspection.db
conn.executescript(sql)
```

**证据 5 —— `.env.example`（1321 字节）里没有任何数据库配置**

全文只有两段：**SMTP 邮件通知** + **Webhook 通知**（企业微信 / 钉钉）。
> ⚠️ 把 `.env.example` 当成"数据库配置入口"是误判，本次逐行读完纠正了此前的判断。

**证据 6 —— 上游安装方式只有三种，没有 MySQL 后端**

`docs/install/INSTALL_zh.md`：
1. Docker 快速上手
2. 源码安装（`pip install -r deploy/requirements.txt` + `python web_ui.py`）
3. PyInstaller 打包分发

`deploy/docker-compose.yml` 里只有三个 volume，**没有 mysql service**：

```yaml
volumes:
  - dbcheck_data:/app/data
  - dbcheck_pro_data:/app/data/pro_data
  - dbcheck_reports:/app/data/reports
```

### 2.3 一个容易误认的干扰项

`deploy/requirements.txt` 里有：

```
pymysql>=1.0.0          # MySQL / TiDB
psycopg2-binary>=2.9.0   # PostgreSQL / IvorySQL
oracledb>=1.4.0,<27     # Oracle
dmpython>=1.0.0         # Dameng DM8
pyodbc>=4.0.0           # SQL Server
```

**这些是巡检「被巡检目标库」用的驱动**（README 的「数据库 / 驱动 / 默认端口」表），由
`modules/driver_registry.py` 注册 —— **不是 RaccoonX 自身存储的后端**。

> **这解释了一个容易混的点**：RaccoonX 巡检生产库时是**直连目标库**，与 Archery 是两套完全独立的连接，
> 它从不经过 Archery 的元数据库。

### 2.4 为什么不改成 MySQL

| 判据 | 结论 |
|---|---|
| 上游是否提供 MySQL 存储后端 | **否** —— 无配置项、无代码路径、无安装选项 |
| 改动范围 | `db_manager` / `dal` / `db_history` / `access_schema` / `diagnosis_store` / `instance_manager` 多个模块 |
| 方言兼容 | **不兼容**：`AUTOINCREMENT`→`AUTO_INCREMENT`；`INSERT OR IGNORE`→`INSERT IGNORE`；`PRAGMA journal_mode=WAL` 无对应；`executescript` 无对应；`sqlite3.Row` 语义不同；`TEXT`/`BLOB` 类型映射不同 |
| 长期维护成本 | 上游 CHANGELOG 已 **93KB**，2026-10-28 当天仍在推 tag → **每次升级都要重打补丁** |
| 密钥管理 | `.db_key`（Fernet）与数据文件同域是上游**刻意设计**；拆到 MySQL 后密钥需单独托管，风险面反而变大 |
| 运维复杂度 | SQLite 单文件 → 备份 = 拷文件；MySQL → 需要 mysqldump / 备份策略 / 迁移脚本 |
| **综合** | **不可行，且不应该做** |

### 2.5 正确做法

RaccoonX 的 SQLite 落在**本地磁盘**（`/dbdata/raccoonx/data/`），与 Archery 的 MySQL **完全隔离**。

上游 `modules/core/paths.py` 专门写了「数据根与资源根分离（#66）」来保证 SQLite 落在**可写**数据目录而非
PyInstaller 分发包内（分发包每次升级都被整体覆盖 → 数据归零）。这套路径设计本身就是要留在本地的。

### 2.6 澄清一个易混概念

「共享」真正成立的是 **同一批被巡检的目标库**（110 prod 的 19 个 instance），**而不是 Archery 的元数据库**。
RaccoonX **不写 Archery 元库一个字节**。

> 顺带：Archery 元库是 MySQL 5.7.44 —— 即便将来真要迁，5.7 对 `pymysql` 完全够用。技术门槛从来不是版本问题。

---

## 3. 问题二：RaccoonX 部署所需服务器资源

**评估口径**：裸机 systemd + 独立 venv + 源码部署（本项目部署偏好：134 / 110 均为裸机，不用 Docker），
**只巡检 MySQL**（不启用 Oracle / DM8 / SQLServer 等 JDBC 插件）。

### 3.1 内存

> ⚠️ **本表为工程估算，已被 2026-10-29 的 Phase 0 实测取代 —— 见 §3.1.1。**
> 估算结论（常驻 400~700 MB / 峰值 1.0~1.5 GB）**把需求夸大了 4~6 倍**。

| 组成 | 估算 | 依据 |
|---|---|---|
| web 进程基线 | 350~500 MB | Flask + Flask-SocketIO + gevent + numpy + pandas + oracledb / psycopg2 / JPype1 / pyodbc 等驱动 import 后常驻 |
| 巡检任务并发 | 每任务 30~150 MB | 结果集 + pandas DataFrame；50 万行全表扫描类 SQL 会贴近上限 |
| SQLite WAL 页缓存 | 10~50 MB | `PRAGMA journal_mode=WAL` |
| 报告生成临时 | 50~150 MB 峰值 | reportlab / python-docx / docxtpl |
| **常驻合计** | **400~700 MB** | 不启用 JDBC 插件 |
| **巡检高峰合计** | **1.0~1.5 GB** | |
| （若启用 JDBC 插件） | +250~400 MB | JPype1 需常驻 JVM —— **纯 MySQL 巡检不需要，可省** |

#### 3.1.1 ✅ 实测值（2026-10-29 · 134 dev 真跑 · **优先于上表**）

| 指标 | **实测** | 采集方式 |
|---|---|---|
| 空载常驻 RSS | **120.1 MB** | `ps -o rss` 取 web 进程（巡检前）|
| 巡检峰值 RSS | **253.0 MB** | 每 2 秒轮询采样取最大值 |
| 巡检后常驻 | 253.0 MB | **不回落**（Python 内存池不归还 OS，正常）|
| 磁盘占用 | **947 MB** | `du -sh /opt/raccoonx`（venv 342 MB + Python 运行时 ~130 MB + 源码 173 MB + drivers）|
| `data/` 初始 | ~1.3 MB | 8 个 SQLite + 报告目录 |
| 巡检耗时 | 3~11 秒 | 50 万行表 + 全实例 |

**修正说明**：实测比估算低 4~6 倍，主因是 **只巡检 MySQL**（不加载 Oracle/DM8/PG 驱动）、
**不启用 JDBC 插件**（无常驻 JVM）、且实际未触发 pandas 重负载路径。

> **对 110 prod 同机判定的影响**：峰值 **253 MB < available 896 MB** → **✅ 同机可行，余量约 643 MB（3.5 倍）**。
> 决策 ②「不做内存腾挪」**不影响结论** —— 按估算做决策反而会误判为不可行。

### 3.2 磁盘

| 项 | 估算 |
|---|---|
| 源码 + `drivers/`（~40 个 jar：ojdbc8 / mssql-jdbc / DmJdbcDriver / kingbase / postgresql / tidb …） | 300~500 MB |
| venv（~30 个包，含 numpy / pandas / oracledb / psycopg2-binary / JPype1 / pyodbc / reportlab） | 600~900 MB |
| Python 3.11 源码编译产物 | 150~250 MB |
| `data/` 七个 SQLite 库（初始） | < 50 MB |
| `data/reports/` Word / PDF 报告累积 | **按 5 GB 预留 + 轮转** |
| `data/history.db` 巡检快照增长 | 数百 MB / 月量级 |
| `data/logs/` | 需 logrotate，按 2 GB 预留 |
| **静态合计** | **约 1.1~1.7 GB** |
| **含报告与日志滚动** | **约 8 GB** |

`/dbdata` 空闲 71 GB → **磁盘不是约束**。

### 3.3 CPU

巡检主要是**远程库 I/O 等待**为主，本机 CPU 占用低；报告生成峰值约 1 核。
**8 核完全不构成瓶颈**，无需额外规划。

### 3.4 其他前置条件

| 项 | 要求 | 110 prod 现状 | 结论 |
|---|---|---|---|
| Python | **3.10+**（README 徽章与源码安装章节均明确标注） | `/usr/local/bin/python3` = 3.9.10；`/usr/bin/python3` = 3.6 | ❌ **不满足，必须新装 3.11**（源码编译约 5~8 分钟） |
| 端口 | 5003 | 空闲 | ✅ |
| JDK | 仅 JDBC 插件需要 | 已有 JDK（java 进程在跑） | ✅ 纯 MySQL 巡检可省 JVM，省 300~400 MB 内存 |
| Ollama 本地模型 | `qwen3:30b`（~18 GB）+ `nomic-embed-text` | 内存 / 磁盘都放不下 | ⚠️ **AI / RAG 功能不可用**，需明确关闭 |
| 磁盘 | ~8 GB | 71 GB 空闲 | ✅ |

---

## 4. 110 prod 现网实测（全部只读）

### 4.1 机器规格

| 项 | 实测值 |
|---|---|
| CPU | 8 核 |
| 内存 | 7802 MB 总 / 6521 used / 158 free / 1122 buff-cache / **896 available** |
| Swap | 16383 MB，**已用 4889 MB（4.78 GB）** —— 系统已在吃 swap |
| `/` | 63G 总 / 9.6G 用 / 54G 空闲 (16%) |
| `/dbdata` | 100G 总 / 29G 用 / **71G 空闲 (29%)** |
| inode `/dbdata` | 5242.7 万，总用 5.9 万 (1%) |
| load / 运行时长 | 0.20 / 0.15 / 0.14；up 1321 天 |
| SELinux / firewalld | Permissive / inactive（iptables INPUT policy ACCEPT） |
| archery 用户 | uid=1000(archery) gid=1000(archery) |

### 4.2 端口占用

| 端口 | 占用 |
|---|---|
| **5003** | **空闲** ✅ |
| 9123 | gunicorn 5 进程（1 master + 4 worker，unit 里 `-w 4`） |
| 3306 | mysqld |
| 6379 | redis-server |
| 80 | **Apache httpd 2.4.6**（6 进程）；nginx 1.20.1 装着但没监听 80 |

### 4.3 内存占用分布（`ps` RSS）

| 进程 | 数量 | 单个 RSS | 小计 |
|---|---|---|---|
| mysqld | 1 | 2800 MB | **2.80 GB** |
| `java -jar dbscrew-0.0.1-SNAPSHOT.jar`（cwd `/home/document`，`-Xms2g -Xmx4g`，已跑 222 天） | 1 | 1582 MB | **1.58 GB** |
| gunicorn | 5 | 255~278 MB | 1.35 GB |
| python（qcluster worker） | 8 | 215~226 MB | **1.77 GB** |
| Yearning | 1 | 168 MB | 0.17 GB |

相关参数：
- MySQL：`innodb_buffer_pool_size = 4G`、`max_connections = 2000`
- qcluster：`.env` 只有 `Q_CLUSTER_NAME=110prod`，**未设 `Q_CLUSTER_CONCURRENCY`** → 走 django-q2 默认并发（实测跑出 8 个 worker，与 8 核同数）
- Archery venv：`/dbdata/archery_v114_c9236a0/venv` = Python 3.9.10

### 4.4 现有 systemd unit 范式（RaccoonX 照抄）

```ini
# /etc/systemd/system/archery-v114-gunicorn.service
[Unit]
Description=Archery v1.14.0 Gunicorn (port 9123)
After=network.target mysqld.service redis.service

[Service]
Type=simple
User=archery
Group=archery
WorkingDirectory=/dbdata/archery_v114_c9236a0
EnvironmentFile=/dbdata/archery_v114_c9236a0/.env

ExecStart=/dbdata/archery_v114_c9236a0/venv/bin/gunicorn archery.wsgi:application -w 4 -b 0.0.0.0:9123 --access-logfile - --error-logfile - --timeout 120

Restart=always
RestartSec=5
LimitNOFILE=65536

[Install]
WantedBy=multi-user.target
```

---

## 5. 同机部署判定 + 内存腾挪方案

### 5.1 判定

**内存是唯一硬约束。**

110 prod available 896 MB、swap 已用 4.78 GB。RaccoonX 常驻 400~700 MB 虽塞得进，
但巡检高峰会把系统推进 swap，拖慢 **Archery（9123 是生产工单入口）** 与 **MySQL**。

磁盘（71 GB 空闲）、CPU（8 核）、端口（5003 空闲）**都不是约束**。

### 5.2 腾挪方案（按性价比排序）

| # | 动作 | 可腾 | 风险 | 归属 |
|---|---|---|---|---|
| 1 | qcluster worker 8 → 3（`.env` 加 `Q_CLUSTER_CONCURRENCY=3`） | **~1.1 GB** | 异步任务并发下降，需观察 | 我（需发版窗口） |
| 2 | gunicorn `-w 4` → 3 | ~270 MB | 并发下降 | 我（需发版窗口） |
| 3 | MySQL `innodb_buffer_pool_size` 4G → 2G | ~1~2 GB | **生产 MySQL 参数变更** | DBA 决策 |
| 4 | `java dbscrew`（PID 872，RSS 1.58 GB，已跑 222 天） | ~1.5 GB | **是另一个业务系统，不在本项目处置范围** | 业务方确认 |

**方案 1 + 2 即可腾出 ~1.4 GB**，叠加现有 896 MB → 可用约 2.3 GB，
足够 RaccoonX 常驻 400~700 MB + 巡检高峰，
**无需动生产 MySQL 参数，也无需动 dbscrew**。

### 5.3 同机部署形态建议（骨架，未执行）

| 项 | 建议值 | 依据 |
|---|---|---|
| 目录 | `/dbdata/raccoonx/` | 与 `archery_v114_c9236a0/` 平级，同一分区，备份路径统一 |
| 数据目录 | `/dbdata/raccoonx/data/` | RaccoonX `DATA_DIR` 语义（数据根与分发包分离） |
| venv | `/dbdata/raccoonx/venv`（Python 3.11） | 与 Archery venv 完全隔离，版本不同不能共用 |
| 端口 | `5003` | 上游默认 |
| 运行用户 | 建议独立 `raccoonx` 用户 | 最小权限；Archery 的 `archery` uid=1000 权限面更大 |
| systemd | `raccoonx.service`，`Restart=always`，`LimitNOFILE=65536` | 照抄 Archery unit 范式（§4.4） |
| 资源限制 | `MemoryMax=2G`、`CPUQuota=200%`、`Nice=5` | **防止 RaccoonX 巡检高峰把生产机拖垮** |
| Web 入口 | 80 端口是 Apache httpd；RaccoonX 有自带登录页 + RBAC | 决策 C「只做展示」→ **Archery 侧不做用户入口**；RaccoonX 自己的 UI 走内网 5003，不反代到公网 |
| SQLite 备份 | 不能 mysqldump → 用 `VACUUM INTO` 或 `.backup` API + tar | 每个 .db 文件都是独立备份单元 |
| 巡检目标 | 直连 110 prod 的 19 个 instance（与 Archery 登记的一致） | RaccoonX 不经过 Archery |

> ⚠️ **端口转发提醒**：生产 instance 中有 5 个配的是 **6446** 端口转发（如 `172.20.2.9:6446`、`172.20.2.108:6446`）。
> RaccoonX 直连这些地址本身没问题（那是应用层端口），但**巡检 SQL 里如果出现 `@@port` 判断**，
> MySQL 返回的是**真实端口**（3306），与连接串里的 6446 不一致 —— 与 DBA-bug 47 在 gh-ost 上的场景同类。
> Phase 0 的巡检结果解读时需留意这类口径偏差。

---

## 6. 与已有设计文档的关系

`docs/designs/2026-10-28_raccoonx-integration-design-v2.md` §9 部署章节写的是**双机拓扑**
（134 dev 与 110 prod 各装一份）。本评估是**同机方案**。

- **不推翻 v2**：v2 的数据模型（3 张表）、接口契约、django-q2 异步机制、前端 5 个页面、权限模型
  **全部与部署拓扑无关**
- 只需替换 v2 §9 的「双机 → 同机」部分，以及 §11 里程碑里的部署前置条件（**新增「内存腾挪」一项**）
- v2 §9 的部署形态（5003 端口 + systemd + 独立 venv）与本评估一致，**不用改**
- 若最终采纳同机，本评估文档即成为 v2 §9 的依据

> 8/21 拍板的「RaccoonX 装 134 dev 跟 Archery 一起」在 110 prod 侧的推广，属于同一逻辑。

---

## 7. 本次踩到的坑（已实测记录）

1. **`raw.githubusercontent.com` 不通** —— 本地与 134 dev 均 20 秒 0 字节。
   → 改走 `api.github.com/repos/{owner}/{repo}/contents/{path}?ref={tag}`，返回 base64 需解码
2. **GitHub 默认分支是 `main` 不是 `master`** → `master` 的 tarball 404
3. **本地 PowerShell 单引号包裹的远程命令里，双引号会被本地 shell 吞掉** ——
   `ssh host 'echo "=== CPU ==="; ...'` 报 `syntax error near unexpected token '('`。
   → 可靠做法：**写脚本文件 → scp → 远端 `bash` 执行**（本次三个探测脚本全部走这条路）
4. **`.env.example` 不等于"数据库配置入口"** —— 凭文件名推断会误判，必须读完 1321 字节全文

---

## 8. 待确认清单

1. 是否采纳**同机方案**（vs v2 原定双机拓扑）
2. 是否同意执行 **qcluster 8→3 + gunicorn 4→3**（腾挪方案 1 + 2）
3. **Ollama AI 功能在 110 prod 明确放弃**（无资源）
4. **Python 3.11 是否允许编译安装到 110 prod**（还是只留在 134 dev）

---

## 9. 边界说明

本次为**只读评估**：未在 110 prod 安装任何东西，未改任何配置，未重启任何服务，
未触碰 `dbscrew` 等非本项目进程。探测脚本（本地 3 个 + 远端 `/tmp` 3 个）已全部清理。
