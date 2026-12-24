# 慢查日志分析与导出 —— 上线 110 prod

> 上线日期：2026-12-24
> 关联设计：`docs/designs/2026-12-22_slowquery-analysis-export-design.md`
> 上游基线：Archery v1.14.0 + 6 个 MR patch（110 prod 运行态）
> 开发验证环境：134 dev（`/opt/archery/prod`）

## 1. 背景与目标

慢查日志「分析与导出」这条线（Phase 0 / 0.5 / 1 / 2 / 3 / 4）已在 134 dev 全量交付并端到端验证
（单测 181 项全过、dev 真跑 58/58、浏览器 E2E PASS 19 / FAIL 0）。

本记录登记 **上线 110 prod** 的适配点核对结论、部署清单、执行步骤与验证证据。

110 prod 的红线口径保持不变：**真实业务库不碰、不删任何库表**；本次验证为**零写入**
（不创建分析批次、不改业务数据），只读取既有慢日志表做只读分析。

## 2. 110 prod 现状（只读勘察，2026-12-24）

| 项 | 事实 |
|---|---|
| 运行目录 | `/dbdata/archery_v114_c9236a0`（**非 git 仓库**，scp/rsync 部署），属主 `archery:archery` |
| Python | **3.9.10**（134 dev 是 3.11） |
| 框架 | Django **4.2.30**、django-q2 1.9.0、openpyxl 3.1.5、sqlparse 0.5.5、mysqlclient 2.2.7 |
| 数据库 | MySQL **5.7.44-log**，库名 `archery`（134 dev 是 `archery_prod` ⇒ **同实例不同库**，migrate 不影响 dev） |
| 服务单元 | `archery-v114-gunicorn.service`（9123）/ `archery-v114-qcluster.service`，**两者读同一份 `.env`** |
| 队列 | `Q_CLUSTER_NAME=110prod`（134 dev 是 `134dev` ⇒ 两套环境互不抢任务） |
| 慢日志数据 | `mysql_slow_query_review` **8578 行**；`mysql_slow_query_review_history` **22941 行**；`ts_min` 2026-09-24 ~ `ts_max` 2026-12-24；3 个 hostname、25 个库、4052 个指纹 |
| 实例 | 19 个，其中 **3 个有慢日志数据**：`prod core for etc慢日志`(172.20.2.205:3306, 16792 行)、`prod core for replica慢日志`(172.20.2.158:6446, 3784 行)、`物流-好慧运-慢日志`(172.20.2.21:3306, 2365 行) |
| 引擎 | `sql_config.soar=/opt/archery/bin/soar`、`sql_config.sqladvisor=/opt/archery/bin/sqladvisor`（二进制存在，0755） |
| 权限 | `auth_permission` 里 `sql.*` 共 185 个；`menu_slowquery` 有，`slowquery_analyze` / `slowquery_export` **缺** |
| 迁移 | `sql` app 已应用到 `0007_v0_sql_export_view_all_perm`；`sql/extensions/` 无 `slowquery_analyzer` |

## 3. 四个预判适配点的核对结果

上线前对四个「可能有坑」的点逐个核实，**其中两个是前一轮勘察的误判**：

