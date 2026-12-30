# 慢查日志「立即采集慢日志」—— 110 prod 上线记录

> **日期**：2026-12-30
> **对象**：110 prod（`172.20.2.110`，部署目录 `/dbdata/archery_v114_c9236a0`）
> **部署内容**：`docs/changelogs/2026-12-30_slowquery-collect-now.md` 描述的功能，代码见 `9c212b2`
> **关联设计**：`docs/designs/2026-12-30_slowquery-collect-now-design.md`
> **本次授权范围**：部署 + 只读验证。**未授权真跑真实采集**（不封口 205、不写 110 的业务库）

---

## 1. 摘要

功能代码已上线 110 prod，权限码、采集任务表、配置、私钥全部就位；
只读 preview（`--dry-run`）走通真实链路（paramiko 公钥认证 → 205 → 封口脚本与分析脚本 → 解析计数），
两个脚本 rc 均为 0，**采集任务表仍为 0 行（没有真跑）**。

按钮的显隐逻辑已在 prod 上用非超管用户对照验证通过。
**尚需人工操作**：在 admin 给 DBA 用户组勾上 `sql.slowquery_collect`，否则非超管看不到按钮。

---

## 2. 上线前发现的决定性事实

### 2.1 prod 的代码比本地**旧**，且本地多出的部分**不能整体覆盖**

本地 `archery/settings.py` 比 prod 多 55 行，其中 24 行是 `release_batch` 的 `INSTALLED_APPS` 注册；
本地 `sql/models.py` 多 22 行，其中 16 行是 `release_batch` 的 5 个权限码。

而 **prod 上没有 `sql/extensions/release_batch` 目录**。

⇒ 整体覆盖 `settings.py` 会让 `INSTALLED_APPS` 指向不存在的模块，**Django 启动即崩、站点挂掉**。

逐行核对确认差异**全为纯新增（-0 行）**，处置方式：

| 文件 | 差异 | 处置 |
|---|---|---|
| `archery/settings.py` | +55 / -0 | **只插入 31 行** collect 配置块 |
| `sql/models.py` | +22 / -0 | **只插入 6 行**（注释 + 1 条权限码） |
| `sql/templates/slowquery.html` | +341 / -0 | 整体覆盖 |
| `slowquery_analyzer/models.py` | +51 / -0 | 整体覆盖 |
| `slowquery_analyzer/views.py` | +89 / -1（1 行是改的 import） | 整体覆盖 |
| `slowquery_analyzer/urls.py` | +7 / -0 | 整体覆盖 |

### 2.2 插入锚点

| 文件 | 锚点 | 插入位置 |
|---|---|---|
| `archery/settings.py` | `CUSTOM_SLOWQUERY_EXPORT_MASK_LITERAL = env(` 所在多行调用的闭合 `)` 行（prod 第 537 行） | 之后插入 31 行 |
| `sql/models.py` | `("slowquery_export", "导出慢查分析结果"),`（prod 第 1229 行） | 之后插入 6 行 |

插入内容**不是手抄**：从本地仓库按标记行原样抽取，base64 传输，逐字节一致。

### 2.3 改写方式（保住属主 / 权限 / SELinux label）

先写 `xxx.new` → `py_compile` 通过 → `cat xxx.new > xxx`（truncate 写，保留 inode、属主、权限、SELinux label）→ 删临时文件。

**语法校验失败则不碰原文件。**

---

## 3. 上线清单

### 3.1 备份（部署前）

| 项 | 位置 |
|---|---|
| 备份目录 | `/dbdata/_bak_collect_20261230_115846` |
| 6 个待改文件 | `archery/settings.py`、`sql/models.py`、`sql/templates/slowquery.html`、`slowquery_analyzer/{models,views,urls}.py` |
| `.env` | `env.backup` |
| 数据库 | `archery_db.sql.gz`（651 MB，`mysqldump --single-transaction --routines --triggers`，压缩包完整性校验通过） |

### 3.2 整体覆盖（4 个）

```
sql/templates/slowquery.html                                  102767 B
sql/extensions/slowquery_analyzer/models.py                     9628 B
sql/extensions/slowquery_analyzer/views.py                     29845 B
sql/extensions/slowquery_analyzer/urls.py                       3006 B
```

### 3.3 新增（6 个）

