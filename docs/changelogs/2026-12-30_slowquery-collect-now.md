# 慢查日志 —— 「立即采集慢日志」按钮（手动触发 DB 侧慢日志分析）

> **日期**：2026-12-30
> **需求**：慢查日志原先只能靠 DB 主机的定时任务每天分析一次（01:00 封口切割 / 01:10 pt-query-digest 分析），
> 想在页面上点一下就立刻把现有慢日志分析掉，不用等隔夜。
> **归属**：`sql/extensions/slowquery_analyzer/`（现有慢查分析 app 内的增量，不新建 app）
> **关联设计**：`docs/designs/2026-12-30_slowquery-collect-now-design.md`
> **关联架构图**：`docs/designs/2026-12-22_slowquery-analysis-export-design.html` §14

---

## 1. 现状（摸底结论）

### 1.1 慢日志是怎么进 Archery 的

DB 主机（`172.20.2.205`，hostname `cluster1`）上的 crontab：

| 时间 | 脚本 | 作用 |
|---|---|---|
| `01:00` | `/dbdata/scripts/cut_slow_log.sh` | **封口切割**：`SET GLOBAL slow_query_log=0` → 把 `slow.log` 改名成 `slow-YYYY-MM-DD_HHMMSS.log` → `=1` |
| `01:10` | `/dbdata/scripts/analyze_slowlog.sh` | 对**已封口的归档文件**跑 pt-query-digest → 写进 `172.20.2.110:3306/archery` 的 `mysql_slow_query_review` / `mysql_slow_query_review_history` |
| 每 2 小时 | `/dbdata/scripts/p_s_digest.sh` | performance_schema digest 快照 |

两个脚本都在 `/dbdata/scripts/` 下，**不在本仓库**。

### 1.2 Archery 侧此前**没有**任何手动触发入口

| 已有入口 | 做什么 | 触发者 |
|---|---|---|
| `POST /slowquery/analysis/start/`（一键分析） | 分析**勾选**的指纹 | 人点 |
| `POST /slowquery/analysis/start_topn/`（分析 TOP N） | 分析**按排序键前 N 条**的指纹 | 人点 |
| `POST /slowquery/analysis/start_single/` | 分析单条 | 人点 |

⇒ 「立刻把现有慢日志采集入库」这件事**在 Archery 侧完全缺失**，只能等隔夜。

### 1.3 prod 实测数据规模（2026-12-30 探针）

| 项 | 值 |
|---|---|
| `mysql_slow_query_review_history` | 37,193 行 / **5,362 个 distinct 指纹**，跨度 2026-09-30 ~ 12-30 |
| **每天新增指纹** | **2,700 ~ 2,900 个** |
| 12-30 当天 | 315 个（`hly_accesscard` 占 273） |
| **已成功分析过的** | **28 个指纹**（`slowquery_analysis_item` 全 success）⇒ 几乎全都没分析过 |
| `slowquery_analysis_batch` | 10 条，全部 `trigger_type='batch'`、创建人 `mkq` / `archery` ⇒ **全是人点出来的，没有定时任务** |

### 1.4 澄清一个曾经的前提

「慢查日志是定任务每天分析一次」——**Archery 侧没有任何周期任务在分析慢日志**：

- `django_q_schedule` 里周期任务只有 2 个（`同步钉钉用户ID` = D 型、`ddl_sync_audit_log_archive` = I 型），
  其余 517 条是一次性（O 型）`sql.query.kill_query_conn`；
- 系统 crontab / systemd timer 里**没有任何慢查相关条目**。

⇒ 每天跑的是 **DB 主机上的 pt-query-digest 管道**（§1.1），不是 Archery 的分析引擎。
本需求要做的是给**那套管道**加一个手动触发口。

---

## 2. 功能定义

### 2.1 按钮做什么

在慢查日志页（`/slowquery/`）的工具条上新增一个 **「立即采集慢日志」** 按钮：

```
点击 → POST /slowquery/analysis/collect/preview/     （先看会发生什么）
     → 弹窗确认（显示将要封口哪个文件、将要分析几个归档、写往哪）
     → POST /slowquery/analysis/collect/start/          （真正执行，异步）
     → 轮询 GET /slowquery/analysis/collect/status/<id>/
     → 完成后提示「本次新增指纹 N 个」并可刷新慢日志列表
```

**执行的动作在远端（205）上是严格串行的两步**：

```bash
bash /dbdata/scripts/cut_slow_log.sh        # ① 封口切割（先）
bash /dbdata/scripts/analyze_slowlog.sh     # ② pt-query-digest 分析（后）
```