| # | 预判 | 核对结论 | 依据 |
|---|---|---|---|
| 1 | `SysConfig` 在 110 上不存在，soar / sqladvisor 取不到路径 | **误判。** `SysConfig` 定义在 `common/config.py`（prod 第 15 行），**本来就不在 `sql/models.py`**；prod 的 `common/config.py` 与 dev **逐字节相同**。引擎路径取自 `sql_config` 表，prod 已配好并指向存在的二进制 | prod `common/config.py` 与 dev diff 无输出；`sql_config` 实查 |
| 2 | prod 是 Python 3.9.10，全部代码在 3.11 上开发 | **真实适配点，已消除。** app 内 **23 个 py 文件全部通过 `ast.parse(feature_version=(3,9))`**；未扫到任何 3.10/3.11 专有 API（唯一命中是 `services/online.py` 里的一条正则字符串，非类型注解） | `scripts/_check_py39_compat.py` |
| 3 | prod 的 `mysql_slow_query_review` 没有 `ts_cnt`，collector 会 1054 | **误判。** `ts_cnt` **只在 history 表**（collector 的聚合口径本来就是 history 表，原始 SQL `SUM(ts_cnt)`）；review 表本来就没有该列，dev 的 `SlowQuery` 模型**也没有**这个字段 ⇒ ORM 不可能 select 到它。更关键的是 history 表 **102 列**，dev 的 `SlowQueryHistory` 模型 97 字段，**「模型有、表里没有」= 0**（多出来的 6 列是 `Bytes_*`，正是 collector 走原始 SQL 取的那 6 列） | prod `SHOW COLUMNS` + Django 模型字段比对 |
| 4 | prod 缺权限码、迁移链只到 0007 | **真实适配点（且原迁移在 prod 跑不通，已改写）。** prod 的权限元组 == dev 的元组**去掉最后 2 个慢查权限码** ⇒ 权限码必须补；但**原 `0008` 用 `AlterModelOptions(name="permission")`，在 prod 直接 KeyError** —— 详见 §3.1 | 权限元组逐行比对 + 迁移文件归一化比对 + 迁移 state 实查 |

补充核对（安全红线）：

* prod 的 `sql_config` 里存在一条 `soar_test_dsn`，但本功能的 soar 调用由
  `soar_parser.build_cmd()` 构造，**只传 `-report-type=json` 与 `-query=…`**，
  并有断言拦截 `online-dsn` / `test-dsn` / `allow-online-as-test` ⇒ **本功能永不连库**。

### 3.1 上线当场踩到并修掉的坑：`0008` 迁移在 prod 报 `KeyError: ('sql', 'permission')`

**症状**：`manage.py migrate sql` 报

```
File ".../django/db/migrations/state.py", line 182, in alter_model_options
    model_state = self.models[app_label, model_name]
KeyError: ('sql', 'permission')
```

`slowquery_analyzer` 的 3 个迁移正常应用（两张新表已建出），
只有 `sql.0008`（权限码）挂在 `AlterModelOptions` 上。

**根因**：`sql/migrations/0001_initial.py` 在**二次开发仓库里不是上游原版**，而是一份
2026-09-17 为修 lazy reference 写的 **stub**（`SeparateDatabaseAndState`，
只建 `ResourceGroup` / `Users` / `Instance` / `SqlWorkflow` / `WorkflowAudit` 5 个 state）。

实测三份文件的差异：

| 位置 | `0001_initial.py` | state 里的 sql 模型数 |
|---|---|---|
| 134 dev 运行目录 `/opt/archery/prod` | **62931 字节 / 32 个 CreateModel（上游完整版）** | 33（含 `permission`） |
| 110 prod `/dbdata/archery_v114_c9236a0` | **3879 字节（仓库里的 stub）** | 5（**无 `permission`**） |
| 仓库 `sql/migrations/0001_initial.py` | 3879 字节（与 prod 同） | 5（**无 `permission`**） |

`0001` 在两台机器的库里都已记录为"已应用"，**不会重跑**；
但它决定了**后续迁移算出来的 state** ⇒ prod 的 state 里根本没有 `permission` 这个模型，
`AlterModelOptions(name="permission")` 必然找不到、必炸。

> 这个坑 dev 上踩不到：dev 运行目录里放的是**上游完整版** `0001_initial.py`，
> state 完整 ⇒ `0008` 在 dev 上跑得通（dev 的 `0008` 已应用、权限码已在）。
> **同一份迁移文件，两个环境的 state 基础不一样** —— 这才是它没在 dev 暴露的原因。

**修法**：把 `0008` 改成本仓库 `0003~0007` 一贯的写法 —— **只 `RunPython`，不动 state**：

* 删掉 `AlterModelOptions`（它在 prod 必炸，且它想做的事
  "让 `post_migrate` 建权限码"其实由 `RunPython` 显式幂等创建即可，
  `post_migrate` 本身也会用**真实模型**的 `_meta.permissions` 再建一遍，双保险）；
* 保留 `RunPython(create_slowquery_perms, reverse_drop_slowquery_perms)`：
  按 `ContentType(sql|permission)` 幂等 `get_or_create` 这 2 个权限码，可回滚。

