# Phase 3：高频采样 + 增量视图（让巡检不再错过负载尖峰）

日期：2026-10-30
类型：功能（新功能，非缺陷修复）
范围：`sql/extensions/sql_inspect/`（扩展内，不改上游文件）
关联：Phase 2 `docs/changelogs/2026-10-29_sql-inspect-phase2-metric-trend-baseline.md`（commit `d741e79`）
前一提交：批量体检修复 `9f51832`

---

## 1. 产品负责人拍板 + 需求澄清

产品负责人提出：

> 「实际的生产情况是，比如某个时间段出现负载，而定时巡检又错过了这个负载时间区间，
> 那岂不是巡检没什么作用。所以巡检是可以自定义覆盖历史时间段的。」

**方向拍板**：选 **A. 高频采样 + 增量视图**（不选「慢日志历史窗口」那条路）。

### 1.1 动手前先把需求边界查实（全部实测，非推断）

这句话里有**两个不同的诉求**，可行性差别极大，必须分开回答：

| 诉求 | 可行性 | 实测依据 |
|------|--------|---------|
| ① **巡检覆盖任意历史时间段**（查上周二晚上发生了什么） | ❌ **RaccoonX 那 69 项做不到** | `inspection_query` 表**只有 `query_sql` 文本字段，没有任何参数字段**；引擎 `engine.py:1619` 直接 `sql = q.get('query_sql','')` 执行，**无参数化机制**。且 `SHOW GLOBAL STATUS LIKE 'Slow_queries'` 返回的是**启动以来累计数**，SQL 语义上无法表达"最近 1 小时" |
| ② **别错过负载尖峰** | ✅ **能** | 采集成本实测 **~26 ms/次**（134 dev，140 张表），1 分钟一档开销 **0.04%** |

### 1.2 为什么"配置体检类"巡检不需要时间窗口

RaccoonX 的 69 项巡检本质是**配置体检**，不是**行为分析**：

| 类型 | 举例 | 需要时间窗口吗 |
|------|------|----------------|
| 配置体检类 | 密码策略、字符集、缓冲池大小、权限越权、事件调度器开关 | ❌ **不需要** —— 问的是"当前配置对不对"，不是"过去发生了什么" |
| 负载类 | QPS 尖峰、慢查询、连接数峰值、锁等待、IO 抖动 | ✅ **需要** —— 而 RaccoonX 恰恰**只在累计维度上**采集，是真空档 |

→ 所以本 Phase **不去改造 RaccoonX 的 69 项**（改不动也不该改），
而是**在 Archery 侧把"负载类"这一维补齐**。

### 1.3 MySQL 侧"能回看任意历史"的数据源盘点

134 dev 实例 #1 实测：

| 数据源 | 能回看任意窗口？ | 实测 |
|--------|-----------------|------|
| **慢日志** | ✅ 能 | `slow_query_log=1` 已开；但 `log_output=FILE` → 在**本机文件** `/dbdata/mysql/log/slow.log`，格式带完整时间戳 `# Time: 2026-10-10T15:56:55.139721+08:00`（最后更新 10-10） |
| `mysql.slow_log` 表 | ⚠️ 现在是**空的** | 因为 `log_output=FILE` 不写表 |
| `events_statements_history` | ❌ 不可靠 | 仅 64 行，`TIMER_START` 相对跨度 **26 天** —— 环形缓冲覆盖时长完全不可控、**重启即丢** |
| `events_statements_history_long` | ❌ 没开 | 0 行 |
| `events_statements_summary_by_digest` | ❌ 拆不出窗口 | 6579 行，有 `FIRST_SEEN/LAST_SEEN` 但是**累计**的 |

→ **慢日志是唯一真正的历史源**，但它要求 `log_output=FILE,TABLE` + `SELECT mysql.slow_log` 权限 +
清理策略，**跨环境改造重**（110 有 19 个 instance，多数是远程 MySQL，读不了本地文件）。
产品负责人已选择**先不做**这条，留作后续独立立项。

