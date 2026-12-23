# 慢查分析 Phase 3 —— 批量分析 + 进度页 + TOP N

> 日期：2026-12-23
> 类型：功能开发（Phase 3，承接 `docs/changelogs/2026-12-22_slowquery-phase2-l3-online-explain.md`）
> 关联设计：`docs/designs/2026-12-22_slowquery-analysis-export-design.md` §5.1 / §5.2 / §5.3 / §5.4 / §5.5 / §5.6 / §6 / §10 Phase 3
> 验证环境：**134 dev**（唯一真跑场地）；**110 prod 零变更**

---

## 1. 本阶段交付什么

Phase 1/2 只能**单条**分析（同步执行，≤ 30s）。Phase 3 把它变成**能跑一批**：

| 项 | 内容 |
|---|---|
| 批量触发 | `POST /slowquery/analysis/start/`（勾选 SQLId 列表） |
| TOP N 触发 | `POST /slowquery/analysis/start_topn/`（N + 排序键） |
| 分片调度 | `services/shard.py` —— django-q2 `async_task`，SHARD_SIZE 条/片 |
| 批次编排 | `services/batch.py` —— 建批次 / 建条目 / 切片 / 入队 / 配额校验 |
| 批次取数 | `collector.collect_batch()` —— **一次**聚合一批指纹的指标（不是逐条查） |
| 进度轮询 | `GET /slowquery/analysis/batch_status/<id>/` —— 批次汇总 + 条目状态 + 卡死兜底 |
| 批次列表 / 详情 | `GET /slowquery/analysis/batches/`、`GET /slowquery/analysis/batch/<id>/` |
| 单条重试 | `POST /slowquery/analysis/retry/<item_id>/` |
| 进度页 | 新标签页 `slowquery/analysis/progress/<batch_id>/`（参照 gh-ost 的批次进度页） |
| 前端 | 统计 tab 加「已选 N 条 / 一键分析 / 分析 TOP N」；**第三个 tab「分析报告」** |

**本阶段不做**：导出（Phase 4）、LLM（永久不做）。

---

## 2. 分片调度（`services/shard.py`）

```
批次创建
  ├─ 建 N 条 item（status=pending，指标快照**此时冻结**）
  ├─ 切片：SHARD_SIZE 条/片（默认 10）
  └─ for each shard:
         async_task(
             "sql.extensions.slowquery_analyzer.services.shard.run_shard",
             batch_id, shard_index, item_ids,
             timeout=CUSTOM_SLOWQUERY_SHARD_TIMEOUT,   # 默认 900s
             ack_failure=True,                        # 失败不重投
             group=f"slowquery-analysis-{batch_id}",
             task_name=f"slowquery-analysis-{batch_id}-{shard_index}",
         )
```

### 2.1 worker 的三条纪律（全部有源码依据）

| # | 纪律 | 依据 |
|---|---|---|
| 1 | **不 raise**：worker 内部把每条 SQL 的异常吃住，写进 `item.status=failed` + `error_message` | django-q2 的 **redis broker 是 `rpush`/`blpop` 的 fire-and-forget**（`django_q/brokers/redis_broker.py`）—— 失败任务**不会自动重投**，raise 等于静默丢单 |
| 2 | **逐条落库**：每条分析完立即 `save()`，不攒到最后 | `Q_CLUSTER.timeout=60` ⇒ 超时由 guard 判定后**reincarnate 整个 worker 进程**，任务在队列里直接消失；逐条落库保证"进程被打死也只丢当前这一条" |
| 3 | **批次终态不依赖 django-q**：`batch.status` 由条目实时派生，worker 不负责写批次终态 | django-q2 的 `hook` / `post_execute` 在 worker 被 kill 时**不会触发**，靠它回写必然出现"状态永远停住" |

### 2.2 ★ 任务级 timeout 必须显式传（否则用集群默认 60s）

django-q2 的 worker 里：`timer_value = task.pop("timeout", timeout)` —— **任务没带 timeout 就用 `Conf.TIMEOUT`（= `Q_CLUSTER["timeout"]` = 60s）**。