**为什么不改成"补齐 stub 的 state"**：把 `0001_initial.py` 换成上游完整版会让
**已应用**的 `0002~0007` 在新 state 上重算，触发
`FieldDoesNotExist` / `ValueError: Model 'sql.permission' already exists` 等一串状态不一致；
而且同一份文件还要在 dev（state 完整）与 prod（state 残缺）**两边都跑得通** ⇒ 走最小改动。

**改写后的落地校验**：dev 的 `0008` 已应用 ⇒ 改文件不会让 dev 重跑；
prod 的 `0008` 未应用 ⇒ 用改写后的版本一次应用成功，权限码建出，`migrate --plan` 清空。


## 4. 部署文件清单（逐文件差异依据）

110 的代码与 dev 的差异**只有慢查这一项**，因此部署是外科式的，不需要整体覆盖 `sql/`：

| 文件 | 动作 | 差异依据（dev → prod 的 diff） |
|---|---|---|
| `sql/extensions/slowquery_analyzer/`（24 个文件） | **新增** | 整个 app（models / views / urls / apps / 3 个迁移 / 13 个 service / 1 个模板） |
| `sql/migrations/0008_v0_slowquery_analyzer_perm.py` | **新增** | 依赖 `sql/0007`，只写 `auth_permission` 两行 |
| `sql/models.py` | 覆盖 | diff 仅 2 个权限码 + 5 行注释 |
| `sql/slowlog.py` | 覆盖 | diff = 明细行补 `SQLId(checksum)` + 上游 `int(None)` / `round(None)` 崩溃修复 |
| `archery/settings.py` | 覆盖 | diff 仅慢查开关与参数块（65 行） |
| `archery/urls.py` | 覆盖 | diff 仅慢查路由 include（15 行） |
| `sql/templates/slowquery.html` | 覆盖 | diff = 第 3 个 tab（分析与导出）+ 批量工具条 + 4 个导出按钮 + 导出留痕表 + `SQLTextFull` 隐藏列修复 |
| `.env` | **追加** | `CUSTOM_SLOWQUERY_ANALYZER_ENABLED=True`（只追加，不改既有行） |
| `sql/urls.py` / `sql/views.py` / `common/config.py` | **不动** | 与 dev 逐字节相同 |

> `sql/slowlog.py` 一并覆盖的两个上游缺陷修复，本身也是 prod 侧的**潜伏故障**：
> `round(SlowLog["ParseRowAvg"], 6)` / `int(SlowLog["ReturnRowAvg"])` 对可空聚合列直接取值，
> 任一 SUM 为 NULL 即 500。prod 当前慢日志数据这些列无 NULL，**尚未触发**；
> 新接入实例或换采集脚本后都可能踩到。

## 5. 部署步骤

沿用 110 历史惯例（先备份 → 覆盖 → 迁移 → 重启 → 验证），**分步执行，每步单独验证**：

1. **备份**（已完成）：把待覆盖的 5 个文件 + `.env` 复制到 `_bak_slowquery_20261224/`，
   并留存迁移状态快照（`showmigrations`）与权限码快照。
   **备份校验：7 个文件 md5 逐个比对，全部一致。**
2. **上传**（已完成）：scp 到 `/tmp/_deploy110`，再由暂存目录落到目标路径；
   新增文件 `chown archery:archery`；覆盖文件用 `cp` 保留目标端属主与权限
   （实测覆盖前后属主/权限完全一致：`sql/models.py` 644、`sql/slowlog.py` 666、
   `sql/templates/slowquery.html` 666、`archery/settings.py` 644、`archery/urls.py` 666）。
   **落位校验：6 个文件 md5 与暂存包一致 + app 目录 `diff -r` 逐文件一致（FAIL=0）。**
3. **开关**（已完成）：`.env` 末尾追加 `CUSTOM_SLOWQUERY_ANALYZER_ENABLED=True`
   （只用 `>>`，追加前 `cp -a` 留原件）。
   **既有行未变证明：追加后前 76 行与原件逐字节相同（`cmp` 通过）。**
