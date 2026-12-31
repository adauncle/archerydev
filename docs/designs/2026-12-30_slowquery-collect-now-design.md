# 慢查日志 —— 「立即采集慢日志」设计稿

> **日期**：2026-12-30
> **状态**：已实施（134 dev 假远端端到端验证通过；prod 真实 E2E 待授权）
> **关联 changelog**：`docs/changelogs/2026-12-30_slowquery-collect-now.md`
> **关联架构图**：`docs/designs/2026-12-22_slowquery-analysis-export-design.html` §14

---

## 1. 要解决的问题

慢日志进 Archery 靠的是 **DB 主机上的 pt-query-digest 管道**：

```
cluster1(205)  01:00  cut_slow_log.sh      封口切割  slow.log → slow-YYYY-MM-DD_HHMMSS.log
               01:10  analyze_slowlog.sh   pt-query-digest → 写入 110/archery 的 review/history 表
```

 ⇒ 数据**每天只进来一次**，且只在凌晨。想在白天立刻把现有慢日志分析掉，只能等隔夜。

本设计给这条管道加一个**手动触发口**，位置是 Archery 的慢查日志页。

**注意区分两个"分析"**（这是本需求最容易混淆的一点）：

| | 在哪 | 做什么 | 产出 |
|---|---|---|---|
| **采集（本期）** | DB 主机 205 | pt-query-digest 解析慢日志文件 | 指纹 + 指标**入库** |
| **分析报告（已有）** | Archery 应用 | 规则 / soar / EXPLAIN 诊断 | 整改建议**报告** |

采集完 → 慢日志列表多出新指纹 → 用户用已有的「一键分析 / 分析 TOP N」出报告。
**本期不自动接分析报告**（两件事混在一起会让"采集成功但报告失败"难以定位）。

---

## 2. 链路

```
┌────────────────────────────────────────────────────────────────┐
│ 浏览器  /slowquery/  慢日志统计 tab                              │
│   [立即采集慢日志]  ← 仅 sql.slowquery_collect 可见              │
└───────────────┬────────────────────────────────────────────────┘
                │ ① POST collect/preview/          （只读：--dry-run）
                │ ② POST collect/start/             （异步）
                │ ③ GET  collect/status/<id>/       （轮询）
                ▼
┌────────────────────────────────────────────────────────────────┐
│ Archery 应用（172.20.2.110，User=archery）                      │
│  views.collect_*  →  services/collect.py  →  services/remote.py │
│                                        │                        │
│                              paramiko │ exec_command            │
└────────────────────────────────────────┼────────────────────────┘
                                         ▼
┌────────────────────────────────────────────────────────────────┐
│ 慢日志主机 cluster1（172.20.2.205）                              │
│   ① bash /dbdata/scripts/cut_slow_log.sh        ← 必须先        │
│   ② bash /dbdata/scripts/analyze_slowlog.sh     ← 必须后        │
│      └─ pt-query-digest --review/--history → 172.20.2.110/archery│
└────────────────────────────────────────────────────────────────┘
```

---

## 3. 三个不可让步的约束

### 3.1 顺序：先切后析

`analyze_slowlog.sh` 的状态是「已处理文件清单」而不是 `--since` 时间窗
（脚本注释：旧版用时间窗导致每天漏 1 小时，**实测 547 个指纹只进 325 个**）。
⇒ 手动触发同样必须 **先封口、再分析**，否则每次都漏一段。

### 3.2 幂等：脚本自带三道锁

| 机制 | 位置 | 作用 |
|---|---|---|
| `flock -n` | cut 的 `.cut_slow_log.lock` | 同时只允许一个切割 |
| `flock -n` | analyze 的 `/tmp/analyze_slowlog.lock` | 同时只允许一个分析 |
| 已处理文件清单 | `.analyzed_slowlogs.list` | 同一归档不重复分析 |

⇒ **反复点安全**。但每次点会新切一个归档文件（与每天 01:00 同性质）。

### 3.3 命令写死：前端不能注入

主机/凭据/脚本目录来自**环境变量**，**要跑的命令是代码里的常量**。
前端能传的只有"要不要执行"，不能传任何命令、路径、参数。