而 `Q_CLUSTER["timeout"]=60` 是**集群默认值**，不是"分片超时"：
一条 10 条目的分片在 online 档最坏要几十秒，**超过 60s 就会被判超时 ⇒ worker 被强制销毁 ⇒ 整个分片丢失**。

⇒ 本实现 **必须**显式传 `timeout=CUSTOM_SLOWQUERY_SHARD_TIMEOUT`（默认 900s）。
900 > 单条 30s × 分片 10 条 = 300s ✔（设计稿 §5.6 的约束）。

### 2.3 任务参数必须可 JSON 序列化

django-q2 的 task package 走 redis ⇒ **只能传 JSON 可序列化的值**。
⇒ `run_shard(batch_id, shard_index, item_ids)` 只传 **int / int / list[int]**，
**Instance 对象由 worker 自己按 `instance_name` 取**（不传对象）。

---

## 3. 取数：两种入口，同一条路径（设计稿 §5.2）

### 3.1 勾选入口

前端传 SQLId（checksum）列表 ⇒ 按列表顺序建条目。

### 3.2 TOP N 入口

前端传 N + 排序键 ⇒ 后端用**列表页同一套查询**按该排序键取前 N 条 ⇒ 再走同一批次链路。
⇒ **两条入口产出的批次在数据结构和后续流程上完全一致**，只是条目的选取方式不同。

### 3.3 排序键白名单（防注入）

排序键是前端传的字符串 ⇒ **不能直接进 `order_by()`**。
只接受列表页真实存在的 annotation 名：

| 前端 sortName | 含义 | 快照键（原始列名） |
|---|---|---|
| `MySQLTotalExecutionCounts` | 执行总次数（默认） | `ts_cnt` |
| `MySQLTotalExecutionTimes` | 执行总时长 | `Query_time_sum` |
| `QueryTimeAvg` | 平均执行时长 | — |
| `ParseTotalRowCounts` | 扫描总行数 | `Rows_examined_sum` |
| `ReturnTotalRowCounts` | 返回总行数 | `Rows_sent_sum` |
| `ParseRowAvg` / `ReturnRowAvg` | 平均扫描 / 返回行数 | — |
| `CreateTime` | 日志统计时间 | — |
| `DBName` | 数据库名 | — |

不在白名单 ⇒ 一律按默认键（执行总次数倒序）。

### 3.4 指标快照的口径必须与列表页一致

列表页（`sql/slowlog.py::slowquery_review`）的过滤是：

```
SlowQuery JOIN SlowQueryHistory
  WHERE history.hostname_max = host:port
    AND history.ts_min BETWEEN start AND (end + 1 天)
    [AND history.db_max = db_name]
  GROUP BY checksum
```

本阶段的批量聚合**沿用同一组过滤条件**（同一个 history 表、同一组时间窗语义），
只是把「单条」变成「GROUP BY checksum 一次查一批」⇒ **列表里看到的行与被分析的对象一一对应**。

> ★ 与 Phase 1 的 `collector.aggregate_metrics()` 同源：都走**原始 SQL 聚合**，
> 不走 ORM 的 `aggregate()` —— 慢日志表的列名是大写开头的 `Query_time_sum`，
> 而模型里是 `query_time_sum`（靠 `db_column` 映射），且 `Bytes_sum` **模型里压根没有**
> ⇒ ORM 这条路走不通（详见 `collector.py` 模块说明）。

---

## 4. 状态派生（不落库）

| 实体 | 状态 | 来源 |
|---|---|---|
| `Batch.status` | `running` / `success` / `partial` / `failed` | **派生**：全部 success → success；有 failed 且有 success → partial；全部 failed → failed；存在 pending/running → running |
| `Batch.total/success/failed` | 计数字段 | **派生**：读时从条目聚合，**不落库** |
| `Item.status` | 落库 | 真实的执行状态，不是派生值 |

Batch 表里**不设** `status` / `total` / `success` / `failed` 列 ⇒ 不会两处状态打架。

---

## 5. 卡死检测（读时修，幂等）

worker 被 guard 杀掉时，条目的 `status` 会永远停在 `running`。

- item 有 `heartbeat_at`，处理中每条更新一次；
- **批次状态查询端点**顺带做一次轻量兜底：把 `status=running` 且
  `heartbeat_at < now - STALE_AFTER`（默认 600s）的条目标记为
  `failed`（错误信息：「分析进程被中断，可重试」）；