> ⚠️ **本段结论已被 110 prod 实测推翻**（2026-10-30 11:41）：
> 上面这张表查的是 **134 dev 那台测试 MySQL**。
> 在 **110 prod** 上，上游 Archery 已经把慢日志历史落库了
> （`mysql_slow_query_review_history` **97,956 条 / 近 3 年 / 仍在采集**），
> **不需要**改 MySQL 配置 —— 详见 §1.5 末尾的修正块。

### 1.4 采集成本实测（决定采样频率的依据）

134 dev 实例 #1，各查询跑 5 次取中位：

| 查询 | 中位耗时 |
|------|---------|
| `SHOW GLOBAL STATUS` | 3.6 ms |
| `SHOW GLOBAL VARIABLES` | 4.7 ms |
| `information_schema.TABLES` 全扫 | 2.5 ms |
| `sys.host_summary` | 14.4 ms |
| `sys.schema_table_lock_waits` | 0.8 ms |
| **一次采集合计** | **~26 ms** |

→ 1 分钟一档 = 每分钟 0.026 秒 = **0.04% 开销**，完全无压力。

### 1.5 【实测结论】一键巡检的"巡检时间范围"到底是多少

产品负责人追问："一键巡检的巡检时间范围多少？"
下面是**源码级 + 真跑**双重取证后的结论，不是推断。

#### 结论一句话

> **一键巡检 = 一个时间点，没有时间范围。**
> 它体检的是"巡检那一刻"的库；其中 16 项累计计数器顺带告诉你"**自 MySQL 上次启动至今**"的累计量。
> **能回看任意历史时间段的项：0 条。**

#### 取证 1：Archery 侧压根没传时间参数

`services/raccoonx_client.py::trigger_inspect` 的 payload 只有：

```python
body = {"db_type", "host", "port", "user", "password", "mode"}   # + inspector
```

**没有任何时间字段** → 巡检范围完全由 RaccoonX 决定，Archery 侧**不可选、也传不了**。

#### 取证 2：RaccoonX 引擎原样执行 SQL，无参数化

`modules/inspection/engine.py:1619` → `sql = q.get('query_sql', '')`，原样执行。
全文件里唯一的 SQL 改写是 `table_schema` 替换（`re.sub`，针对有库名概念的库型，MySQL 不涉及），
**没有任何时间窗口注入**。

#### 取证 3：69 项 SQL 的时间语义分类（查 `inspection.db` 实库）

MySQL 默认模板 = 21 章 / **69 项**（全部 enabled）。逐条分类：

| 类别 | 条数 | 覆盖范围 |
|------|------|---------|
| 瞬时快照（`SELECT @@` / `SHOW VARIABLES` / `information_schema` 等） | **51** | **巡检那一刻**，历史覆盖 = 0 |
| 累计计数器（`SHOW GLOBAL STATUS`） | **16** | **MySQL 上次启动 → 巡检那一刻** |
| 带时间条件、但仍是**当前状态** | **2** | `innodb_long_trx`（当前跑超 60 秒的事务）、`stale_tables`（7 天没更新的表） |
| **能回看任意历史窗口的** | **0** | — |

那 2 条"带时间窗口"的项容易被误读 —— 它们是"**筛当前状态**"（长事务 / 陈旧表），
不是"回看某段时间发生过什么"。

累计计数器那 16 项具体是：
`Uptime` / `Threads_connected` / `Max_used_connections` / `Aborted_connects` /
`Connection_errors%` / `Threads_running` / `Queries` / `Com_commit` / `Com_rollback` /
`Innodb_rows_%` / `Innodb_data_%` / `Innodb_buffer_pool_reads` /
`Innodb_buffer_pool_read_requests` / `Innodb_buffer_pool%` / `Slow_queries` / `Binlog_cache%`