4. **迁移**（已完成）：
   * `manage.py migrate slowquery_analyzer` → `0001/0002/0003` 全部 OK，
     两张新表建出（`slowquery_analysis_batch` 13 列含 `export_log`、
     `slowquery_analysis_item` 20 列含 `explain_plan`）；
   * `manage.py migrate sql` → **`0008` 首次执行失败**（§3.1），改写迁移后重跑一次成功，
     `sql.slowquery_analyze`(id=284) / `sql.slowquery_export`(id=285) 建出；
   * **收尾核对：`migrate --plan` = `No planned migration operations.`**
     （prod 全库无任何待应用迁移，不会误伤其它 app）。
5. **重启**（已完成）：`systemctl restart archery-v114-gunicorn archery-v114-qcluster`
   → 两个单元均 `active`，9123 端口 4 个 gunicorn worker 正常监听。
6. **验证**（已完成）：见 §6。

> 迁移顺序上有一处**必须注意**：`.env` 的开关必须**先于** `migrate` 生效 ——
> app 不在 `INSTALLED_APPS` 里时，`manage.py migrate slowquery_analyzer` 会报
> "Unknown app"。本次是"先追加 .env → 再 migrate"，一次跑通。

## 6. 验证证据

### 6.1 服务与 HTTP 冒烟（真实 HTTP，非模拟）

| 检查 | 结果 |
|---|---|
| `archery-v114-gunicorn` / `archery-v114-qcluster` | 均 `active` |
| 9123 端口 | LISTEN，4 个 gunicorn worker |
| `GET /slowquery/`（匿名） | **302**（`CheckLoginMiddleware` 拦到登录页） |
| `GET /slowquery/analysis/batches/`（匿名） | **302** |
| `GET /login/` | 200 |
| `GET /static/bootstrap-table/css/bootstrap-table.min.css` | 200 |
| 重启后 3 分钟内 gunicorn / qcluster 日志 | 无 error / traceback / ImportError |

### 6.2 零写入功能验证（**PASS 32 / FAIL 0**）

服务端 `manage.py shell` 跑，**不建批次、不写业务数据、不建会话**（RequestFactory 直接调视图，
`PermissionDenied` 按中间件口径折算成 403）：

* **环境**：开关 True、app 在 `INSTALLED_APPS`、Python 3.9.10；
* **权限矩阵**：匿名 → 进不来（403）；无权限用户 → `export` / `start` 均 403；
  超管 → `/slowquery/` 200（**107212 字符**，含第三个 tab「分析报告」、
  `slowquery-batch-list` 批次表、`slowquery_export_log_wrap` 留痕容器、
  `slowquery_can_analyze=true` / `slowquery_can_export=true`）、
  `/slowquery/analysis/batches/` 200、导出端点对不存在批次与非法格式都正确返回业务报错；
* **功能 dry-run（真实 prod 慢日志，只读）**：实例 `prod core for etc慢日志`(172.20.2.205:3306)、
  时间窗 2026-12-22 01:00:01 ~ 2026-12-24 01:00:01 ⇒
  `list_checksums` 取到 5 条指纹 → `collect_single` 拿到样本与指标
  （history 2 行、`ts_cnt=3530340`）→ `engine(static)` 出报告
  **4469 字符 / 3 条建议 / 等级 P1**，**prod 的 soar 二进制真跑起来了**，`engine_used=static`（未连库）；
* **导出渲染（内存）**：xlsx（`openpyxl` 读回确认 3 个 sheet `整改清单/建议明细/说明`、
  整改清单 1 行）、csv（带 BOM、首行表头正确）、markdown（含「# 慢 SQL 整改单」）、
  html（含 `<html>` + 标题 + 汇总表）四种全过；文件名带 `_unmasked` 后缀；
* **零写入核对**：分析批次表 **0 行**、条目表 **0 行**；
  `mysql_slow_query_review` **8578 行**（未变）、`mysql_slow_query_review_history` **22941 行**（未变）。

### 6.3 上游慢查列表页两个端点（本次覆盖过 `sql/slowlog.py`，**PASS 9 / FAIL 0**）

用 prod 真实数据（16792 行 history）跑：