- 该兜底**不依赖任何后台定时任务**。

---

## 6. 限流与配额（设计稿 §5.6）

| 项 | 默认 | 说明 |
|---|---|---|
| 单批次条数上限 | 100 | 超出直接拒绝并提示；**勾选与 TOP N 两条入口都受此限** |
| TOP N 的 N 上限 | 100 | 同上 |
| 分片大小 | 10 条/片 | |
| 单条引擎超时 | 30s | 已有（Phase 2） |
| 分片超时 | 900s | django-q `timeout`，必须 > 单条超时 × 分片大小 |
| 同实例并发批次 | 1 | 避免多个批次同时打同一实例（默认档是 online ⇒ 硬要求） |

> 并发上限的判据是**实例配置 + 显式提交**，不做拓扑推断。

---

## 7. 前端

| 位置 | 改动 |
|---|---|
| 统计 tab 工具条 | `☑ 已选 N 条` 计数 + `一键分析`（主按钮，弹档位选择）+ `分析 TOP N`（弹 N + 排序键） |
| 第三个 tab「分析报告」 | 批次列表（批次号 / 实例 / 库 / 时间窗 / 档位 / 进度条 / 成功失败数 / 耗时 / 触发方式）+ 批次详情（条目表 + 看报告 / 重试） |
| 进度页 | 新标签页打开 ⇒ 轮询 `batch_status` ⇒ 显示批次汇总 + 条目列表 ⇒ 终态后停轮询 |

**不依赖 `window.open` 的返回值**（gh-ost 那边踩过 Electron 内置浏览器返回 null 的坑）。

---

## 8. 触碰的上游文件

| 文件 | 改什么 | 为什么必须改 |
|---|---|---|
| `archery/settings.py` | 加 `CUSTOM_SLOWQUERY_SHARD_SIZE` / `CUSTOM_SLOWQUERY_MAX_BATCH_ITEMS` / `CUSTOM_SLOWQUERY_TOPN_DEFAULT` / `CUSTOM_SLOWQUERY_SHARD_TIMEOUT` / `CUSTOM_SLOWQUERY_STALE_AFTER` | 配置走环境变量，不硬编码 |
| `sql/templates/slowquery.html` | 统计 tab 工具条 + 第三个 tab「分析报告」 | 慢日志页是上游模板 |

**不新增上游文件**：新模板放在本 app 内（`sql/extensions/slowquery_analyzer/templates/`），
新服务模块在本 app 内（`services/`），**不碰上游迁移目录**。

---

## 9. 验收（134 dev 真跑）

- 一次触发 **30 条** → 进度可见 → 终态正确；
- **故意让某条失败**（注入异常）→ 该条标 `failed`、其余 `success`、批次终态 `partial` → **重试该条成功**；
- **TOP N 入口触发 20 条** → 条目集合 = 按执行次数倒序的前 20 条（**逐条核对**）；
- 单测 + 浏览器 E2E。

> 验收结果见 §10。

---

## 10. 验收结果（134 dev 真跑）

> 验证环境：**134 dev** `/opt/archery/prod`（gunicorn 9003 + qcluster）。
> **110 prod 零变更**（本阶段没有碰生产）。
> 全部验证**以应用用户 `archery` 跑**（`scripts/_run134_as_archery.py`）——
> 应用用户下才复现得出来的缺陷（模板权限、soar 路径、worker 环境）才有意义。

### 10.1 单元测试

| 文件 | 项数 | 结果 |
|---|---|---|
| `tests/test_slowquery_batch.py` | **21** | 全过（Phase 3 新增，含本轮 4 项回归） |
| `tests/test_slowquery_l3.py` | 44 | 全过（Phase 2 回归） |
| `tests/test_slowquery_analyzer.py` | 57 | 全过（Phase 1 回归） |
| **合计** | **122** | **全过** |

> dev 上 MySQL 装了 `connection_control` 插件 ⇒ pytest 必须 `--reuse-db`。

### 10.2 端到端真跑（真实 django-q 链路，不是模拟）

脚本 `scripts/_e2e_134_phase03_batch.py`，以 `archery` 用户跑 `manage.py shell`：