#### 取证 4：真跑闭环（134 dev，实例 #2）

```
MySQL uptime        = 1,900,930 秒 = 22.00 天
Slow_queries        = 1
Queries             = 813,421
```

→ 巡检查到的"**慢查询数 = 1**"，真实含义是「**22 天以来一共 1 条**」，
**不是**"最近 1 小时 1 条"。
→ 同理"语句数 813,421" = 22 天累计，不是当前 QPS。

（这也是 Phase 3 为什么必须做增量视图：累计计数器本身是**自启动至今**的口径，
拿它当"当前负载"看会严重误导。）

#### 取证 5：基线是**静态阈值**对比，不是"和上次比"

`inspection_baseline` 表结构 = `operator + expected_value(_min/_max)`，
比如 `expire_logs_days <= 7`、`innodb_flush_log_at_trx_commit >= 1`。
→ 巡检产出的是"**当前值 vs 固定阈值**"，**不产出变化量**，也不做"与上次巡检的差"。

#### 取证 6：为什么这台库回看不了历史（数据源实测）

| 数据源 | 实测 | 能否回看任意窗口 |
|--------|------|-----------------|
| 慢日志文件 | `log_output=FILE`、`slow_query_log=ON`、`long_query_time=10` → 写**本机文件** `/dbdata/mysql/log/slow.log`，**最后修改 2026-10-10**（20 天没动） | ❌ 文件在本地，且已停更 |
| `mysql.slow_log` 表 | **0 行**（因为 `log_output=FILE` 不写表） | ❌ 空表 |
| `events_statements_history` | 108 行，`TIMER_START` 跨度 = **337 秒 ≈ 5.6 分钟** | ❌ 环形缓冲，重启即丢 |
| `events_statements_history_long` | **0 行**（没开） | ❌ 没开 |
| `events_statements_summary_by_digest` | 8018 行 | ❌ 累计口径，拆不出窗口 |

#### 澄清：页面上的「时间」筛选器 ≠ 巡检时间范围

任务列表页那个「时间」下拉是按**任务创建时间**筛列表
（`views.py::task_list` → `created_at__gte = now - N days`），
跟"这次巡检的内容覆盖了哪段时间"**毫无关系**，容易误读。

#### 那"带时间范围"的一层在哪？

只有 **Phase 3 的增量视图**：

```
get_delta_trend(days=1)  → 回看 1 天,  桶=5 分钟,  桶数=104, 采样点=135
get_delta_trend(days=7)  → 回看 7 天,  桶=15 分钟, 桶数=67,  采样点=135
get_delta_trend(days=30) → 回看 30 天, 桶=60 分钟, 桶数=17,  采样点=135
```

但它的**上限 = 采样历史长度**（从开始采样算起），不是无限回溯。