---

## 4. 代码落点

| 文件 | 职责 |
|---|---|
| `sql/extensions/slowquery_analyzer/services/remote.py` | paramiko SSH 执行器：连、跑、收、超时、错误归一 |
| `sql/extensions/slowquery_analyzer/services/collect.py` | 编排：拼固定命令、串行两步、解析输出成结构化结果 |
| `sql/extensions/slowquery_analyzer/models.py` | `SlowQueryCollectTask`（一次触发一条记录，留证） |
| `sql/extensions/slowquery_analyzer/views.py` | `collect_preview` / `collect_start` / `collect_status` |
| `sql/extensions/slowquery_analyzer/urls.py` | 3 条路由 |
| `sql/templates/slowquery.html` | 按钮 + JS（preview → 确认弹窗 → start → 轮询） |
| `archery/settings.py` | `CUSTOM_SLOWQUERY_COLLECT_*`（env，关键字 `default=`） |
| `sql/models.py` | 权限 `slowquery_collect` |
| `tests/test_slowquery_collect.py` | 单测 |

---

## 5. 接口

### 5.1 `POST /slowquery/analysis/collect/preview/`

在远端跑两个脚本的 `--dry-run`，把两段输出原样带回（**不动任何文件**）。

### 5.2 `POST /slowquery/analysis/collect/start/`

异步执行（django-q `async_task`），立即返回 `task_id`。
后台依次跑 cut → analyze，最后把结果写进 `SlowQueryCollectTask`。

### 5.3 `GET /slowquery/analysis/collect/status/<id>/`

返回 `status` / `files_analyzed` / `fingerprints` / `events` / `skipped` / `failed_files` / `degraded` 与两段原始输出。

---

## 6. 输出解析

脚本输出是固定文案，直接正则取：

```
INFO: 完成：新分析 N 个（其中降级 M 个），已处理跳过 K 个，失败 F 个
INFO: 完成 <file>  事件=N  指纹=M  截断=0
```

| 解析项 | 来源 |
|---|---|
| `files_analyzed` / `degraded` / `skipped` / `failed_files` | 第一行 |
| `events` / `fingerprints` | 第二行累加 |

脚本 `rc`：成功 `0`，有文件失败 `1`。

### 6.1 事件数与指纹数必须**分开**解析（2026-12-30 真跑后补）

**线上「指纹=」后面不一定是数字** —— 远端 `analyze_slowlog.sh` 的 `parse_unique` 对
pt-query-digest 3.5.2 的紧凑计数（`1.44k unique`）解析失效，会把整行文本塞进去：

```
INFO: 完成 slow-2026-12-30_135026.log  事件=5007768  指纹=# Overall: 5.01M total, 1.44k unique, ...  截断=0
```

⇒ **一条正则同时匹配事件与指纹**会整条失配 ⇒ 指纹与事件**双双变 0**
（110 prod 任务 #1 实测；数据其实是对的，是计数坏了）。
详见 `docs/changelogs/2026-12-30_slowquery-collect-count-parse-fix.md`。

因此定死三条规则：

| 规则 | 内容 |
|---|---|
| 拆开 | 事件数与指纹数用**两条独立正则**取，一个坏掉不连累另一个 |
| 容错 | 「指纹=」不是纯数字时，从坏值里反解 `([\d.]+)([kKmM]?) unique`，`k`→×1000、`M`→×1,000,000 |
| 不猜 | 解析不出就置 0，**不抛异常、不瞎猜** |

另：定位「完成行」时只认 `完成 <file> 事件=` / `完成 <file> 指纹=` 的形状，
**排除对账那两行**（`WARN: 对账不平 ... 日志事件=N`、`INFO: 对账b 不平 ... 报告指纹=N`）
——它们也含「事件=」「指纹=」，混进来会重复计数。

### 6.2 远端脚本侧也要一起修（2026-12-30 已修）

Archery 侧做容错只能保证**页面显示**对；远端 `analyze_slowlog.sh` 的
`parse_total` / `parse_unique` 本身也要修，否则：

