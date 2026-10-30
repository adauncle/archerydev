# 修复：上游「会话管理」事务信息 / 锁信息两个 tab 恒空表

日期：2026-10-30
类型：缺陷修复（bugfix）
范围：**上游文件**（`sql/engines/mysql.py` / `sql/db_diagnostic.py` / `sql/templates/dbdiagnostic.html`）
发现人：产品负责人（生产实测「没有显示数据出来」）
验证场地：**134 dev**（唯一真跑场地）；**110 prod 未做任何改动**
前一提交：`f60d235`

---

## 1. 症状

产品负责人在生产 Archery 的「会话管理」页（`/dbdiagnostic/`）点开两个 tab：

- **事务信息** → 表格空白，显示「没有找到数据」
- **锁信息** → 表格空白，显示「没有找到数据」

而同一页面的「进程状态」「Top表空间」两个 tab **正常有数据** → 用户判断「这两个功能坏了」。

---

## 2. 根因（全部实测确认，非推断）

一共挖出 **5 个独立根因**，其中 3 个直接导致「恒空表」，2 个导致「空态无法解释」。

### 根因 A：`truncateText is not defined` —— 表格根本渲染不出来（**最致命，也最隐蔽**）

服务器上实际跑的 `common/static/dbdiagnostic/js/db_info.js`（上游版本）里**没有** `truncateText` / `formatSqlText`
这两个函数（它自己的 mysql/doris 列 formatter 用的是内联的 `value.substr(0, 20)` 截断）。

但 `sql/templates/dbdiagnostic.html` 的「事务信息」tab 却用了它们：

```js
{ title: 'info', field: 'info', formatter: function (value, row, index) { return truncateText(value, 20); } }
```

→ formatter 抛 `ReferenceError` → **bootstrap-table 的 `initRow` 中断** → 整张表渲染不出来
→ 页面只剩一句「没有找到数据」，**跟「真的没数据」长得一模一样**。

浏览器控制台实测（134 dev，改之前）：

```
ReferenceError: truncateText is not defined
    at Object.formatter (http://172.20.2.134:9003/dbdiagnostic/:1435:29)
    at Object.calculateObjectValue (bootstrap-table.min.js:10:47378)
    ...
    at Object.success (bootstrap-table.min.js:10:109024)
```

**结论：上游「事务信息」tab 从来就没能显示过任何一行 —— 跟有没有数据无关。**
（仓库里那份 `db_info.js` 是 `f366066` 提交进来的改造版，带 `truncateText`，但**从未部署到任何服务器**；
服务器上跑的一直是上游原版。）

### 根因 B：过滤口径把「正在执行语句的长事务」全排除了

上游 `sql/engines/mysql.py:1167` `get_long_transaction()` 的过滤条件：

```sql
WHERE trx.trx_state = 'RUNNING'
  AND p.COMMAND = 'Sleep'
  AND p.time > {thread_time}
```

| # | 问题 | 后果 |
|---|------|------|
| ① | `p.COMMAND = 'Sleep'` | **正在执行语句（`Query`）的长事务被整体排除** —— 而 DBA 最该看的恰恰是这批：一条跑了几分钟的慢 SQL 正卡着行锁，别人全在等它 |
| ② | `p.time` 不是「事务已持续多久」 | `information_schema.PROCESSLIST.time` 是「**连接处于当前状态的秒数**」：`Query` 下=当前语句已执行秒数，`Sleep` 下=**空闲**秒数。一个开了 10 分钟的事务刚跑完一条语句进入 Sleep，`p.time` 立刻归零 → **长事务漏报** |
| ③ | 字段名误导 | 展示列 `trx_idle_time` 其实是 `TO_SECONDS(NOW()) - TO_SECONDS(trx.trx_started)`（= **事务已持续**），而 `thread_time` 是 `p.time`（= 连接状态已持续）。两个语义完全不同的量并排展示，名字都叫「时间」，DBA 无法判断该看哪个 |