### 2.2 为什么必须串行（不能颠倒、不能并行）

`analyze_slowlog.sh` 的状态机制是「**已处理文件清单**」（`/dbdata/scripts/.analyzed_slowlogs.list`），
**不是 `--since` 时间窗**。脚本自己的注释写明了原因：

> 旧版用「上次运行结束时间」当 `--since` 下界，而**切割在分析之后**，
> 于是每天「上次运行结束 → 切割」这 1 小时的查询进了归档却没人读。
> 实测：一天 284655 条查询只进 273490 条（96.1%），547 个 SQL 指纹只进 325 个（59.4%）。

⇒ **先切后析**。切在前、析在后，则本小时及之前的日志全部进入归档并被分析；
顺序颠倒 ⇒ 每次手动触发都会漏掉一段。

### 2.3 幂等性（可以反复点）

| 机制 | 位置 | 效果 |
|---|---|---|
| `flock -n` | `cut_slow_log.sh` 的 `/dbdata/script/.cut_slow_log.lock` | 同时只允许一个切割实例 |
| `flock -n` | `analyze_slowlog.sh` 的 `/tmp/analyze_slowlog.lock` | 同时只允许一个分析实例 |
| 已处理文件清单 | `/dbdata/scripts/.analyzed_slowlogs.list` | 同一个归档文件不会被分析两次 |
| `STATE_FILE` 键 | `文件路径\|大小\|mtime` | 文件变了（重新封口）才会被重新分析 |

⇒ **点第二次不会重复写同一批数据**；但每次点都会**新产生一个归档文件**（因为每次都重新封口一次），
所以反复点会让归档碎片化 —— 这与每天 01:00 的行为一致，不是新问题。

### 2.4 封口的影响（必须在弹窗里说清）

`cut_slow_log.sh` 的封口动作对生产 MySQL 的影响：

1. `SET GLOBAL slow_query_log = 0`（**瞬时关闭慢日志**，约 1 秒）；
2. `mv slow.log slow-YYYY-MM-DD_HHMMSS.log`；
3. `SET GLOBAL slow_query_log = 1`（MySQL 关闭旧 fd、在 `@@slow_query_log_file` 上新建活动日志）。

⇒ 这**不是**「删除数据」，但会在封口的那一两秒里**丢一小段慢日志**（MySQL 关闭期间不写日志）。
这是每天 01:00 已经在做的事（crontab 就是它），手动触发只是把同一件事提前。

脚本本身已做加固（读 `@@slow_query_log_file` 不硬编码、失败即停手不改文件、密码不进 `ps`、7 天保留期）。

---

## 3. 安全设计

### 3.1 命令**写死在代码里**，前端不能传任何命令

| 项 | 来源 | 可否被前端影响 |
|---|---|---|
| 主机 / 端口 / SSH 用户 | 环境变量配置 | **否** |
| 私钥路径 / 口令 | 环境变量配置 | **否** |
| 脚本目录 | 环境变量配置 | **否** |
| **要执行的命令** | **代码里拼好的常量** | **否** |

只允许两个固定命令：`cut_slow_log.sh`（可选 `--dry-run`）与 `analyze_slowlog.sh`（可选 `--dry-run`）。
**不接受任何来自请求的命令片段、路径或参数**。

### 3.2 独立权限

新增权限 **`sql.slowquery_collect`**（与 `sql.slowquery_analyze` 分开）。

理由：采集会**动生产的慢日志开关**（封口），比"读慢日志 + 出报告"危险一个量级，
不能和分析权限混在一起。

> ⚠️ **上线注意**：权限不会自动生效，需在 admin 给对应用户组勾上 `slowquery_collect`，
> 否则按钮不显示（不是 403）。与 `delete_releasebatch` 同款注意事项。

### 3.3 凭据

Archery 应用以 `archery` 用户运行（`archery-prod-gunicorn` 的 `User=archery`）。
prod 实测：**`archery` 用户没有 `~/.ssh`，不能免密登录 205**；root 名下的 `/root/.ssh/id_rsa` 可以。

⇒ 两种落地方式（配置项二选一）：

| 方式 | 配置 | 运维动作 |
|---|---|---|
| **私钥路径**（推荐） | `CUSTOM_SLOWQUERY_COLLECT_KEY_PATH` | 把私钥放到 `archery` 名下（`/home/archery/.ssh/id_rsa`，600） |
| 口令 | `CUSTOM_SLOWQUERY_COLLECT_PASSWORD` | — |