```
sql/extensions/slowquery_analyzer/services/remote.py           6278 B
sql/extensions/slowquery_analyzer/services/collect.py          9381 B
sql/extensions/slowquery_analyzer/templatetags/__init__.py        24 B
sql/extensions/slowquery_analyzer/templatetags/slowquery_collect.py 1438 B
sql/extensions/slowquery_analyzer/migrations/0004_slowquery_collect_task.py  4464 B
sql/migrations/0009_v0_slowquery_collect_perm.py                2753 B
```

全部 `archery:archery`、`.py` 为 664、新建目录 `templatetags/` 为 775（照 prod 既有约定）。

### 3.4 定点插入（2 个）

- `archery/settings.py`：+31 行（`CUSTOM_SLOWQUERY_COLLECT_*` 共 10 个配置项）
- `sql/models.py`：+6 行（注释 5 行 + `("slowquery_collect", "手动触发慢查日志采集")`）

---

## 4. 配置与凭据

### 4.1 `.env` 追加（8 行，幂等：先删同名旧行再追加）

```
CUSTOM_SLOWQUERY_COLLECT_ENABLED=True
CUSTOM_SLOWQUERY_COLLECT_HOST=172.20.2.205
CUSTOM_SLOWQUERY_COLLECT_PORT=22
CUSTOM_SLOWQUERY_COLLECT_USER=root
CUSTOM_SLOWQUERY_COLLECT_KEY_PATH=/home/archery/.ssh/id_rsa
CUSTOM_SLOWQUERY_COLLECT_SCRIPT_DIR=/dbdata/scripts
CUSTOM_SLOWQUERY_COLLECT_TIMEOUT=1800
CUSTOM_SLOWQUERY_COLLECT_CUT_TIMEOUT=120
```

`CUSTOM_SLOWQUERY_COLLECT_PASSWORD` **不写入**（留空走默认值，避免空值环境变量在
django-environ 里的取值歧义；实际用私钥认证）。

`.env` 属主与权限未变（`archery:archery` 600）。

### 4.2 私钥

`/root/.ssh/id_rsa`（PEM RSA 2048，即已对 205 免密的那把）对 `archery` 用户不可读（600 root），
故复制一份到 `/home/archery/.ssh/id_rsa`：

```
-rw-------. 1 archery archery 1675 /home/archery/.ssh/id_rsa
```

`/home/archery/.ssh` 为 700，`archery` 用户可读已实测。

**私钥不入库**，仓库里只有路径。

---

## 5. 迁移

| 迁移 | 结果 |
|---|---|
| `slowquery_analyzer.0004_slowquery_collect_task` | OK（新建 `slowquery_collect_task` 表） |
| `sql.0009_v0_slowquery_collect_perm` | OK（`sql.slowquery_collect` 权限码，id=290） |

`0009` 沿用 `0008` 的写法：只用 `RunPython` 幂等建权限行，**不用** `AlterModelOptions`
（prod 的 `sql` app 迁移 state 里没有 `permission` 模型，`AlterModelOptions` 在 prod 会
`KeyError: ('sql', 'permission')`）。

**顺带发现**：prod 磁盘上没有 `0001_dingtalk_oa_audit_driver.py`，但数据库里记着它已应用。
Django 4.2 正常处理（`showmigrations` 正常输出），不影响本次迁移。

---

## 6. 验证结果

### 6.1 Django 自检与模板

| 项 | 结果 |
|---|---|
| `manage.py check` | `System check identified no issues` |
| `slowquery.html` 模板编译 | OK |
| `slowquery_collect_enabled` 模板标签 | `True` |
| 4 条路由 reverse | OK（namespace `slowquery_analyzer`） |

路由实际路径：

```
POST /slowquery/analysis/collect/preview/
POST /slowquery/analysis/collect/start/
GET  /slowquery/analysis/collect/status/<id>/
GET  /slowquery/analysis/collect/tasks/
```

### 6.2 只读 preview（`--dry-run`）

通过真实 view 函数调用（超管用户），走完整链路：view → 权限守卫 → `collect.preview()` →
paramiko → 205 → 两个脚本 `--dry-run` → 解析 → JSON。

```
HTTP 状态: 200
host       = 172.20.2.205
cut_rc     = 0
analyze_rc = 0
parsed     = {'files_analyzed': 0, 'degraded': 0, 'skipped': 8,
              'failed_files': 0, 'events': 0, 'fingerprints': 0}
```