- 「对账不平」会**每次都误报**并**误发钉钉告警**（实测误报差值 5,007,763）；
- 「对账 b」那段会因 bash 算术求值报错而**整段不执行**，「降级」判定因此不可信。

已改：`parse_total` / `parse_unique` 都按 `[kK]` / `[mM]` 认单位并用 `%.0f` 输出；
另加数字守卫（`[[ ! "$counted" =~ ^-?[0-9]+$ ]]`、`[[ "$unique" =~ ^[0-9]+$ ]]`），
保证解析再失效时也只是退化成告警，**不会把整段对账搞崩**。

详见 `docs/changelogs/2026-12-30_slowquery-collect-count-parse-fix.md` §7。

---

## 7. 权限与配置

| 项 | 值 |
|---|---|
| 权限 | `sql.slowquery_collect`（独立于 `sql.slowquery_analyze`） |
| 总开关 | `CUSTOM_SLOWQUERY_COLLECT_ENABLED`（默认 `False`） |
| 目标主机 | `CUSTOM_SLOWQUERY_COLLECT_HOST` / `_PORT` / `_USER` |
| 凭据 | `CUSTOM_SLOWQUERY_COLLECT_KEY_PATH`（私钥路径，推荐）或 `_PASSWORD` |
| 脚本目录 | `CUSTOM_SLOWQUERY_COLLECT_SCRIPT_DIR`（默认 `/dbdata/scripts`） |
| 超时 | `_TIMEOUT`（analyze，默认 1800s）/ `_CUT_TIMEOUT`（cut，默认 120s） |

---

## 8. 验证边界（必须写进交付说明）

| 层 | 做法 |
|---|---|
| 单测 | 命令拼装（断言不含任何前端输入）、输出解析、权限、端点 |
| 端到端 | **134 dev + 假远端**（dev 本机 + 假 `cut/analyze` 脚本）验证编排链路，不碰 205 |
| 真实 E2E | **110 prod**（会封口 205 的慢日志 + 写 110 的 archery 库 ⇒ 生产变更，需当轮授权） |

⇒ **dev 验证不了"真跑 205 会不会成功"**（dev 登不上 205），
这一层只能在 prod 上由用户点按钮完成。

---

## 9. 落地清单

### 9.1 prod 上线要做的四件事

| # | 动作 | 说明 |
|---|---|---|
| 1 | 放私钥 | 把能登录 205 的私钥放到 `/home/archery/.ssh/`（600、**archery 可读**）。已只读核对：prod 的 paramiko 5.0.0 用 `/root/.ssh/id_rsa` 实连 205 **成功**。★ 若需要新钥匙：加公钥到 205 的 `authorized_keys` 后**必须实测** `ssh -i <key> root@205 true` 通过再继续 |
| 2 | 配 env | `.env` 加 `CUSTOM_SLOWQUERY_COLLECT_ENABLED=True` / `_HOST=172.20.2.205` / `_USER=root` / `_KEY_PATH=/home/archery/.ssh/<key>` / `_SCRIPT_DIR=/dbdata/scripts` |
| 3 | 迁移 + 重启 | `manage.py migrate slowquery_analyzer sql`；改完 `.env` 与模板 ⇒ **重启 gunicorn 与 qcluster** |
| 4 | 授权 | 在 admin 给用户组勾上 `sql.slowquery_collect` —— **不勾则按钮不显示**（不是 403） |

### 9.2 三个必记的坑

1. **改了 app 内代码必须重启 qcluster**：worker 是常驻进程，`sys.modules` 里还是旧代码；
   而 traceback 的行号来自磁盘上的**新文件** ⇒ 报错文本与新代码对不上号，极易误判成"改得不对"。
2. **权限单测别走 HTTP 403**：dev 的 MySQL 装了 `connection_control` 插件，403 错误页渲染链会掐断连接
   （`(2006, '')` + 事务 broken）⇒ 改成直接调 view 函数断言 `PermissionDenied`。
3. **私钥优先用 ed25519**：paramiko 读 PEM 格式的 RSA 私钥可能报
   `encountered RSA key, expected OPENSSH key`（误导性报错，实际是 OpenSSH 容器解析器的分派问题）。

---