| 端点 | 结果 |
|---|---|
| `/slowquery/review/`（统计 tab） | 200，total=**2336** 条指纹，本页 20 行；`MySQLTotalExecutionCounts=3530340.0`；`ParseRowAvg=7`（`int(None)` 修复生效，非 None） |
| `/slowquery/review_history/`（明细 tab） | 200，total=**3719**，本页 20 行；**`SQLId=5973068813010420643`（本次新增的 checksum 字段生效）**；`QueryTimePct95=0.0008`（`round(None)` 修复生效） |

> 这两条同时证明：**prod 的 history 表（102 列）在 ORM 聚合下完全够用** ——
> 此前担心的 1054 不成立（"模型有、表里没有"的列为 0）。

### 6.4 Python 3.9 兼容性

* 本地：app 内 23 个 py 文件全部通过 `ast.parse(feature_version=(3, 9))`，
  未扫到 3.10/3.11 专有 API；
* **prod 实机**：用 prod 自己的 Python 3.9.10 跑 `compileall` ⇒ **OK**；
  且整条链路（collector → classifier → metrics_rules → soar → reporter → exporter）
  在 3.9.10 上真跑出了报告与 4 种导出文件。

## 7. 回滚方式

全部备份在 `/dbdata/archery_v114_c9236a0/_bak_slowquery_20261224/`：

| 要回滚什么 | 怎么做 |
|---|---|
| 代码（5 个被覆盖的文件 + app 目录） | `cp -a _bak_slowquery_20261224/sql/models.py sql/models.py` 等逐个覆盖；app 目录 `rm -rf sql/extensions/slowquery_analyzer`（该目录本次为新建，回滚即删除） |
| `.env` 开关 | `cp -a _bak_slowquery_20261224/.env.orig .env`（原件 76 行已留） |
| 权限码 | `manage.py migrate sql 0007`（`0008` 的 reverse 会删掉这 2 行） |
| 两张新表 | `manage.py migrate slowquery_analyzer zero`（会 DROP 这 2 张表）；<br>⚠️ 若已产生真实批次，**先导出台账**再回滚 —— 本次上线后两张表恒为 0 行，暂无数据可丢 |
| 服务 | 回滚后 `systemctl restart archery-v114-gunicorn archery-v114-qcluster` |

## 8. 本次未做 / 遗留

* **未给真实用户授予 `sql.slowquery_export`** —— 属 admin 后台人工一步（管理页 → 用户/用户组 → 权限分配）。
  未授权时点「导出」按设计恒 403。
  ★ 补充（2026-12-24 真跑后复查）：**`sql.slowquery_analyze` 与 `sql.slowquery_export` 两个权限码
  目前都未授予任何用户或组**（`auth_permission` 里 id=284 / id=285 已在，
  但 `user_set` / `group_set` 都为空）⇒ **除超管外，prod 上目前没人能触发分析、也没人能导出**。
  可授的候选组：`DBA`（2 人）、`DBA组长`（1 人）、`全量工单查看组`（5 人）、`Default`（1 人）。
  ⇒ 这不是缺陷（权限码已建好、待分配），但**上线后必须做这一步**，否则功能对普通用户等于没上线。
* **未在 prod 创建真实分析批次** —— 按红线，prod 只做零写入 dry-run 留证；
  批次落库与 django-q 分片链路（写 2 行到本功能自己的表）留待单独授权。
* **未在 prod 跑浏览器 E2E** —— 需要真实登录账号与可写会话；
  prod 侧验证改用服务端零写入方式（见 §6）。
* **L3 在线 EXPLAIN 在 prod 未验证** —— L3 会连目标实例取执行计划，
  属"连生产实例"，不在本次零写入验证范围内。
* **Phase 3 索引顾问在 prod 未验证** —— 索引 DDL 需要 L3 的 EXPLAIN 输出才能产出，
  与上一条同因。
* **prod 的 `sql/migrations/0001_initial.py` 仍是 stub** —— 与 134 dev 运行目录的上游完整版
  不一致（见 §3.1）。本次用最小改动绕开，**未动 prod 的 0001** ——
  换成完整版会让已应用的 `0002~0007` 在新 state 上重算，风险大于收益。
  ⇒ **今后给 sql app 加任何涉及"state 里没有的模型"的迁移，都必须先在 prod 上验证。**