`skipped=8` 说明「没有待分析文件」那支的解析生效（脚本此时只打
`INFO: 没有待分析的归档文件（已处理跳过 8 个）`，不打收尾汇总行）。

205 上的实际输出（截取）：

```
[INFO] slow_query_log=1  当前文件=/dbdata/mysql/log/slow.log  保留=7天
[DRY] 1) 关闭慢日志: SET GLOBAL slow_query_log = 0
[DRY] 2) 归档: /dbdata/mysql/log/slow.log  ->  /dbdata/mysql/log/slow-2026-12-30_121338.log
...
INFO: 实例=172.20.2.205:3306  Archery=172.20.2.110:3306/archery
INFO: 没有待分析的归档文件（已处理跳过 8 个）
```

### 6.3 权限守卫与按钮显隐

| 场景 | 结果 |
|---|---|
| 无权限用户调 `collect_preview` | `PermissionDenied`（被拒） |
| 非超管真实用户（`hc` / `dhy`，有 `menu_slowquery`，无 `collect`） | 采集工具条不出现 |
| 同一用户权限集在内存里补上 `sql.slowquery_collect` | 采集工具条与按钮**出现** |
| 超管用户 | 恒出现（超管对所有权限短路） |

### 6.4 重启与健康

改动 app 内代码 + 模板 ⇒ **gunicorn 与 qcluster 两个 unit 都重启**（worker 不热加载；模板走 cached loader）。

| 项 | 结果 |
|---|---|
| `archery-v114-gunicorn` / `archery-v114-qcluster` | active |
| worker 主线程 wchan | `ep_poll`（gthread 未被改回） |
| `/login/` 连续 10 次探活 | 10/10 = 200 |
| WORKER TIMEOUT / no URI read / SIGKILL / Traceback（部署后 10 分钟） | 0 / 0 / 0 / 0 |
| `slowquery_collect_task` 行数 | **0**（没有真跑） |

---

## 7. `--dry-run` 的副作用边界（已逐行核实 205 上两个脚本）

上线前只读 grep 了 205 上脚本源码，确认 `--dry-run` **不动生产慢日志、不写业务库**：

| 脚本 | 写操作位置 | 相对 dry-run 出口 |
|---|---|---|
| `cut_slow_log.sh` | `SET GLOBAL slow_query_log = 0` 在第 106 行、`= 1` 在第 125 行 | dry-run 出口在第 95~101 行（`exit 0`）⇒ **不执行** |
| `analyze_slowlog.sh` | pt-query-digest 与写 `mysql_slow_query_review_history` 在 `analyze_one()` 内 | dry-run 出口在第 380~383 行（`exit 0`）⇒ **不执行** |

**仍有的三个无害副作用**（如实记录）：

1. `cut_slow_log.sh` 第 38 行 `mkdir -p "$LOG_DIR"` —— 幂等，目录本已存在；
2. `analyze_slowlog.sh` 第 165 行 `touch "$STATE_FILE"` —— 只改「已处理文件清单」的 mtime，**内容不变**，不影响判定；
3. `analyze_slowlog.sh` 运行时会临时生成一个 600 权限的 option file（含库口令），退出时由 trap 删除。

另外，`analyze_slowlog.sh` 在发现「有归档超过 3 天未分析」时会**发一条钉钉告警**
（`ding "慢日志采集积压"`）。当前 prod 上积压为 0，未触发；后续若积压，preview 会产生一条告警消息。

---

## 8. 尚未完成 / 需人工操作

| 事项 | 说明 |
|---|---|
| **admin 勾权限** | 需在 admin 给 DBA 用户组勾上 `sql.slowquery_collect`。**不勾则按钮不显示**（不是 403）。超管不受影响 |
| **真跑一次真实采集** | 本次授权明确不含。封口 205 的慢日志 + 写 110 的 archery 库，需单独授权 |
| 采集完的报告 | 本期不自动接分析报告；采集成功后由人点「一键分析」出报告 |

---

## 9. 回滚方式