> ### ⚠️ 2026-10-30 11:41 修正（本节上方"只能靠慢日志表"的判断在**生产上不成立**）
>
> 上面的结论基于 **134 dev**（那台是**测试 MySQL**：`mysql.slow_log` 0 行、慢日志文件停在 10-10）。
> 在 **110 prod** 上核对同一件事，实况**正好相反**：
>
> | 表 | 行数 | 跨度 |
> |----|------|------|
> | `mysql_slow_query_review_history` | **97,956** | **2023-12-04 ～ 2026-10-30（近 3 年）** |
> | `mysql_slow_query_review` | **5,579**（去重 SQL 模板） | — |
>
> 最近 7 天每天 120~185 条 → **采集器仍在跑**；
> 上游接口 `sql/urls.py:150` `slowquery/review/` **本来就带 StartTime/EndTime**。
>
> → **要覆盖"采样开始之前"的历史，根本不用改 MySQL 配置**：
>   上游 Archery 已经把慢日志历史落库了，**数据一直躺在元库里没人用**。
>   正确做法是**读上游那张表**，而不是接 RaccoonX 的「实时慢查询」页
>   （后者读 `events_statements_summary_by_digest`，**累计口径无时间窗口**，
>    UI 上那个"最近 5 分钟"下拉是装饰性的 —— 接它是倒退）。
>
> **方案与局限**（2026-10-30 11:41 调研结论，产品负责人决定**暂缓**，未实施）：
> - 数据源：`mysql_slow_query_review_history`（小时级聚合，`ts_cnt`=该小时次数）
> - 时间口径：**上次巡检时间 → 本次巡检时间**（天然增量，不重复不漏计）
> - 产出：落成 `InspectFinding`（慢 SQL 类）计入健康分
> - 局限 1：110 的 17 个 instance 只覆盖 **9 个 host**，11 个无数据
> - 局限 2：小时粒度，给不出精确时刻分布
> - 局限 3：只收超过 `long_query_time` 的语句，秒级慢 SQL 看不到
> - 局限 4：`hostname_max` 是 `host:port`，历史上同 host 换过端口，
>   关联实例**必须 host+port 精确匹配**（实测 2 个历史 host 已匹配不上）
> - dev 前置：134 dev **没有那两张表**（上游不带迁移，`sql/migrations/` 只有 7 个
>   二次开发迁移，均未建它们）→ 需先补迁移 + 灌测试数据
>
> **通用教训**：拿 dev 环境的某个数据源状态去推断生产，必须先在生产上核对同一个数据源。
> dev 是测试库，生产是业务库 + 业务侧采集器，状态可以完全相反。

---

## 2. 架构决策

### 决策 1：采样频率 10 分钟 → **1 分钟**

- 默认 cron `*/10 * * * *` → **`*/1 * * * *`**（`CUSTOM_SQL_INSPECT_METRICS_CRON` 可改）
- 负载尖峰的捕获粒度从 10 分钟降到 1 分钟
- **必须配套保留期清理**（见决策 5），否则表会膨胀

### 决策 2：增量 = **相邻采样点做差**，按时间桶聚合

采样间隔**不保证均匀**（切换 cron 前后不同、任务可能漏跑），所以不能假设"每点间隔固定"。

算法：

```
对同一实例的采样序列 (s0, s1, ..., sn) 按 collected_at 升序:
  对每对相邻点 (a, b):
     dt = b.collected_at - a.collected_at
     若 dt <= 0 → 跳过
     对每个累计计数器 c:
        若 a[c] 或 b[c] 为 None → 该指标这一对不参与 (别的指标不受影响)
        d = b[c] - a[c]
        若 d < 0 → **整对跳过** (MySQL 重启导致计数器归零, 差值是负的, 不能算进增量)
     上面没有触发"整对跳过"时:
        把 (dt, d) 归到 **b 所在的时间桶**
        更新该桶的起点/终点 (a 的时间 / b 的时间)
每个桶:
  累计增量 = 桶内所有 d 之和
  时间跨度 = 桶内最后一个 b 的时间 - 桶内第一个 a 的时间
  速率 = 累计增量 / 时间跨度
```

→ 不管采样间隔多不均匀，算出来的速率都正确。
（134 实测：10 分钟档时跨 1202 秒的桶算出来 ΔQPS = 0.30，与 601 秒的桶一致 ✅）

**为什么"归零那一对"的跨度也不计入**：分母不能比分子覆盖的时间长。
如果跨度还留着那一对的时间（MySQL 重启前后那 60 秒），分子却是**重启前**的计数，
算出来的速率会被**系统性低估** —— 而"低估负载"恰好是这类页面最不能出的错。
→ 整对丢掉：增量不算，跨度也不算。

**为什么"某一端为 None"只跳过该指标**：采集器是**逐项降级**的
（某个系统视图不存在时只丢那一个指标，其余照常采），
所以一次采集失败不代表这一对的所有指标都不可信。

### 决策 3：增量视图分**三类指标**，各用各的算法