生产实测逐条件拆解（核心库 172.20.2.205，实例 #5/#7）：

```
INNODB_TRX 总行数                       4
trx_state='RUNNING'                     4
只加 JOIN                                4    ← JOIN 没问题
JOIN + COMMAND='Sleep'                   1
JOIN + Sleep + p.time>3 (上游原条件)      0    ← ★ 卡在 p.time>3
```

当时的真实事务分布：

```
…895872  RUNNING  11:54:06  thread=45385501  'Query'  time=3  hly_accesscard_rw
…599696  RUNNING  11:54:09  thread=45379351  'Query'  time=0  hly_usercenter_rw
…950656  RUNNING  11:54:09  thread=45312526  'Query'  time=0  hly_flowcenter_rw
…059058  RUNNING  11:54:08  thread=45385350  'Sleep'  time=1  hly_accesscard_rw
```

**4 个正在运行的事务，1 个在执行 SQL、1 个空闲，恰恰因为 `COMMAND='Sleep' AND time>3` 这两个条件而一个都没进表。**

### 根因 C：锁信息只查「锁等待」，没有等待就必然 0 行

上游 `sql/engines/mysql.py:1104` `trxandlocks()` 的 SQL 是 `data_lock_waits` 的 **INNER JOIN**：

```sql
FROM performance_schema.data_locks rl
, performance_schema.data_locks l
, performance_schema.data_lock_waits lw
WHERE rl.ENGINE_LOCK_ID = lw.REQUESTING_ENGINE_LOCK_ID
  AND l.ENGINE_LOCK_ID = lw.BLOCKING_ENGINE_LOCK_ID
  ...
```

`data_lock_waits` **只在真的发生锁等待时才有行**。所以：

- 没有阻塞（= 系统健康）→ 0 行 → 页面「没有找到数据」
- 有锁被持有但没人在等 → 同样 0 行 → 页面「没有找到数据」

生产实测（核心库）：

```
performance_schema.data_locks 行数        2   ← 有锁被持有
performance_schema.data_lock_waits 行数   0   ← 但无锁等待
上游 8.0 锁等待 SQL (INNER JOIN waits)    0
```

→ 实例上明明有 2 个锁被持有，页面却一个字都不显示。**「当前无阻塞」被渲染成「没有找到数据」，用户完全无法区分「系统健康」与「功能坏了」。**

### 根因 D：空态文案不区分「真没有」与「查不了」

四个 tab 的 `responseHandler` 都是 `function (res) { return res; }`，后端出错时返回 `{"status":1,"msg":"..."}`
（**没有 rows / total**）→ bootstrap-table 把它渲染成**和真 0 行一模一样的空表**。

生产实测（access log 响应字节数反推后端返回体）：

```
POST /db_diagnostic/innodb_trx/    200  38 字节
POST /db_diagnostic/trxandlocks/   200  38 字节
POST /db_diagnostic/process/       200  5691 字节
POST /db_diagnostic/tablespace/    200  1087 字节
```

38 字节 = `{"status": 0, "msg": "ok", "rows": []}` → **SQL 执行成功，真 0 行**（`archery.log` 无对应 `[mysql.py:794][WARNING] MySQL语句执行报错`）。

### 根因 E：权限不足时提示不可行动

实例账号缺 PROCESS 权限时（生产实例 #38 AI，172.20.2.118）：

```
INNODB_TRX                → 1227 Access denied; you need PROCESS privilege
performance_schema.data_locks / data_lock_waits / events_statements_history
                          → 1142 SELECT command denied
权限 = GRANT USAGE ON *.* + GRANT SELECT ON hly_ai.*  /  hly_ai_agent.*
```

上游把 `(1142, "SELECT command denied to user ...")` 原样丢给前端，**DBA 看完不知道该去补哪个权限**。

### 根因 F（连带）：`info` 子查询把整条查询拖下水

