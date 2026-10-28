# 2026-10-28 RaccoonX × 110 prod 同机部署可行性评估（存储后端 + 资源）

## 一句话

回答两个问题：**RaccoonX 能否复用 110 prod 的 Archery MySQL 实例** —— 不能，上游自身存储硬编码 SQLite，
没有 MySQL 后端选项；**RaccoonX 部署需要多少服务器资源** —— 常驻内存 400~700MB / 巡检峰值 1.0~1.5GB /
磁盘约 8GB，而 110 prod 当前 available 仅 896MB 且 swap 已用 4.78GB，**内存是唯一硬约束**，
需先腾挪 ~1.4GB（qcluster 8→3 + gunicorn 4→3）才适合同机。

## 背景

进入生产部署规划阶段时提出的问题：**「RACCOONX 数据库可以部署在 archery 所在数据库实例中吗」**，
随后收窄为 **「RACCOONX 和 Archery 部署在同一台机器 110 prod」**。

此前所有 RaccoonX 设计文档（8/21 v1、10-28 v2、10-28 实施规划、Phase 0 runbook）都**没有回答过**
RaccoonX 自身的数据存在哪里 —— 一律默认它"自己管自己的数据"，但默认成什么、能不能合并到 Archery 的
MySQL 里，从未核实过。本次逐行读上游源码把这件事查实。

## 产出

| 文件 | 类型 | 说明 |
|---|---|---|
| `docs/plans/2026-10-28_raccoonx-110prod-colocation-assessment.md` | 新增 | 同机部署可行性评估全文（9 章） |
| `docs/changelogs/2026-10-28_raccoonx-110prod-colocation-assessment.md` | 新增 | 本 changelog |

## 一、RaccoonX 自身存储后端 = SQLite（逐行核实，非推测）

核实版本：`fiyo/DBCheck` **v26.10.27.1**（2026-10-28 当天仍在推送的最新 tag），默认分支 `main`。

### 1.1 七个 SQLite 文件，全部硬编码 Python 标准库 `sqlite3`

| 文件 | 内容 | 代码位置（已逐个读过） |
|---|---|---|
| `data/user_db/um_rbac.db` | RBAC 12 表：用户/角色/权限/菜单/角色菜单/用户资产/用户模块/审计日志/租户/部门/资源归属 | `modules/user_management/models/db_manager.py` |
| `data/inspection.db` | 巡检模板 / 章节 / 查询 / 基线 / 服务器巡检阈值 | `modules/inspection/dal.py` |
| `data/history.db` | 巡检快照历史（`history_instances` + `snapshots`） | `modules/inspection/db_history.py` |
| `data/server_history.db` | 服务器巡检历史 | `modules/web/data_manager.py` 的 `CRITICAL_FILES` |
| `data/doc_kb.db` | 官方数据库文档知识库（DocKB） | `modules/core/paths.py` 的 `DOC_KB_DB` |
| `data/pro_data/` | 数据源库 `instances.db`（密码 Fernet 加密） | `modules/core/paths.py` 的 `PRO_DATA_DIR` |
| `data/.db_key` | 数据源密码加密密钥 | `modules/core/paths.py` 的 `DB_KEY_PATH` |

另有 `data/scheduler_jobs.json`（定时任务）、`data/reports/`、`data/backups/`、`data/logs/`、`data/awr_uploads/`。

### 1.2 六条独立证据（互相印证）

1. **`db/user_management_schema.sql` 头部注释直接写死**：`-- 数据库: SQLite (pro_data/um_rbac.db)`
2. **schema 全是 SQLite 方言**：`INTEGER PRIMARY KEY AUTOINCREMENT`、`INSERT OR IGNORE`、`UNIQUE(user_id, role_id)`
3. **`db_manager.py` 是裸 `sqlite3`**：`conn = sqlite3.connect(self._db_path)`、`PRAGMA journal_mode=WAL`、`PRAGMA foreign_keys=ON`
4. **`dal.py` 同样**：`DEFAULT_DB_PATH = str(INSPECTION_DB)`、`conn.executescript(sql)`、`row_factory = sqlite3.Row`
5. **`.env.example`（1321 字节）里没有任何数据库配置** —— 全文只有 SMTP 邮件段 + Webhook 段。
   （此前把 `.env.example` 当成"数据库配置入口"是**误判**，本次逐行读完纠正。）