```bash
# 1. 还原文件（备份目录）
cp -p /dbdata/_bak_collect_20261230_115846/archery/settings.py  /dbdata/archery_v114_c9236a0/archery/settings.py
cp -p /dbdata/_bak_collect_20261230_115846/sql/models.py         /dbdata/archery_v114_c9236a0/sql/models.py
cp -p /dbdata/_bak_collect_20261230_115846/sql/templates/slowquery.html /dbdata/archery_v114_c9236a0/sql/templates/slowquery.html
cp -p /dbdata/_bak_collect_20261230_115846/env.backup           /dbdata/archery_v114_c9236a0/.env
# 2. 删掉新增文件与新增的 collect 配置行
# 3. 回滚迁移
cd /dbdata/archery_v114_c9236a0
venv/bin/python manage.py migrate slowquery_analyzer 0003 --noinput
venv/bin/python manage.py migrate sql 0008 --noinput
# 4. 重启两个 unit
systemctl restart archery-v114-gunicorn archery-v114-qcluster
```

新增的 6 个文件删除即可；`sql/migrations/0009` 的 `reverse` 会删掉权限行，
`slowquery_analyzer.0004` 的 `reverse` 会删掉 `slowquery_collect_task` 表。

---

## 10. 遗留观察项：prod 内存（与本次部署无关）

部署后健康复查时发现 prod 内存紧张，**已排除本次部署的成因**：

| 进程 | RSS |
|---|---|
| `mysqld` | 3.89 GB |
| `java`（Yearning） | 1.75 GB |
| gunicorn 4 个 worker 合计 | 766 MB |
| qcluster | 107 MB |

本次新增的代码只有 16 KB，且 gunicorn 的 766 MB 是 gthread 配置（`-w 4 --threads 8`）在 2026-12-29
上线时就已经存在的量级。

`available` 从 gthread 上线后记录的 1084 MB 降到 **412 MB**；`swap` 已用 6280 MB（较前次 6437 MB 略降）；
无 OOM 记录，`SwapFree` 仍有 10.3 GB。

慢查表体积（内存与磁盘增长的主要来源）：

| 表 | 体积 | 行数 |
|---|---|---|
| `mysql_slow_query_review_history` | 2183 MB | 35,597 |
| `mysql_slow_query_review` | 588 MB | 9,836 |

`/dbdata/mysql` 合计 25 GB（磁盘 27% 使用率，无空间压力）。

⇒ 该项仍按原计划单独排一次（调低 gunicorn 并发档位或调 MySQL 缓冲池），
**不要调小 `--timeout`**（会误杀慢 SQL 查询）。本轮不处理。

---

## 11. 追加：勾了权限但按钮仍不显示 —— 排查与修正（2026-12-30 13:47）

### 11.1 现象

上线后用户到 admin 给 DBA 组勾了 `sql.slowquery_collect`，重新登录慢查日志页，
**「立即采集慢日志」按钮没有出现**；而同一页的「一键分析 / 分析 TOP N」正常显示。

### 11.2 排查（全部只读，四层证据）

| 层 | 检查 | 结果 |
|---|---|---|
| 权限行 | `auth_permission` 里 `slowquery_collect` | **存在**（id=290，name=「手动触发慢查日志采集」，content_type=`sql \| permission`） |
| 组绑定 | 全库扫 `permissions__codename="slowquery_collect"` | **一个组都没有**。DBA(3) 与 DBA组长(14) 只有 `slowquery_analyze` / `slowquery_export` |
| 用户侧 | `mkq`（马克群，DBA 组）`has_perm` | `analyze`=True、`export`=True、**`collect`=False** |
| 渲染 | 用 `mkq` 真实渲染 `slowquery.html` | 采集工具条 **False**、一键分析工具条 **True**（与现场截图一致） |
| 反证 | 同一权限集在内存里补上 `sql.slowquery_collect` 后再渲染 | 采集工具条 **True** ⇒ 代码 / 配置 / 模板都没问题 |

⇒ 结论：**不是代码、不是配置、不是浏览器缓存** —— 是那条授权**根本没进组**。

### 11.3 为什么容易勾错地方

Django admin 的「组权限」页是**按 ContentType 分组**展示的，而这里有两个长得很像的东西：

| ContentType | 组内条目 | 勾了有没有用 |
|---|---|---|
| `sql \| permission` | **手动触发慢查日志采集**（`sql.slowquery_collect`） | **有用** —— 就是它 |
| `slowquery_analyzer \| slowquerycollecttask` | 慢查日志采集任务 的 add / change / delete / view | 无用 —— 只是模型增删改查权限，不是"触发采集" |