## 10. 上线实施记录（110 prod，2026-12-30）

上线全文见 `docs/changelogs/2026-12-30_slowquery-collect-now-deploy-110prod.md`。
这里只记**设计层面**的变更与遗留。

### 10.1 部署方式：手术式插入（§9.1 四件事之外多了第 0 步）

设计稿 §9.1 列的四件事（放私钥 / 配 env / 迁移+重启 / 授权）之外，
上线前发现一个**必须先解决的前置问题**：

本地仓库的 `archery/settings.py` 与 `sql/models.py` 比 prod **新**，
多出的部分是 `release_batch`（上线批次）功能，而 **prod 上没有这个 app**。

⇒ 整体覆盖会让 `INSTALLED_APPS` 指向不存在的模块，**Django 启动即崩、站点挂掉**。

处置：这两个上游文件**只做定点插入**（内容从本地仓库按标记行原样抽取、base64 传输，
逐字节一致，不手抄），其余 4 个文件整体覆盖。

| 文件 | 处置 | 增量 |
|---|---|---|
| `archery/settings.py` | 定点插入（锚点：`CUSTOM_SLOWQUERY_EXPORT_MASK_LITERAL` 的闭合 `)` 行） | +31 行 |
| `sql/models.py` | 定点插入（锚点：`("slowquery_export", ...)` 行） | +6 行 |
| 其余 4 个 | 整体覆盖（本地为 prod 的纯超集，差异已逐行核对） | +341 / +51 / +89 / +7 |

改写方式：写 `xxx.new` → `py_compile` 通过 → `cat xxx.new > xxx`（truncate 写，
**保留 inode / 属主 / 权限 / SELinux label**）。语法校验失败则不碰原文件。

### 10.2 §9.1 四件事的完成情况

| # | 动作 | 状态 |
|---|---|---|
| 1 | 放私钥 | 完成。`/root/.ssh/id_rsa`（PEM RSA，archery 读不到）复制到 `/home/archery/.ssh/id_rsa`（600、archery 属主），archery 可读已实测。**私钥不入库** |
| 2 | 配 env | 完成。8 项 `CUSTOM_SLOWQUERY_COLLECT_*` 写入 `.env`（`_PASSWORD` 不写，留空走默认值） |
| 3 | 迁移 + 重启 | 完成。`slowquery_analyzer.0004`（建表）与 `sql.0009`（建权限码 id=290）均 OK；**gunicorn 与 qcluster 都重启** |
| 4 | 授权 | 完成（2026-12-30 13:47 补）。DBA(3) 与 DBA组长(14) 均已含 `sql.slowquery_collect`；`mkq` 的 `has_perm` = True，真实渲染确认按钮出现。详见 changelog §11 |

### 10.3 §8 验证边界的兑现

设计稿 §8 写的「真实 E2E 只能在 prod 上由用户点按钮完成」——本轮**只做到只读 preview**：

- 已兑现：真实 view → 权限守卫 → `collect.preview()` → paramiko → 205 → 两个脚本
  `--dry-run` → 解析 → JSON，`cut_rc=0` / `analyze_rc=0`；
- 未兑现：**真跑一次真实采集**（封口 205 + 写 110 的 archery 库）未授权，
  采集任务表仍为 0 行。

### 10.4 设计稿 §6 输出解析补一条

线上脚本在「没有待分析文件」时**不打收尾汇总行**，只打
`INFO: 没有待分析的归档文件（已处理跳过 N 个）`。
设计稿 §6 只写了汇总行那一支 ⇒ 已补第二支解析（代码见 `9c212b2`），
否则页面会把「已处理跳过 N 个」显示成 0，容易被误判成「什么都没跑」。

### 10.5 遗留

| 项 | 说明 |
|---|---|
| 真跑采集 | 需单独授权。采集完的报告仍由人点「一键分析」出（本期不自动接） |
| 单机设计 | 采集目标写死一个 `_HOST`。prod 慢日志来源实际有 3 台（205 / 158:6446 / 21:3306），统一需升级成模型 |
| 每次触发会新切一个归档文件 | 碎片化不影响正确性（analyze 按清单判定），但归档目录会变多 |
| prod 内存 | available 从 1084 MB 降到 412 MB。已排除本次部署成因（mysqld 3.89 GB + Yearning java 1.75 GB 占大头）。**不要调小 `--timeout`** |