| 用例 | 期望 | 实测 |
|---|---|---|
| 批量 30 条 | 切 3 片，进度推进到终态 | done 0 → 12 → 21 → 24 → 30，终态 `success`，**30/30** |
| 范围分布 | full / dml_to_select / rejected 都有 | **full 27 / dml_to_select 2 / rejected 1** |
| 等级分布 | P0/P1/P2 都有 | **P0 4 / P1 13 / P2 8 / 无等级 5** |
| 注入一条失败 | 该条 `failed`，其余 `success`，批次 `partial` | **1 failed + 2 success ⇒ `partial`** |
| 单条重试 | 该条转 `success`，批次转 `success` | **该条 `success`、批次 `success`** |
| TOP N 20 | 20 条、集合与顺序都对 | **20/20；集合一致 True、顺序一致 True、可复现 True** |
| TOP N 与列表页口径 | 集合必须一致 | **集合一致 True**；顺序不一致 False（**并列边界，非缺陷**，见 §11.6） |

### 10.3 浏览器 E2E（puppeteer，真实登录表单）

脚本 `C:\Users\hly\AppData\Local\Temp\archery_e2e\slowquery_phase03_e2e.js`
⇒ 日志 `phase03_e2e.log`，截图 `shots/phase03_*.png`。

**结果：PASS 48 / FAIL 0**（覆盖：登录 → 第三个 tab → 工具条首屏可见 → 勾选列位置 →
勾选计数 → 点勾选框不跳 tab → **点普通列仍跳明细 tab** → 一键分析 → 进度页终态 →
批次列表 → 分页控件 → 批次详情弹窗 → TOP N → 无 JS 报错）。

### 10.4 A/B 对照（本轮真跑抓出并修掉的 3 个产品 bug）

| # | 症状（改前） | 根因 | 修法 | 改后实测 |
|---|---|---|---|---|
| B1 | 点「一键分析」弹 **"触发失败：请先勾选要分析的 SQL"** | 前端 `params.SQLIds = ids`（**数组**）⇒ jQuery 序列化成 `SQLIds[]=a&SQLIds[]=b`（**键名带方括号**）⇒ 后端 `getlist("SQLIds")` 取空 | 前端改传**逗号分隔字符串**；后端额外兼容 `SQLIds[]` | 批次 **37** 建起来，条目数 3，终态 `success` |
| B2 | 第三个 tab 的批次列表永远是 **「没有找到匹配的记录」** | 后端统一信封 `{status,msg,data:{total,rows}}`，而 bootstrap-table 要**顶层** `{total,rows}` | 前端加 `responseHandler` 把 `res.data` 摊平 | 列表 **20 行**，第一行就是刚建的批次 **37**，带「详情/进度」按钮 |
| B3 | 批次列表**永远第 1 页**、实例过滤不生效 | bootstrap-table `method:'post'` 把 `queryParams` 的参数放进 **POST body**，而后端只读 `request.GET` | 后端参数 **POST / GET 都认** | 分页控件显示「总共 35 条记录」、页码 **1 \| 2** |

> 这 3 个 bug 的共同点：**单元测试全绿，只有浏览器真跑才暴露** ——
> 单元测试里 POST 的是 `SQLIds=ck1`（单值），而浏览器发的是 `SQLIds[]`（数组）；
> 单元测试里 GET 批次列表，而浏览器是 POST。
> ⇒ 已在 `tests/test_slowquery_batch.py` 补 4 项回归锁死这三条。

---

## 11. 踩坑记录

### 11.1 ★ jQuery 的数组参数，键名会带方括号

`$.ajax({data: {SQLIds: ['a','b']}})` 默认（`traditional=false`）序列化成
`SQLIds%5B%5D=a&SQLIds%5B%5D=b` ⇒ Django 收到的键是 **`SQLIds[]`**，不是 `SQLIds`。
⇒ `request.POST.getlist("SQLIds")` 返回 **空列表**。

**判据**：`getlist("SQLIds")` 与 `getlist("SQLIds[]")` 是**两个不同的键**。
**修法**：前端传逗号分隔字符串最省事；后端三种形态都认
（`SQLIds` 逗号串 / `SQLIds` 单值 / `SQLIds[]` 列表）。