上游把「最近执行的 SQL 文本」写成主 SQL 里的一个子查询（`performance_schema.events_statements_history` JOIN `performance_schema.threads`）。
**账号没有 performance_schema 的 SELECT 权限时，整个 SELECT 报 1142** → 主查询本来能出的数据也一起没了。
**权限问题伪装成「没数据」。**

---

## 3. 修法

### 3.1 `sql/engines/mysql.py`

| 改动 | 说明 |
|------|------|
| `get_long_transaction()` 重写 | ① 去掉 `p.COMMAND='Sleep'` 限制；② 过滤口径改为 `TIMESTAMPDIFF(SECOND, trx.trx_started, NOW()) > thread_time`（**事务已持续**）；③ `INNER JOIN PROCESSLIST` 改 `LEFT JOIN`（后台事务无对应连接时不该被丢掉）；④ 新增列 `trx_duration`（事务已持续秒数，权威口径）、`command`（连接当前状态 Query/Sleep）；⑤ `info` 拆成**独立查询** `_get_thread_sql_texts()`，失败只降级不影响主表 |
| 新增 `held_locks()` | 查**当前已持有的锁**（8.0 走 `performance_schema.data_locks`，5.7 走 `information_schema.INNODB_LOCKS`），并 LEFT JOIN `INNODB_TRX` 补事务信息 |
| 新增 `_get_thread_sql_texts()` | 单独取线程最近 SQL 文本；performance_schema 无权限时返回空 + warning，不阻断主流程 |
| `processlist()` 加 None 防护（**附带修复**） | 上游 `escape_string(command_type)` 在 `command_type` 缺失时 → `pymysql.escape_string(None)` → `AttributeError` → **整个「进程状态」tab 500**。浏览器正常会带这个参数，但手工构造请求就踩得到 |

### 3.2 `sql/db_diagnostic.py`

| 改动 | 说明 |
|------|------|
| 新增 `_friendly_error()` | 把 MySQL 原始报错翻成 DBA 能直接行动的中文（缺 PROCESS → 给出 `GRANT PROCESS ON *.*`；1142 → 提示补 performance_schema SELECT） |
| 新增 `_safe_held_locks()` | 取「已持有的锁」，失败只降级不阻断 |
| `trxandlocks()` 视图 | 返回体增加 `held_locks`（已持有的锁明细）、`stats`（等待数/持有数）、`warning` |
| `innodb_trx()` 视图 | 透传引擎层 `warning`；错误走 `_friendly_error()` |

### 3.3 `sql/templates/dbdiagnostic.html`

| 改动 | 说明 |
|------|------|
| **兜底定义 `truncateText` / `formatSqlText`** | 「存在才保留、不存在才补」，上游版和改造版 `db_info.js` 都能跑；`formatSqlText` 对 sql-formatter 解析失败也兜住，不让整张表崩 |
| 两个 tab 各加一条提示条 | 蓝色 = 真没有数据（带口径说明）；红色 = 查不了（带原始报错 + 可执行动作）；橙色 = 部分降级（warning） |
| `responseHandler` 拦截 `status !== 0` | 后端报错不再被渲染成空表，改为红色错误条 |
| 空态文案随状态变 | 错误态的空态改成「（查询失败，未取到数据 —— 详见上方红色提示）」，**不再在红色错误条下面写「当前没有长事务」** |
| `formatNoMatches` 分场景 | 事务信息：「当前没有符合条件的长事务」；锁信息：「当前没有锁等待（没有事务被阻塞）」 |
| 锁信息 tab 增加「当前已持有的锁」子表 | 无等待时也有有效内容；等待表与持有锁表**分开呈现**，不混在一起 |
| 事务信息列标题中文化 | 区分「事务已持续(秒)」与「连接已持续(秒)」，避免继续误导 |
| 删掉 `sortName:'total_size'` | 从 Top表空间 复制到锁等待表的残留字段（那里根本没有这一列） |

### 3.4 版本兼容

- 5.7 与 8.0 走各自的锁来源（`INNODB_LOCKS` / `data_locks`）
- `trx_operation_state` 列**在 5.7.44 的 `INNODB_TRX` 里也存在**（实测 24 列含该列）→ 长事务查询**无需版本分支**
- `TIMESTAMPDIFF(SECOND, ...)` 两版本均支持