### 10.6 授权这一环有个易踩的坑（admin 里勾不生效）

上线后按 §9.1 第 4 步去 admin 勾权限，**勾了却没生效** —— 查下来是**那条权限压根没进组**
（`auth_permission` 里有，组绑定里没有）。

原因是 admin 的组权限页**按 ContentType 分组**，而这里有两个很像的东西：

| ContentType | 条目 | 勾了有用吗 |
|---|---|---|
| `sql \| permission` | 手动触发慢查日志采集（`sql.slowquery_collect`） | **有用** |
| `slowquery_analyzer \| slowquerycollecttask` | 慢查日志采集任务 的 add/change/delete/view | 无用（只是模型 CRUD 权限） |

⇒ 手工授权时找的是 **`sql | permission`** 这一栏，不是新 app 那一栏。
另一类原因是 admin 组权限页分两步，**勾完必须点第二步的「保存」**。

排查这类问题的正确顺序：**先查 `auth_permission` 有没有这一行 → 再查组绑定有没有 → 再查
`user.has_perm()` → 最后才怀疑代码**。本轮四层证据逐层排到了组绑定那一层。

另一条结论：**改权限不需要重启** —— Django 每请求重新加载 User 对象并查权限，
刷新页面即可生效（不必重新登录）。

### 10.7 采集任务会永远停在 running —— 补「僵尸回收」（2026-12-31）

**现象**：110 prod 上 2026-12-31 11:14:32 的采集任务，前台一直显示 **running**，
但远端（205）与 prod 侧**都没有任何进程在跑**。

**根因**：**不是后台进程自己停了，是被发布重启杀掉的** ——

```
11:14:32  mkq 点「确认执行」→ 建行 + 异步入队
11:14:33  封口成功（205 上生成 3.97GB 归档 slow-2026-12-31_111432.log）
11:25:09  qcluster 重启（发布）⇒ worker 被杀 ⇒ SSH 断 ⇒ 远端 pt-query-digest 也被杀
```

⇒ **worker 中途被杀 ⇒ 结果永远没进 django-q 的 result_queue ⇒ 连 `django_q_task` 行都没有**
（正常失败也会有行、带异常文本；本轮查 `slowquery-collect-2` **一行都没有**），
而 `SlowQueryCollectTask.status` 就永远停在 `running`。

**三重缺口**：① django-q 侧未配 `guard`、该版本无 `guards.py` ⇒ **没有孤儿任务回收**；
② 采集任务模型**没有心跳字段**（分析条目 `SlowQueryAnalysisItem` 有 `heartbeat_at`，采集任务没有）；
③ 采集侧没有分析批次那样的 `mark_stale_items` 读时修兜底。

**修法**（`services/collect.py` 新增 `stale_after` / `mark_stale_tasks`）：

| 项 | 口径 |
|---|---|
| 判定基准 | `create_time`（本模型没有心跳字段；正常存活时间被远端超时硬性兜住） |
| 阈值 | `timeout + 600`（默认 1800 + 600 = **40 分钟**）⇒ 正常任务（最长 ~32 分钟）不误判 |
| 接线 | `collect_status`（轮询）与 `collect_tasks`（列表）两个**读取入口**都读时修一次 |
| 迁移 | **不需要**（没加字段） |

**发布纪律（写进发布清单）**：

> **重启 qcluster 前，先看一眼有没有在跑的慢查采集任务**
> （`SELECT * FROM slowquery_collect_task WHERE status='running'`）；
> 有的话要么等它跑完，要么先标成 failed —— 否则 worker 一死，行就永远 running。

**数据缺口**：被中断的那个 3.97GB 归档**没入库**，但 205 的 cron 完好（`01:00 cut` / `01:10 analyze`，
脚本幂等）⇒ **次日凌晨 01:10 会自动补上**，不必手工重跑。

详见 `docs/changelogs/2026-12-31_slowquery-collect-stale-reaper.md`。
