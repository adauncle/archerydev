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