私钥**不入库**（只存路径）；口令走环境变量（`.env`）。

### 3.4 执行位置

远端执行通过 **paramiko**（`sql/utils/ssh_tunnel.py` 已依赖 `paramiko`，venv 里已有 1.x）。

---

## 4. 配置项（全部走环境变量，`env()` 必须用关键字 `default=`）

| 配置项 | 默认 | 说明 |
|---|---|---|
| `CUSTOM_SLOWQUERY_COLLECT_ENABLED` | `False` | 总开关，关掉时按钮不显示、端点返回"未启用" |
| `CUSTOM_SLOWQUERY_COLLECT_HOST` | `""` | 慢日志主机（prod 是 `172.20.2.205`） |
| `CUSTOM_SLOWQUERY_COLLECT_PORT` | `22` | SSH 端口 |
| `CUSTOM_SLOWQUERY_COLLECT_USER` | `root` | SSH 用户 |
| `CUSTOM_SLOWQUERY_COLLECT_KEY_PATH` | `""` | 私钥路径（与口令二选一） |
| `CUSTOM_SLOWQUERY_COLLECT_PASSWORD` | `""` | SSH 口令（与私钥二选一） |
| `CUSTOM_SLOWQUERY_COLLECT_SCRIPT_DIR` | `/dbdata/scripts` | 脚本目录 |
| `CUSTOM_SLOWQUERY_COLLECT_TIMEOUT` | `1800` | analyze 阶段的 SSH 超时（秒） |
| `CUSTOM_SLOWQUERY_COLLECT_CUT_TIMEOUT` | `120` | cut 阶段的 SSH 超时（秒） |

> 不在 `settings.py` 硬编码任何主机/凭据。

---

## 5. 端点与数据模型

### 5.1 端点

| 方法 | 路径 | 权限 | 作用 |
|---|---|---|---|
| POST | `/slowquery/analysis/collect/preview/` | `sql.slowquery_collect` | 跑两个脚本的 `--dry-run`，返回将要发生什么（**不动任何文件**） |
| POST | `/slowquery/analysis/collect/start/` | `sql.slowquery_collect` | 真正执行（**异步**，django-q），返回 task_id |
| GET | `/slowquery/analysis/collect/status/<id>/` | `sql.slowquery_collect` | 轮询状态与结果 |

### 5.2 数据模型 `SlowQueryCollectTask`

| 字段 | 说明 |
|---|---|
| `status` | `running` / `success` / `failed` |
| `host` | 执行目标主机 |
| `cut_output` / `analyze_output` | 两步的原始输出（留证，便于对账与排障） |
| `files_analyzed` / `fingerprints` / `events` | 本次分析的文件数 / 新增指纹数 / 事件数 |
| `skipped` / `failed_files` / `degraded` | 跳过 / 失败 / 降级（截断）计数 |
| `created_by` / `created_by_display` | 触发人 |
| `create_time` / `finish_time` | 时间 |
| `error_message` | 失败原因 |

### 5.3 输出解析（从脚本固定文案里取）

| 脚本输出 | 解析成 |
|---|---|
| `INFO: 完成：新分析 N 个（其中降级 M 个），已处理跳过 K 个，失败 F 个` | `files_analyzed` / `degraded` / `skipped` / `failed_files` |
| `INFO: 完成 <file>  事件=N  指纹=M  截断=0` | 累加 `events` / `fingerprints` |

> 脚本的 `rc`：全部成功 `0`，有文件失败 `1`。

---

## 6. 前端

- 按钮放在**慢日志统计 tab 的工具条**（`#slowquery-batch-toolbar` 同一区域），文案「立即采集慢日志」。
- 权限不足（无 `sql.slowquery_collect`）时**按钮不渲染**（与 `slowquery_analyze` 的处理一致）。
- 点击 → 先 `preview` → 弹窗展示两段 dry-run 输出 + 确认按钮 → 确认后 `start` → 轮询 `status`。
- 完成后提示本次结果，并提示"去慢日志统计 tab 刷新查看新入库的指纹"。

---

## 7. 验证纪律与边界

| 场景 | 做法 |
|---|---|
| 单测 | `tests/test_slowquery_collect.py`：命令拼装（**不得含前端输入**）、输出解析、权限、端点 |
| 端到端真跑 | **134 dev** 上用**假远端**（dev 本机 + 假 `cut/analyze` 脚本）验证整条编排链路 —— **不碰 205** |
| 真实 E2E | 在 **110 prod** 上由用户点按钮触发（会封口 205 的慢日志并写 110 的 archery 库 ⇒ 属生产变更，需当轮授权） |
| 清理 | 假远端脚本与临时文件验证完即删；账号/凭据不落测试数据 |