6. **上游安装方式只有三种，没有 MySQL 后端**：`docs/install/INSTALL_zh.md` = Docker / 源码 / PyInstaller 打包；
   `deploy/docker-compose.yml` 只有 `dbcheck_data:/app/data` 等三个 volume，**没有 mysql service**。

### 1.3 容易误认的干扰项

`deploy/requirements.txt` 里的 `pymysql>=1.0.0`、`psycopg2-binary`、`oracledb`、`dmpython`、`pyodbc`、
`pymongo`、`redis`、`jaydebeapi`、`JPype1` —— 这些是**巡检"被巡检目标库"用的驱动**（README 的
「数据库 / 驱动 / 默认端口」表），**不是 RaccoonX 自身存储的后端**。`modules/driver_registry.py`
注册它们用于建立对目标库的连接。

> 这也解释了一个容易混的点：**RaccoonX 巡检生产库时是直连目标库**，与 Archery 是两套完全独立的连接，
> 它从不经过 Archery 的元数据库。

## 二、结论：不能复用 Archery 的 MySQL 实例

| 判据 | 结论 |
|---|---|
| 上游是否提供 MySQL 存储后端 | **否** —— 无配置项、无代码路径、无安装选项 |
| 改成 MySQL 的工作量 | 需改 `db_manager` / `dal` / `db_history` / `access_schema` / `diagnosis_store` / `instance_manager` 多个模块 |
| 方言兼容 | **不兼容**：`AUTOINCREMENT`→`AUTO_INCREMENT`、`INSERT OR IGNORE`→`INSERT IGNORE`、`PRAGMA` 无对应、`executescript` 无对应、`sqlite3.Row` 语义不同 |
| 长期维护成本 | 上游 CHANGELOG 已 93KB，2026-10-28 当天仍在推 tag → **每次升级都要重打补丁** |
| 密钥管理 | `.db_key`（Fernet）与数据文件同域是上游刻意设计；拆到 MySQL 后密钥需单独托管，反而增加风险面 |
| **综合** | **不可行，且不应该做** |

**正确做法**：RaccoonX 的 SQLite 落在本地磁盘（`/dbdata/raccoonx/data/`），与 Archery 的 MySQL 完全隔离。
上游 `modules/core/paths.py` 专门写了「数据根与资源根分离（#66）」来保证 SQLite 落在可写数据目录而非分发包内，
这套路径设计本身就是要留在本地的。

### 澄清一个易混概念

"共享"真正成立的是 **同一批被巡检的目标库**（110 prod 的 19 个 instance），而不是 Archery 的元数据库。
RaccoonX 不写 Archery 元库一个字节。

## 三、110 prod 现网实测（2026-10-28，全部只读探测）

| 项 | 实测值 |
|---|---|
| CPU | 8 核 |
| 内存 | 7802 MB 总 / 6521 used / 158 free / 1122 buff-cache / **896 available** |
| Swap | 16383 MB，**已用 4889 MB（4.78 GB）** —— 系统已在吃 swap |
| `/` | 63G 总 / 9.6G 用 / 54G 空闲 (16%) |
| `/dbdata` | 100G 总 / 29G 用 / **71G 空闲 (29%)** |
| inode `/dbdata` | 5242.7 万，总用 5.9 万 (1%) |
| 5003 端口 | **空闲** ✅ |
| 9123 | gunicorn 5 进程（1 master + 4 worker，unit 里 `-w 4`） |
| 3306 / 6379 | mysqld / redis-server |
| 80 | **Apache httpd 2.4.6**（6 进程）；nginx 1.20.1 装着但没监听 80 |
| Python | `/usr/local/bin/python3` = **3.9.10**；`/usr/bin/python3` = 3.6；**无 3.10+** |
| Archery venv | `/dbdata/archery_v114_c9236a0/venv` = Python 3.9.10 |
| SELinux / firewalld | Permissive / inactive（iptables INPUT policy ACCEPT） |
| archery 用户 | uid=1000(archery) gid=1000 |
| load / 运行时长 | 0.20 / 0.15 / 0.14；up 1321 天 |