| 类别 | 指标 | 算法 | 为什么 |
|------|------|------|--------|
| **增量类** | `queries` / `questions` / `slow_queries` / `statements` / `table_scans` / `file_ios` / `table_locks_waited` / `lock_waits` / `innodb_lock_waits` | 相邻做差 | 累计计数器，差值就是"这段时间新增了多少" |
| **极值类** | `threads_connected` / `threads_running` / `connection_usage_pct` / `buffer_pool_used_pct` | 桶内 max | 瞬时量不能做差，但**区间峰值**才回答"有没有打满" |
| **增长类** | `db_size_mb` / `table_count` | 桶内末值 - 首值 | 回答"这段时间库长了多少" |
| **生命周期类** | `max_used_connections` | 区间 max（**只作参照，不画曲线**） | 它是 MySQL **自启动以来**的历史最大值，不是区间峰值 |

→ 极值类里的 **`connection_usage_pct` 峰值**和 **`buffer_pool_used_pct` 峰值**是这轮最有价值的两个数：
它们直接回答"这段时间有没有把连接打满 / 缓冲池打满"——**这正是定时巡检会错过的那类信息**。

**为什么 `max_used_connections` 要单独拎出来（决策 3 的修正）**：
`Max_used_connections` 顾名思义是"**自 MySQL 启动以来**的最大连接数"，它**单调不减**，
桶内取 max 得到的还是那个历史值 —— 它**不是区间峰值**。
134 dev 上它恰好只有 14（量级和区间峰值 4~11 接近，**看不出来**），
但生产库上它可能是几百，而区间峰值只有几十 —— 画在同一根轴上，
**真正想看的"这段时间有没有打满"会被压成贴底的一条直线**。
→ 改成 KPI 参照卡（"历史最大连接数(自启动) 14"），不进曲线。

### 决策 4：桶大小随回看天数自适应

| 回看天数 | 桶大小 | 桶数 |
|----------|--------|------|
| 1 天 | 5 分钟 | 288 |
| 7 天 | 15 分钟 | 672 |
| 30 天 | 1 小时 | 720 |
| 90 天 | 3 小时 | 720 |
| 180 天 | 6 小时 | 720 |
| 365 天 | 1 天 | 365 |

→ 任何档位都是**几百个点**，图不会挤成一团也不会空。

### 决策 5：保留期清理（防止表膨胀）

1 分钟 × 19 个 instance × 1440 = **27,360 行/天**。不清理的话一年上千万行。

- `CUSTOM_SQL_INSPECT_METRIC_RETENTION_DAYS`，默认 **30 天** → 最多约 82 万行
- 清理**挂在采集任务里**（每次采集顺带删过期数据），**不新增 django-q2 Schedule**
  —— 删 0 行是常态（99.9% 的时间），偶尔删一批，开销可忽略，且不需要多一个调度器
- 现有索引 `idx_inspect_metric_time`（`-collected_at`）保证删除走索引 ✅

### 决策 6：采集加并发锁

1 分钟一档时，如果目标 MySQL 挂住（`read_timeout=30s`），
19 个实例最坏情况 570 秒 > 60 秒 → **下一轮会重入**，产生重复采样。

→ 加 cache 锁（沿用 `inspect` 已有的 cache 槽位模式）：上一轮还在跑就跳过本轮。

### 决策 7：UI = 趋势页加 **Tab**，不新开页面

`?instance=1&days=30&mode=delta`

- `mode=cumulative`（默认）→ 现有内容不动
- `mode=delta` → 增量视图

同一个实例选择器、同一个天数选择器，只是换一种看法。
**不做成两个菜单项** —— 它们是同一份数据的两种读法。

### 决策 8：口径必须写在页面上

增量视图底部要有明确说明，避免 DBA 误读：