另一类常见原因是 admin 组权限页**分两步**：勾选后必须点进第二步的「保存」按钮，
只勾不保存不会落库。

### 11.4 修正（已授权执行）

用 ORM 幂等补授权（`get_or_create` 语义：已存在则跳过）：

| 组 | id | 修正前 | 修正后 |
|---|---|---|---|
| DBA | 3 | `analyze`, `export` | `analyze`, `collect`, `export` |
| DBA组长 | 14 | `analyze`, `export` | `analyze`, `collect`, `export` |

修正后核对：

```
mkq    has_perm('sql.slowquery_collect') = True
mkq 所在组: ['DBA']
用 mkq 真实渲染：采集工具条=True  采集按钮=True  （对照：一键分析工具条=True）
```

**不需要重启**：Django 的权限是**每请求**从库里查的（`AuthenticationMiddleware` 每请求重新加载
User 对象，`_perm_cache` 是实例级），⇒ **刷新页面即可看到按钮，不必重新登录**。

手工补的路径：admin → 用户组 → DBA → 权限 → 标题为 **`sql | permission`** 的那一栏 →
勾「手动触发慢查日志采集」→ 点第二步的「保存」。

### 11.5 仍未做

**真跑一次真实采集**（封口 205 的慢日志 + 写 110 的 archery 库）未授权，
`slowquery_collect_task` 表仍是 0 行。

---

## 12. 第一次真跑采集（2026-12-30 13:50，任务 #1）

### 12.1 执行过程

| 阶段 | 时间 | 结果 |
|---|---|---|
| 任务提交 | 13:50:22 | `created_by=mkq`（马克群），用户手动点「确认执行」 |
| ① 封口切割 | 13:50:26 ~ 13:50:28 | paramiko 公钥认证成功 → 归档 `slow-2026-12-30_135026.log`（**4,717,386,584 B**）→ 新的活动慢日志已生成 |
| ② 分析入库 | 13:50:29 ~ 14:10:57（**20.5 分钟**） | `pt-query-digest` 3.5.2 跑完 4.72 GB / **5,007,768 条事件** |
| 任务终态 | 14:10:57 | `status=success`，`files=1`、`skipped=8`、`failed=0` |

进度跟踪办法（可复用）：读 `/proc/<pt-query-digest 的 pid>/fdinfo/5` 的 `pos`，
与归档文件总大小相比即读取百分比；**这条信号比等任务表更新精确得多**。

### 12.2 数据核对（采集前 → 采集后）

| 项 | 前 | 后 | 差 |
|---|---|---|---|
| `mysql_slow_query_review_history` 行数 | 37,193 | **38,634** | +1,441 |
| `mysql_slow_query_review_history` distinct 指纹 | 5,362 | **5,420** | +58 |
| `mysql_slow_query_review` 行数 | 9,836 | **9,892** | +56 |
| 本次窗口落库指纹（`ts_min >= 今天 01:00`） | — | **1,446** | 与 pt 报的 `1.44k unique` **完全对上** |
| 已处理清单 `.analyzed_slowlogs.list` | 17 行 | **18 行** | 末尾新增本次归档 |

慢日志侧 `5,007,768` 条 ≈ pt 报的 `5.01M total` ⇒ **数据一致，采集成功**。

### 12.3 但暴露了两个 bug

| # | 现象 | 根因 |
|---|---|---|
| 1 | 页面「指纹」「事件」两列都是 **0** | 远端脚本把整行文本塞进「指纹=」后面 ⇒ 我们那条"同时匹配事件与指纹"的正则整条失配 |
| 2 | 运维群收到一条**误报**的「慢日志采集对账不平」钉钉告警；且脚本第 305 行 bash 语法错误 | 远端 `parse_total` 把 `5.01M` 解析成 5、`parse_unique` 对 `1.44k unique` 直接不匹配 |

远端脚本的修法与影响见
`docs/changelogs/2026-12-30_slowquery-collect-count-parse-fix.md`（§3、§6）。

### 12.4 采集后的现场

| 项 | 状态 |
|---|---|
| 慢日志开关 | **已恢复** —— 活动 `slow.log` 79 MB 且持续增长 |
| 残留进程 | 无 |
| `archery-v114-gunicorn` / `-qcluster` | active，异常计数 0 |
| 新归档文件 | 保留在 `/dbdata/mysql/log/`（保留期 7 天，过期自动清） |