### 内存占用分布（ps RSS）

| 进程 | 数量 | 单个 RSS | 小计 |
|---|---|---|---|
| mysqld | 1 | 2800 MB | **2.80 GB** |
| `java -jar dbscrew-0.0.1-SNAPSHOT.jar`（cwd `/home/document`，`-Xms2g -Xmx4g`，已跑 222 天） | 1 | 1582 MB | **1.58 GB** |
| gunicorn | 5 | 255~278 MB | 1.35 GB |
| python（qcluster worker） | 8 | 215~226 MB | **1.77 GB** |
| Yearning | 1 | 168 MB | 0.17 GB |

相关参数：MySQL `innodb_buffer_pool_size = 4G`、`max_connections = 2000`；
qcluster `.env` 只有 `Q_CLUSTER_NAME=110prod`，**未设 `Q_CLUSTER_CONCURRENCY`** → django-q2 默认并发（实测 8 个 worker）。

## 四、RaccoonX 部署资源评估

评估口径：**裸机 systemd + 独立 venv + 源码部署**（本项目部署偏好：134/110 均为裸机，不用 Docker），
**只巡检 MySQL**（不启用 Oracle/DM8/SQLServer 等 JDBC 插件）。

### 4.1 内存

| 组成 | 估算 | 依据 |
|---|---|---|
| web 进程基线 | 350~500 MB | Flask + Flask-SocketIO + gevent + numpy + pandas + oracledb/psycopg2/JPype1/pyodbc 等驱动 import 后常驻 |
| 巡检任务并发 | 每任务 30~150 MB | 结果集 + pandas DataFrame；50 万行全表扫描类 SQL 会贴近上限 |
| SQLite WAL 页缓存 | 10~50 MB | `PRAGMA journal_mode=WAL` |
| 报告生成临时 | 50~150 MB 峰值 | reportlab / python-docx / docxtpl |
| **常驻合计** | **400~700 MB** | 不启用 JDBC 插件 |
| **巡检高峰合计** | **1.0~1.5 GB** | |
| （若启用 JDBC 插件） | +250~400 MB | JPype1 需常驻 JVM —— **纯 MySQL 巡检不需要，可省** |

### 4.2 磁盘

| 项 | 估算 |
|---|---|
| 源码 + `drivers/`（~40 个 jar：ojdbc8 / mssql-jdbc / DmJdbcDriver / kingbase / postgresql / tidb …） | 300~500 MB |
| venv（~30 个包，含 numpy/pandas/oracledb/psycopg2-binary/JPype1/pyodbc/reportlab） | 600~900 MB |
| Python 3.11 源码编译产物 | 150~250 MB |
| `data/` 七个 SQLite 库（初始） | < 50 MB |
| `data/reports/` Word/PDF 报告累积 | **按 5 GB 预留 + 轮转** |
| `data/history.db` 巡检快照增长 | 数百 MB / 月量级 |
| `data/logs/` | 需 logrotate，按 2 GB 预留 |
| **静态合计** | **约 1.1~1.7 GB** |
| **含报告与日志滚动** | **约 8 GB** |

`/dbdata` 空闲 71 GB → **磁盘不是约束**。

### 4.3 CPU

巡检主要是远程库 I/O 等待，本机 CPU 占用低；报告生成峰值约 1 核。
**8 核完全不构成瓶颈**，无需额外规划。

### 4.4 其他前置条件