- 增量 = **相邻两次采样的差值**，不是 MySQL 原生的时间段统计
- 覆盖范围 = **从开始采样之后**（不是任意历史）
- 采样越密，尖峰捕捉越准

---

## 3. 数据模型

**不变**。`ext_inspect_metric` 表结构、索引全部沿用 Phase 2：

```
idx_inspect_metric_inst  (instance, -collected_at)
idx_inspect_metric_time  (-collected_at)
```

→ 1 分钟采样下，增量查询（按 instance + 时间范围）和保留期清理（按时间）**都走索引**。

---

## 4. 交付物清单

**修改**
- `services/trend.py` —— 加 `DELTA_COUNTER_FIELDS` / `DELTA_EXTREME_FIELDS` / `DELTA_GROWTH_FIELDS` / `DELTA_LIFETIME_FIELDS` / `auto_bucket_minutes()` / `_normalize_days()` / `get_delta_trend()`
- `services/charts.py` —— 加 `DELTA_CHARTS` / `build_delta_chart()` / `build_delta_charts()`（支持虚线区分）
- `views.py::trend` —— 加 `mode` 参数 + 增量模式的上下文预合并 + `_bucket_label()`
- `templates/sql_inspect/trend.html` —— 加 Tab + 增量视图区（7 张 KPI 卡 + 4 张图 + 口径说明卡）
- `services/scheduler.py` —— `METRICS_DEFAULT_CRON` 改 `*/1 * * * *`
- `tasks.py` —— 加并发锁（`METRICS_LOCK_KEY`）+ `purge_old_metrics()` 保留期清理
- `archery/settings.py` —— `CUSTOM_SQL_INSPECT_METRICS_CRON` 默认改 `*/1 * * * *`；加 `CUSTOM_SQL_INSPECT_METRIC_RETENTION_DAYS`（默认 30）

**新增**
- `tests/test_sql_inspect_phase3.py` —— 29 项新单测
- 无新表、无新路由、无新视图

---

## 5. 验证计划

| 层级 | 内容 |
|------|------|
| 单测 | 增量算法（不均匀间隔 / 计数器归零 / 空数据 / 单点）、桶大小映射、清理逻辑 |
| 全量回归 | `sql_inspect` 全套必须全绿 |
| 134 dev 真跑 | 改 1 分钟 cron → 等真实采样 → 增量视图出图且数值合理（与手算对照） |
| 浏览器验收 | 累计 / 增量两个 Tab 都能出图 |
| 无残留 | 表行数与保留期行为符合预期 |
| 110 prod | **零改动**（本轮不动 110） |

---

## 6. 实际执行记录

### 6.1 单测

`tests/test_sql_inspect_phase3.py` —— **29 passed**

| 分组 | 项数 | 覆盖 |
|------|------|------|
| 增量算法 | 8 | 空数据 / 单点无增量 / 差值与速率 / 不均匀间隔 / 计数器归零 / None 降级 / dt=0 |
| 三类指标 | 3 | 区间峰值取 max / 规模量取首尾差 / 桶大小切分 |
| 桶映射 | 2 | 6 档映射 + 越界兜底 |
| 保留期清理 | 3 | 只删过期 / 无过期返回 0 / 配置坏值退回默认 |
| 并发锁 | 2 | 锁住时跳过本轮 / 正常路径释放锁 |
| 视图 | 3 | delta 渲染 / 非法 mode 回退 / 默认仍是累计 |
| 口径守卫 | 4 | 生命周期量不进曲线 / 折线重合序列必须虚线 |

> 视图测试走 **django.test.Client**（真实 session + 中间件链），不用 RequestFactory ——
> 视图用 `render()` 返回 `HttpResponse`，**没有 `context_data` 属性**（那是 TemplateResponse 才有的），
> 想断言上下文必须走真实渲染。

### 6.2 全量回归

| 范围 | 结果 |
|------|------|
| `tests/ -k sql_inspect` | **275 passed** |
| `tests/`（全仓） | **352 项中 345 passed / 7 failed** |