> ⚠️ **134 dev 登不上 205**（`Permission denied`），所以 dev 只能验证"编排逻辑对不对"，
> **验证不了"真跑 205 会不会成功"**。真实 E2E 必须落在 prod。

---

## 8. 遗留与后续

1. **客户端侧并发治理**：即使立刻采集，prod 常态并发连接仍有 17~23 条，
   采集进来的指纹一天 2,700~2,900 个，Archery 侧分析引擎单批上限 100 条
   ⇒ 采集得越勤，"待分析"的欠账涨得越快。限并发仍要做
   （见 `docs/changelogs/2026-12-29_110prod-gunicorn-worker-stall.md` §11.4）。
2. **多主机**：当前设计是**单机**（`CUSTOM_SLOWQUERY_COLLECT_HOST` 一个）。
   prod 的慢日志来源其实有 3 台（`205` / `158:6446` / `21:3306`），
   现在靠各自的 crontab 各自采集。若要统一，需把主机清单升级成模型。
3. **归档碎片化**：每次手动触发都会新切一个归档文件。归档保留 7 天、
   `analyze_slowlog.sh` 只处理 `slow-2*.log` ⇒ 碎片不影响正确性，但会让目录变多。
4. **`--max-files`**：脚本支持限制单次处理的文件数。本期不暴露给前端（保持"一次全量"语义）。

---

## 9. 实施记录（134 dev 真跑）

### 9.1 真跑抓到的两个 bug（本轮修掉）

| # | 症状 | 根因 | 修法 |
|---|---|---|---|
| 1 | django-q worker 报 `ModuleNotFoundError: No module named 'sql.extensions.slowquery_analyzer.services.models'` | `services/collect.py` 里写了 `from .models import SlowQueryCollectTask` —— 但 models 在 **app 根**，不在 `services/` 下 ⇒ `.models` 被解析成 `services.models` | 改成 `from ..models import ...`（单测 `test_run_task_*` 一上手就抓到） |
| 2 | 同步完代码后，worker 仍执行**旧代码** | django-q worker 是常驻进程，`sys.modules` 里还是启动时导入的旧模块 | **改了 app 内代码必须重启 qcluster**（不只是 gunicorn） |

> 第 2 条的迷惑性：traceback 显示的行号来自**磁盘上的新文件**，执行的是**内存里的旧代码**
> ⇒ 报错文本与新代码完全对不上号，极易误判成"改得不对"。
> 判定方法：看 traceback 里那一行的**内容**是不是新代码（本次显示的是新加的注释行）。

### 9.2 dev 假远端怎么搭的（不碰 205、不碰 prod）

| 组成 | 做法 | 为什么这么搭 |
|---|---|---|
| 假目标机 | `CUSTOM_SLOWQUERY_COLLECT_HOST=127.0.0.1`（dev 本机） | 不碰 205 / prod |
| 凭据 | archery 用户自己的 **ed25519** 私钥，公钥放进 dev 的 root 授权文件 | 走**真实 sshd + 真实 paramiko**，不是 mock |
| 假脚本 | `/opt/archery/prod/_fake_slow_scripts/{cut,analyze}_slowlog.sh` | 输出格式照抄真脚本；**analyze 写 stderr**（真脚本就是写 stderr） |
| 远端账号 | `root` | 与生产一致（205 上的脚本要 root 才能 `SET GLOBAL slow_query_log`） |

真跑结果（HTTP，登录 `collect_test` **非超管**账号）：

```
[PASS] 登录成功
[PASS] preview 返回 status=0 / 目标主机 127.0.0.1 / 封口 rc=0 / 分析 rc=0
[PASS] 封口输出含 [dry-run]
[PASS] 分析输出含 [dry-run]（走 stderr，也被合并进来）   <= 证明 set_combine_stderr 生效
[PASS] start 返回 status=0 / 拿到 task_id
[PASS] 终态 success：归档 2 / 指纹 580 / 事件 285855 / 跳过 8 / 失败 0
[PASS] 有封口输出留档 / 有分析输出留档
[PASS] 最近采集记录端点
[PASS] 慢日志页 200，渲染出「立即采集慢日志」按钮与采集弹窗
[PASS] 带恶意 query 参数仍返回 status=0（注入无效）
失败项: 0
```

**先切后析的落地证据**（假脚本的执行日志，顺序不能反）：

```
cut 2026-12-30 11:18:04 pid=46915
analyze 2026-12-30 11:18:04 pid=47178
```