> 教训：**别用"我 POST 了一个字符串"的单元测试去代表"浏览器 POST 了一个数组"**。

### 11.2 ★ bootstrap-table 要顶层 `{total, rows}`，不吃信封

本 app 的端点统一返回 `{status, msg, data:{...}}`（前端其它地方靠 `res.status !== 0` 判错），
而 bootstrap-table 期望**顶层** `total` / `rows` ⇒ 不摊平就永远是「没有找到匹配的记录」。
**修法**：`responseHandler` 里把 `res.data` 摊平。

### 11.3 ★ bootstrap-table 的 `method:'post'` 把参数放 POST body

`queryParams` 返回的参数在 POST 模式下进 **body**，不在 query string。
⇒ 后端只读 `request.GET` 的话，`page` / `size` / `instance_name` **永远取不到**
（表现：永远第 1 页、过滤不生效）。
**修法**：后端参数 **POST / GET 都认**（`request.POST.get()` 为空再回落 `request.GET.get()`）。

### 11.4 ★ `detailView` 的展开图标占 DOM 第 0 列

本表 `detailView: true` ⇒ bootstrap-table 在 `initBody` 里**先** push 一个
`<td><a class="detail-icon">` ⇒ 实际 DOM 列序是
**[展开图标][勾选框][日志统计时间][命令模板]…**
⇒ 「勾选列是第 0 列」只在 **`columns` 数组**里成立，**DOM 里它是第 1 列**。

**判据**：要确认勾选框在哪，看 `row.querySelectorAll('td')` 里**第几个** td 含
`input[name="btSelectItem"]`；别默认是第 0 个。

### 11.5 ★ `click-row` 的第 4 个参数才是列字段；`e.target` 恒为表格元素

bootstrap-table 的 `initBodyEvent` 里：
`e.trigger("click-row", row, element, field)`，其中
`field = getVisibleFields()[cellIndex - getDetailViewIndexOffset(options)]`。

- **`e.target` 不可用**：事件是在 `<td>` 上绑的，但 `e.target` 取决于实际点中的元素，
  拿它去判 `name === 'btSelectItem'` **永远不成立**（原写法）。
- 正确判据是**第 4 个参数 `field === 'state'`**（`state` 是勾选列的 field，
  也正是 bootstrap-table 内部 `stateField` 的来源）。

### 11.6 ★ `clickToSelect` 复活：上游的死代码被勾选列"激活"

上游统计表写了 `clickToSelect: true` 但**没有 checkbox 列** ⇒ 那行是**死代码**
（bootstrap-table 的 `clickToSelect` 是去点行内的 `[name=btSelectItem]`，找不到就什么都不做）。

Phase 3 真加了勾选列 ⇒ 它**突然生效** ⇒ **点行会顺带勾选该行**，
而本表的点行语义是「跳到明细 tab」⇒ 用户想看明细却误勾了一行
⇒ 后面点「一键分析」会把不想分析的 SQL 一起带走。

**修法**：统计表显式 `clickToSelect: false`（勾选必须**显式点复选框**）。

**附带结论**：`click-row` 事件是**无条件触发**的
（`trigger("click-row", ...)` 在 `clickToSelect` 判断**之前**）
⇒ 关掉 `clickToSelect` **不会**破坏"点行跳明细"的原有行为（E2E 已单独验这条）。

### 11.7 ★ 导出插件会自动隐藏勾选列，`ignoreColumn` 必须保持上游原值

`bootstrap-table-export.min.js` 的 `exportTable()`：
1. `o = this.header.stateField; o && n.hideColumn(o)` ⇒ **勾选列在导出前被移出 DOM**；
2. `if (detailView && detailViewIcon) ignoreColumn = [0].concat(用户传的)` ⇒
   插件自己把 **`0` 拼到最前面**（detailView 展开图标列）。

⇒ 导出时的 DOM 列序 = `[展开图标][日志统计时间][命令模板]…`，**与上游完全一致**
⇒ `ignoreColumn` **必须保持上游原值 `[0]`**。
⚠️ 改成 `[0,1]` 会多跳过一列（数据库名），是**回归**。

### 11.8 ★ TOP N 的顺序被 `GROUP BY checksum` 吃掉了