| 项 | 要求 | 110 prod 现状 | 结论 |
|---|---|---|---|
| Python | **3.10+**（README 明确标注） | 3.9.10 / 3.6 | ❌ **不满足，必须新装 3.11**（源码编译约 5~8 分钟） |
| 端口 | 5003 | 空闲 | ✅ |
| JDK | 仅 JDBC 插件需要 | 已有 JDK | ✅ 纯 MySQL 巡检可省 JVM，省 300~400 MB 内存 |
| Ollama 本地模型 | `qwen3:30b`（~18GB）+ `nomic-embed-text` | 内存/磁盘都放不下 | ⚠️ **AI / RAG 功能不可用**，需明确关闭 |
| 磁盘 | ~8 GB | 71 GB 空闲 | ✅ |

## 五、同机部署判定与内存腾挪方案

**判定：内存是唯一硬约束。** 110 prod available 896 MB、swap 已用 4.78 GB，
RaccoonX 常驻 400~700 MB 虽塞得进，但巡检高峰会把系统推进 swap，拖慢 Archery（9123 是生产工单入口）与 MySQL。

腾挪方案（按性价比排序）：

| # | 动作 | 可腾 | 风险 | 归属 |
|---|---|---|---|---|
| 1 | qcluster worker 8 → 3（`.env` 加 `Q_CLUSTER_CONCURRENCY=3`） | **~1.1 GB** | 异步任务并发下降，需观察 | 我（需发版窗口） |
| 2 | gunicorn `-w 4` → 3 | ~270 MB | 并发下降 | 我（需发版窗口） |
| 3 | MySQL `innodb_buffer_pool_size` 4G → 2G | ~1~2 GB | **生产 MySQL 参数变更** | DBA 决策 |
| 4 | `java dbscrew`（PID 872，RSS 1.58 GB，已跑 222 天） | ~1.5 GB | **是另一个业务系统，不在本项目处置范围** | 业务方确认 |

**方案 1 + 2 即可腾出 ~1.4 GB**，叠加现有 896 MB → 可用约 2.3 GB，
足够 RaccoonX 常驻 400~700 MB + 巡检高峰，**无需动生产 MySQL 参数，也无需动 dbscrew**。

## 六、与已有设计文档的关系

`docs/designs/2026-10-28_raccoonx-integration-design-v2.md` §9 部署章节写的是**双机拓扑**
（134 dev 与 110 prod 各装一份）。本评估是**同机方案**。

- **不推翻 v2**：v2 的数据模型（3 张表）、接口契约、django-q2 异步机制、前端 5 个页面、
  权限模型全部与部署拓扑无关
- 只需替换 v2 §9 的「双机 → 同机」部分，以及 §11 里程碑里的部署前置条件（**新增「内存腾挪」一项**）
- v2 §9 的部署形态（5003 端口 + systemd + 独立 venv）与本评估一致，**不用改**
- 若最终采纳同机，本评估文档即成为 v2 §9 的依据

## 七、本次踩到的坑（已实测，避免后续重犯）

1. **`raw.githubusercontent.com` 不通**（本地与 134 dev 均 20 秒 0 字节）→
   改走 `api.github.com/repos/{owner}/{repo}/contents/{path}?ref={tag}`，返回 base64 需解码
2. **GitHub 默认分支是 `main` 不是 `master`** → `master` 的 tarball 404
3. **本地 PowerShell 单引号包裹的远程命令里，双引号会被本地 shell 吞掉** →
   `ssh host 'echo "=== CPU ==="; ...'` 报 `syntax error near unexpected token '('`。
   可靠做法：**写脚本文件 → scp → 远端 `bash` 执行**（本次三个探测脚本全部走这条路）
4. **`.env.example` 不等于"数据库配置入口"** —— 凭文件名推断会误判，必须读完 1321 字节全文

## 待确认清单

1. 是否采纳同机方案（vs v2 原定双机拓扑）
2. 是否同意执行 qcluster / gunicorn 收敛（腾挪方案 1 + 2）
3. Ollama AI 功能在 110 prod 明确放弃（无资源）
4. Python 3.11 是否允许编译安装到 110 prod（还是只留在 134 dev）

## 边界说明

本次为**只读评估**：未在 110 prod 安装任何东西，未改任何配置，未重启任何服务。
探测脚本（本地 + 远端 `/tmp`）已全部清理。