> ⚠️ 全仓那 7 个失败**与本次改动无关**，是钉钉 OA 线（commit `85d859e`）的**既有测试夹具 bug**：
> `tests/test_dingtalk_person_notifier.py` 直接 `resource_group_id=25` 建
> `ext_group_dingtalk_auditor`，但没建对应的 `ResourceGroup` 行 → FK 约束报错
> `IntegrityError: (1452, Cannot add or update a child row...)`。
> 失败文件与本次改动无交集（本次只动 `sql/extensions/sql_inspect/` + `archery/settings.py`）。
> **另立一次提交修**，不混进本 Phase。

### 6.3 134 dev 真跑

**部署**：8 个文件逐个 md5 双向核对，全对（`scripts/_p3_md5_check.py`）→ 重启 gunicorn + qcluster。

**采样频率切换（A/B 对照，同一台库、同一张表）**：

| 时刻 | 采样间隔 | 证据 |
|------|---------|------|
| 改之前 | **601.2 s** | 09:00:25 → 09:10:27 → 09:20:28 → 09:30:29 → 09:40:00 → 09:50:01 → 10:00:03 |
| 改之后 | **60.1 s** | 10:12:03 → 10:13:03 → 10:14:03 → 10:15:03 |

django-q2 调度状态（`manage.py shell` 实查）：

```
name=sql_inspect_metrics cron=*/1 * * * * type=C cluster=134dev repeats=-1
next_run=2026-10-30 10:12:00 func=sql.extensions.sql_inspect.tasks.collect_all_metrics args=()
```

→ `type=C`（单字符枚举）、`cluster=134dev`（各环境自己的 cluster 名）、`args=()`（tuple 字面量），
三个 Phase 1.5 踩过的坑全部避开。

**增量算法实跑**（instance 1，119 个采样点）：

```
get_delta_trend(days=1)  → bucket=5 分钟   桶数=100  采样点=119
   summary: d_queries=42620  r_queries=0.735/s  x_threads_connected=11  l_max_used_connections=14
   point 10:00:00  span=601.2s  d_queries=178    r_queries=0.2961
   point 10:10:00  span=840.5s  d_queries=8753   r_queries=10.4141
   point 10:15:00  span=60.1s   d_queries=56     r_queries=0.9313

get_delta_trend(days=7)  → bucket=15 分钟  桶数=65
get_delta_trend(days=30) → bucket=60 分钟  桶数=17
auto_bucket_minutes: 1→5  7→15  30→60  90→180  180→360  365→1440
```

→ 桶大小按回看天数自适应 ✅；速率分母用**实际时间跨度**（601s / 840s / 60s 各不相同）✅。
`10:10` 那个桶 span=840.5s > 桶宽 300s 是**设计如此**：
它装的是"跨越 10 分钟档→1 分钟档切换"的那一对相邻点，
跨度取实际时间才不至于把速率算错。

**保留期清理**：`collected_at < now-30d` 的行数 = **0** ✅（清理逻辑挂在采集任务里，正常运行时删 0 行）。

### 6.4 浏览器验收（真实登录态，窄视口 506px）

| 项 | 增量 Tab | 累计 Tab |
|----|---------|---------|
| Tab 高亮 | ✅ | ✅ |
| KPI 卡 | 7 张（采样点 / 桶数 / 平均QPS / 新增慢查询 / 新增语句数 / 连接使用率峰值 / 历史最大连接数 / 库大小增长） | 4 张（巡检记录数 / 水位采集次数 / 最近健康分 / 最近风险） |
| 图表 | 4 张全出（吞吐增量 / 新增异常次数 / 连接峰值 / 占用率峰值） | 健康分 + 风险条目 + 6 组指标全出 |
| 口径说明卡 | ✅ | ✅ |
| 天数切换器 | 保留 `mode` 参数 ✅ | 保留 `mode` 参数 ✅ |
| 控制台报错 | **0** | 0 |