---

## 4. 影响面

- **只影响展示逻辑**，不改任何 DDL / DML，不动上游数据
- 长事务的口径变了（原来只报「空闲长事务」，现在报「所有长事务」）→ **这是修复，不是回归**：原来漏报的长事务现在会被报出来，DBA 需要知道这一点
- 事务信息表新增 `trx_duration` / `command` 两列，`thread_time` 语义不变（连接状态已持续秒数）；`trx_idle_time` 字段被 `trx_duration` 取代
- 锁信息 tab 的 `rows`（锁等待）结构与字段名**完全不变**，老的数据消费方不受影响；新增字段都是可选的
- **110 prod 未做任何改动**

---

## 5. 验证记录（134 dev 真跑）

### 5.1 造现场

在 134 dev 目标 MySQL 上造了 4 种真实现场（脚本 `scripts/_dd_hold.py`，跑完自动回滚 + DROP SCHEMA）：

| 编号 | 现场 | 目的 |
|------|------|------|
| C1 | `BEGIN; UPDATE ...; SELECT SLEEP(1800);` → 连接 `command='Query'` | **旧口径抓不到的那一类** |
| C2 | `BEGIN; UPDATE ...;` 后连接空闲 → `command='Sleep'` | 旧口径能抓到，新口径应保持能抓到（证明是**超集**而非换口径） |
| A | `BEGIN; UPDATE ... WHERE id=1;` 后挂着 | 持锁方 |
| B | `BEGIN; UPDATE ... WHERE id=1;` | 被 A 阻塞 → 真实 `data_lock_waits` |

（`innodb_lock_wait_timeout` 调到 1800s，让锁等待能持续到验收结束。）

### 5.2 A/B 对照 —— 同一时刻、同一实例、同一份数据

```
[旧口径] 上游原 SQL (COMMAND='Sleep' AND p.time > 3)
  行数  = 2        ← 只有 C2 和 A

[新口径] 修复后 get_long_transaction()
  行数    = 3
    trx_duration=31s command=Sleep thread_time=31s  info=UPDATE ddtest.t1 SET v = v + 1 WHERE id = 1;
    trx_duration=31s command=Sleep thread_time=31s  info=UPDATE ddtest.t1 SET v = v WHERE id = 4;
    trx_duration=31s command=Query thread_time=31s  info=UPDATE ddtest.t1 SET v = v WHERE id = 3;
                                                  ↑ ★ 这一行就是旧口径漏掉的「正在执行语句的长事务」
```

锁信息同场景：

```
[锁等待] trxandlocks()  error=None 行数=1     ← 真实锁等待
[已持有] held_locks()   error=None 行数=8     ← 含 WAITING 那条
[裸计数] data_locks=8  data_lock_waits=1
```

### 5.3 真实 HTTP（走完整中间件栈，含 CSRF）

```
/db_diagnostic/process/       http=200  bytes=…   status=0  rows=3
/db_diagnostic/innodb_trx/    http=200  bytes=1444 status=0  rows=3
    ↳ command=Query 的那一行在列
/db_diagnostic/trxandlocks/   http=200  bytes=4356 status=0  rows=1
    ↳ held_locks=8  stats={'wait_count': 1, 'held_lock_count': 8}
```

### 5.4 浏览器验收（四种状态全过，控制台 0 报错）