单测：`tests/test_slowquery_collect.py` **21 passed**；
慢查全量回归：**217 passed**。

### 9.3 权限单测为什么不能走 HTTP 403

134 dev 的 MySQL 装了 `connection_control` 插件 ⇒ 打 403 路径时**错误页渲染链会把 MySQL 连接掐断**
（`MySQLdb.OperationalError: (2006, '')` + 事务 broken）。这是 **dev 环境既有行为**
（见 `docs/changelogs/2026-12-22_slowquery-phase1-l1-l2-report.md` 第六节；
对照脚本 `tests/test_probe_403_upstream.py` 对上游 `ddl_sync` 做同样测试，行为完全一样）。

⇒ 本轮权限用例改成**直接调被装饰的 view 函数**并断言抛 `PermissionDenied`，
与仓库既有写法（`tests/test_release_batch_views.py`）一致。

### 9.4 prod 落地的前置条件（已只读核对）

| 项 | 实测结果 | 运维动作 |
|---|---|---|
| paramiko | prod venv 是 **paramiko 5.0.0** | 无需装依赖 |
| 私钥 | `/root/.ssh/id_rsa`（PEM RSA）；**用 prod 的 paramiko 实连 205 成功**（`hostname`=cluster1、`id -un`=root） | 把钥匙放到 `/home/archery/.ssh/`（600、archery 可读），或另配一把 |
| 账号 | prod 的 `archery` 用户**没有** `~/.ssh` | 需运维放钥匙 |
| 脚本 | 205 上 `/dbdata/scripts/{cut,analyze}_slowlog.sh` 都在且可执行（19190B / 6182B） | 无需动 |
| 权限 | 权限码由 `sql/migrations/0009_v0_slowquery_collect_perm.py` 建（dev 上已建出） | **还要在 admin 给用户组勾上 `slowquery_collect`**，否则按钮不显示 |
| env | prod `.env` 需加 `CUSTOM_SLOWQUERY_COLLECT_ENABLED=True` + `_HOST=172.20.2.205` + `_USER=root` + `_KEY_PATH=...` | 改完 `.env` 要重启 gunicorn + qcluster |

### 9.5 私钥格式的两个坑

1. **paramiko 对 PEM RSA 私钥的报错是误导性的**：
   dev 上 `connect(key_filename=<PEM RSA>)` 报
   `SSHException encountered RSA key, expected OPENSSH key`。
   真实原因在 `paramiko/pkey.py::_read_private_key` —— 它按 key 类型分派解析器，
   Ed25519/ECDSA 的解析器只认 **OpenSSH 新格式**容器，遇到 PEM 的 RSA 就抛这句
   （同一台机器上直接 `RSAKey.from_private_key_file()` 读 PEM 是**成功**的）。
   ⇒ **稳妥做法：用 ed25519**（`ssh-keygen -t ed25519` ⇒ OpenSSH 新格式），dev 已验证可用。
2. **prod 上那把 PEM RSA 私钥，用 prod 的 paramiko 实连 205 是成功的**
   ⇒ prod 落地不必换钥匙；若要换，优先 ed25519。
3. **★ 追加公钥后必须实测验证，不能只看脚本没报错**：
   2026-12-30 在 dev 上重拉假远端时，"把公钥追加到 root 的 `authorized_keys`"这一步
   **静默没生效**（脚本退出码为 0，但文件行数没变、`ssh` 报 `Permission denied`），
   最终是手动追加 + `sort -u` + `chmod 600` 才通。
   ⇒ 运维在 205 上加公钥后，**必须立刻跑一次 `ssh -i <key> root@205 true`**（或用 paramiko 实连一次）
   确认能登录，再去改 Archery 的 `.env`。

### 9.6 本轮未做 / 遗留

| 项 | 说明 |
|---|---|
| **真跑 205** | 没做 —— 会封口 205 的慢日志并写 110 的 archery 库 ⇒ 生产变更，需当轮授权 |
| **prod 未上线** | 代码入库了，但 prod 的 `.env`、私钥、权限勾选都还没做 |
| dev 清理 | 假远端脚本、测试私钥与授权、采集 env 配置、测试账号、测试任务行**已清空**；迁移与表、权限码保留 |
| 全量测试 | 8 个失败**与本轮无关**：`test_dingtalk_oa_integration.py` / `test_dingtalk_person_notifier.py` / `test_probe_403_upstream.py`，单跑也复现，报错特征与 9.3 的 403 渲染链一致（本轮未碰钉钉扩展任何文件） |