窄视口（506px）下所有卡片与图表**完整可见，无裁切**（Phase 2 曾在这档宽度下抓到过
`overflow:hidden` 把表格尾列裁掉的 bug，本轮复验无此问题）。

### 6.5 真跑 + 验收抓出并修掉的 5 个问题

| # | 现象 | 根因 | 修法 |
|---|------|------|------|
| 1 | 计数器归零那一对（MySQL 重启）**占着跨度**，速率被系统性低估 | 跨度在判断"差值是否为负"**之前**就更新了 | 改成先算差值、判归零，**归零整对跳过**（增量与跨度都不计入） |
| 2 | `auto_bucket_minutes(0)` 与 `_cutoff(0)` 口径不一致（可能算出"30 天窗口 + 5 分钟桶"= 8640 个点） | 两处各自 `max(1, int(days or 30))`，改一处忘另一处 | 抽 `_normalize_days()` **单一归一化入口**，窗口与桶大小共用 |
| 3 | 「吞吐增量」图里**两条线整条重合**，只能看见一条 | `r_queries` 与 `r_questions` **每个桶数值完全相同**（实测 8/8 桶相同），后画的绿线把先画的蓝线盖死 | 同图多条折线改为**虚线区分**，重合时也能看出是两条 |
| 4 | 「连接峰值」图混入了 `max_used_connections` | 它是**自启动以来的历史最大值**，不是区间峰值；134 dev 量级接近看不出来，生产库会把区间峰值压成贴底直线 | 拆成 `DELTA_LIFETIME_FIELDS`，只作 KPI 参照卡，**不进曲线** |
| 5 | KPI 卡上 0 值显示成 `-`（如"平均QPS 0"） | `{% if value %}` 把 `0` 当假值 | 改用 `{% if value is not None %}` |

> 问题 4 是**134 dev 跑不出来、靠语义推演发现**的 —— 这类"环境太小导致量级巧合"的问题，
> 必须在设计阶段按生产量级复核。

### 6.6 清理

- 一次性 Cookie 桥（`:9099`，仅 dev）用完即删：进程已 kill、脚本与日志已 `rm`、端口已关（残留检查全 0）
- 134 dev 上所有临时脚本已清理（`/tmp/p3_*.py` 等）

### 6.7 110 prod

**零改动**（本轮只在 134 dev 上操作，110 未部署、未重启、未建表）。

---

## 7. 遗留

- **慢查询接入巡检模块**（用上游已落库的 `mysql_slow_query_review_history` 覆盖历史时间段）
  —— **2026-10-30 11:41 产品负责人决定暂缓，未实施**。
  方案与局限见 §1.5 末尾的修正块（数据已在 110 prod，缺的是读取与呈现）；
  原本以为要改 MySQL 配置的判断，已被 110 prod 实测推翻
- 保留期目前是**硬删除**，没有做**聚合归档**（小时级汇总表）——
  超过 30 天的历史目前看不了，长期趋势要等归档能力
- `slow_queries` 计数器在 MySQL 重启后归零，做差时按负值跳过（已处理），
  但**重启点前后的增量会缺失一段**（无法从计数器恢复）
- **110 prod 的表体量**：1 分钟一档 × 19 个 instance ≈ **27,360 行/天**，
  30 天保留期 ≈ **82 万行**（`idx_inspect_metric_time` 走索引，删除与查询都吃得住，
  但上线前建议在 110 上复核一次表体量与慢查询）
- **采样中断会留缺口**：采集失败/MySQL 重启的那段时间没有采样点，
  增量会**偏小**（保守估计，不会虚高）—— 页面「增量口径说明」里已写明
- 钉钉 OA 线（commit `85d859e`）遗留 **7 个测试夹具 bug**（FK 约束），
  **另立提交**修，不混进本 Phase