| 状态 | 场景 | 实际表现 |
|------|------|----------|
| **有数据** | 事务信息 | 蓝色条「**共 3 个长事务**。口径：事务状态 RUNNING 且已持续超过 3 秒；连接状态包含「执行中 Query」与「空闲 Sleep」两类。」+ 表格 3 行（含 `command=Query` 那行） |
| **有数据** | 锁信息 | 蓝色条「**当前锁等待 1 条，已持有锁 8 条**」+ 锁等待表 1 行 + 「当前已持有的锁（共 8 条）」子表 8 行 |
| **查不了** | 权限不足实例（新建低权限账号 `dd_limited`，只有 `SELECT ON archery_prod.*`） | 红色条「查询失败：该实例的账号**缺少 PROCESS 权限**，无法查看事务 / 锁信息。请 DBA 执行：`GRANT PROCESS ON *.* TO '用户名'@'主机';`（MySQL 原始报错：(1227, …)）」+ 空态文案「（查询失败，未取到数据 —— 详见上方红色提示）」 |
| **真没有** | 停掉现场后 | 蓝色条「**当前没有长事务**。口径：…」/「**当前没有锁等待（没有事务被阻塞）**。已持有锁 0 条」 |

低权限实例复现的生产原始报错：

```
INNODB_TRX                → OperationalError(1227, 'Access denied; you need (at least one of) the PROCESS privilege(s) for this operation')
performance_schema.data_locks → OperationalError(1142, "SELECT command denied to user 'dd_limited'@'127.0.0.1' for table 'data_locks'")
```

### 5.5 测试

- 新增单测 `tests/test_db_diagnostic_display.py`：**30 项全绿**
  （引擎口径 / 降级 / 版本分支、视图层返回体与友好化、模板层回归锁点）
- 引擎既有单测 `sql/engines/test_mysql.py`：**79 项全绿**
- 全仓 `tests/`：**370 passed / 7 failed**
  → 7 个失败是**钉钉 OA 线既有夹具 bug**（`tests/test_dingtalk_person_notifier.py` 5 个 + `tests/test_dingtalk_oa_integration.py` 2 个，
  `resource_group_id=25` 外键约束 1452），与本次改动无关，**基线同样是这 7 个**（已另立任务处理）

### 5.6 现场清理（残留检查全过）

```
dropped schema ddtest
dropped user dd_limited@%
dropped user dd_limited@localhost
deleted 低权限测试实例 rows=1
show databases like 'ddtest'                    -> ()      ← 无残留
select count(*) from mysql.user where user='dd_limited' -> ((0,),)  ← 无残留
data_lock_waits 行数 = ((0,),)                   ← 无残留锁等待
一次性 Cookie 桥：进程已停、/root/_session_bridge_134.py 已删
/tmp/_dd_* /tmp/_probe_* 临时文件已删
服务状态：archery-prod-gunicorn / archery-prod-qcluster / raccoonx.service 均 active
```

---

## 6. 顺带发现（未处理，仅记录）

1. **134 dev 元库里有一条历史遗留的坏实例** `id=5 'tmp_probe_inst'`（host=`h`，连不上），是更早某次调试留下的垃圾行，会出现在实例下拉里。本次未删（属于存量数据清理范畴）。
2. **仓库里的 `common/static/dbdiagnostic/js/db_info.js` 与服务器上跑的不一致**：仓库那份（`f366066` 提交的改造版）带 `truncateText`/`formatSqlText`，服务器上跑的一直是上游原版。本次用「模板自带兜底定义」的方式让两边都能跑，**没有动这个静态文件**（避免影响进程状态/Top表空间等其它 tab）。若将来整体同步 `common/static/`，模板的兜底逻辑依然兼容。
3. **钉钉 OA 线 7 个既有测试夹具 bug**（另立任务）。

---

## 7. 关联

- 上游源码位置：
  - `sql/engines/mysql.py:1104` `trxandlocks()` / `:1167` `get_long_transaction()` / `:1030` `processlist()`
  - `sql/db_diagnostic.py:160` `trxandlocks()` / `:197` `innodb_trx()`
  - `sql/templates/dbdiagnostic.html` `get_trx_list()` / `get_trxandlocks_list()` / `render_held_locks()`
- 同类教训见 agent memory《用 access log 的响应字节数反推后端返回体，区分「没数据」和「查不了」》
- 新增教训：**「表格空」可能是渲染抛异常，而不是没有数据** —— 浏览器控制台的 `ReferenceError` 是最快的入口