批量聚合是 `GROUP BY checksum` ⇒ **DB 按 checksum 字典序返回**，不是排名顺序。
直接返回 ⇒ **集合对、顺序全错**（TOP N 的语义就是"前 N 条"）。
**修法**：`collect_batch()` 按**入参 `checksums` 的顺序**重排（入参无 history 行的指纹跳过）。

### 11.9 ★ 并列不可复现 ⇒ 必须加次级排序键

实测 30 条夹具里 `ts_cnt` 有 **8 组并列**，第 20/21 位都是 `9.0`
⇒ 只按主键排，"谁进前 N"取决于 DB 的执行计划 ⇒ **同一份数据两次跑出两个不同的前 N**。

**修法**：排序项 = **主键 + `checksum` 升序**（`collector.sort_terms()`，纯函数可单测）。
ORM 侧排序用**模型字段名** `checksum`（不是别名 `SQLId`），取值用列表页同形状的字典行。

**口径结论**：TOP N 的顺序基准是**服务端同口径**（`list_checksums` 含次级键），
**不追求与列表页并列顺序一致**（列表页是分页的、无次级键，其自身并列顺序本就不稳定）。

### 11.10 ★ 工具条首屏不可见（`display:none` + 只靠 `shown.bs.tab`）

工具条默认 `display:none`，只在 `shown.bs.tab` 里显示 ⇒
**首屏 slowsql tab 本来就是 active**（不会触发该事件）⇒ 打开页面根本看不到「一键分析」，
必须切到别的 tab 再切回来才出现。
**修法**：抽出 `slowquery_sync_batch_toolbar()`，首屏 `$(function(){...})` 里直接调用，
切 tab 处复用同一函数。

### 11.11 ★ django-q2 的任务级 `timeout` 会覆盖集群默认

worker 里是 `timer_value = task.pop("timeout", timeout)` ⇒ **任务没带 timeout 就用
`Q_CLUSTER["timeout"]`（= 60s）**。那是**集群默认值**不是分片超时：
一条 10 条目的分片在 online 档很容易超过 60s ⇒ 被判超时 ⇒ **worker 被强制销毁、整片丢失**
（redis broker 是 fire-and-forget，**不重投**）。

⇒ **必须显式传** `timeout=CUSTOM_SLOWQUERY_SHARD_TIMEOUT`（默认 900s）。
配套的 worker 纪律见 §2.1。

### 11.12 ★ E2E 账号脚本禁止"删用户重建"

session 里存的是 `_auth_user_id` ⇒ **一旦删用户重建**（哪怕用户名一样），
所有指向它的 session **立刻失效** ⇒ 浏览器被 302 到 `/login/`。
实测对照：刚建 session → 直连 200；重建用户后 → 同一 session 302。

⇒ 账号脚本只 **create / 重置密码**；E2E 走**真实登录表单**，不注入 session。

### 11.13 E2E 脚本自身的四处缺陷（不是产品 bug）

| 现象 | 真因 | 修法 |
|---|---|---|
| 「登录成功（跳到 /index/）」失败 | Archery 登录后跳 **`/sqlworkflow/`**（工作台） | 判据改成「**不再是 `/login/`**」 |
| 「浏览器持有 sessionid」失败 | `sessionid` 是 **HttpOnly** ⇒ `document.cookie` 读不到 | 删掉这条断言 |
| 「bootstrap-table 记录到 N 个选中」`selections=-1` | `bootstrapTable` 是 **jQuery 插件**，DOM 元素上没有该方法 ⇒ 抛异常 | 改用 `window.jQuery('#slowsql-list').bootstrapTable('getSelections')` |
| TOP N 弹「N 必须是正整数」 | `dialog.type()` 是往输入框里**追加**，prompt 自带默认值 `'20'` ⇒ 变成脏值 | 改用 `dialog.accept('3')` 直接给值 |

### 11.14 批量聚合的 `history_rows` 与单条口径不一致

批量聚合 SQL 少了一列 `COUNT(*) AS row_cnt` ⇒ `history_rows` **恒为 0**，
与 `collect_single()` 的口径不一致（单条是真实 history 行数）。
**修法**：批量聚合补 `COUNT(*) AS row_cnt`。

