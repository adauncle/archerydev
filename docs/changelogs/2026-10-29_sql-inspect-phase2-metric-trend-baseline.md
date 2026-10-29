# Phase 2：数据库巡检能力补齐（指标采集 / 趋势分析 / 基线配置 / 巡检项）

日期：2026-10-29
类型：功能（新功能，非缺陷修复）
范围：`sql/extensions/sql_inspect/`（扩展内，不改上游文件）
关联：能力盘点 `docs/plans/2026-10-29-raccoonx-capability-gap-v2.md`
前序：Phase 1 `42857c8` / `7b563c6`；Phase 1.5 `673041a` / `1e40d9b`

---

## 1. 产品负责人拍板

| 决策 | 内容 |
|------|------|
| 范围 | **P0 + P1 + P2 全做**（基线配置、趋势分析、数据库指标采集、巡检项启停、主机健康） |
| 服务器巡检 | **不做完整版**（不引入 SSH 凭据管理），只做「数据库视角」 |
| AI 线 | **暂不开**，缺索引建议维持规则自算 |

---

## 2. 动手前必须先查实的 8 个未知点（全部实测，非推断）

| # | 待查 | 实测结论 |
|---|------|---------|
| 1 | `sys` schema 视图能否拿主机层指标 | ❌ **拿不到 OS 的 CPU/内存/磁盘**。`sys.host_summary` 字段实测为 `host, statements, statement_latency, statement_avg_latency, table_scans, file_ios, file_io_latency, current_connections, total_connections, unique_users, current_memory, total_memory_allocated` —— 是**数据库视角**摘要 |
| 2 | `information_schema.GLOBAL_STATUS` | ❌ **不存在**（1109 Unknown table）。正确写法是 `SHOW GLOBAL STATUS` / `SHOW GLOBAL VARIABLES` |
| 3 | `sys.host_summary_by_disk_io` / `host_summary_by_memory` / `schema_table_io_waits` | ❌ MySQL 8.0.22 上**不存在**（1146）→ 必须**逐项降级**，不能假定存在 |
| 4 | `baselines` 写操作是否要 admin | ✅ **不需要**（`api_update_baseline` 无 session 校验）→ 可直接代理 |
| 5 | `queries` 写操作是否要 admin | ⚠️ **需要**（无 session → 403「只有管理员才能执行此操作」；带 admin session → 200） |
| 6 | 巡检项 `enabled` 对 API 模式是否生效 | ✅ **生效**。`engine.py:758` `WHERE ch.template_id = ? AND q.enabled = 1` → API 模式同样从 `inspection_query` 表取 SQL |
| 7 | RaccoonX 趋势通道是否可用 | ❌ **断的**。`snapshots` 0 行、`history_instances` 0 行、`/api/trend` 返回空。原因：`save_snapshot()` 只挂在交互式 Web 巡检路径（`app.py:1700`），API 模式走 `run.py::run_mysql()` → `generate_report()`，**不经过该调用点** |
| 8 | Archery 侧 `raw_result` 里有没有指标 | ❌ **一个都没有**。实测全文只有 `task_id/status/ok/host/db_type/created_at/result{host,db_type,findings:[],categories:[],risk_level,report_path,total_score,inspected_at,risk_breakdown,duration_seconds}` —— RaccoonX 的 `/api/v1/inspect` **不返回 context** |

---

## 3. 架构决策

### 决策 1：趋势数据通道**自建**，不接 RaccoonX

**依据**：实测 #7 + #8 —— RaccoonX 的趋势表对我们这条路恒空，且 API 返回里没有任何指标。

| 指标维度 | 数据来源 | 通道 |
|---------|---------|------|
| 健康分 / 风险数趋势 | `ext_inspect_task`（已有 `health_score` / `risk_*` / `created_at` / `instance`） | **零新增通道**，直接聚合 |
| 数据库运行指标趋势 | **Archery 侧新采** → `ext_inspect_metric`（新表） | 直连目标实例 |

**不读 RaccoonX 的 SQLite** —— 沿用既定决策（唯一数据通道原则 + 不碰上游文件）。

### 决策 2：指标采集走 `SHOW GLOBAL STATUS` + `sys.*`，**逐项降级**

**依据**：实测 #1/#2/#3。

- 全局状态 → `SHOW GLOBAL STATUS`（5.7 / 8.0 通吃）
- 全局变量 → `SHOW GLOBAL VARIABLES`
- 主机视角摘要 → `sys.host_summary`（可选，8.0 有；不存在则跳过）
- 锁等待 → `sys.schema_table_lock_waits` / `sys.innodb_lock_waits`（可选）
- 库表空间 → `information_schema.TABLES`（可用）
- 每项**独立 try**，失败只记 `errors`，**绝不阻断巡检**（沿用 `index_advisor` 的既有纪律）

### 决策 3：⚠️ P2 如实命名为「MySQL 资源水位（数据库视角）」

**这是对第 1 轮问卷承诺的修正，必须写清楚**：

第 1 轮我承诺的是「CPU / 内存 / 磁盘 IO / 连接数水位」，实测后必须修正：

| 原承诺 | 实测可行性 | 实际交付 |
|-------|-----------|---------|
| OS CPU 使用率 | ❌ 数据库视角拿不到 | **无**。替代：`sys.host_summary.statement_avg_latency` + `performance_schema` 语句耗时（数据库消耗 CPU 的代理指标） |
| OS 内存总量/使用率 | ❌ 拿不到 | **替代**：`sys.host_summary.current_memory` / `total_memory_allocated` + `innodb_buffer_pool_size` → 缓冲池占用率 |
| OS 磁盘使用率 | ❌ 拿不到 | **替代**：`sys.host_summary.file_ios` / `file_io_latency` → 数据库 IO 次数与延迟 |
| 连接数水位 | ✅ | `Threads_connected` / `Threads_running` / `Max_used_connections` / `Max_connections` → 使用率 |
| 数据库 IO | ✅ | `file_ios` / `file_io_latency` |
| 语句延迟 / 全扫 | ✅ | `statement_avg_latency` / `table_scans` |
| 库表空间 | ✅ | `information_schema.TABLES` |
| 锁等待 | ✅ | `sys.schema_table_lock_waits` / `sys.innodb_lock_waits` |
| 慢查询 / QPS | ✅ | `Slow_queries` / `Questions` / `Queries` |

→ UI 上叫「**MySQL 资源水位**」，**不叫「服务器健康」**，避免误导 DBA 以为看到了 OS 层数据。
→ 想要真正的 OS 层数据只能走 SSH（已否决）。

### 决策 4：基线配置 —— **纯代理**，Archery 侧不建表

- 读：`GET /api/inspection/baselines` → `{"data": [...]}`（267 条，客户端按 `db_type` 过滤）
- 写：`PUT /api/inspection/baselines/<id>` → **无需 admin**（实测）
- 只读展示 + 允许改 `expected_value` / `expected_value_min` / `expected_value_max` / `risk_level` / `description_zh`
- **不代理新增/删除**（`UNIQUE(db_type, param_name)` + 267 条预置基线，删了上游默认巡检会缺项）

### 决策 5：巡检项启停 —— 需要 RaccoonX admin 凭据

- 读：`GET /api/inspection/templates` → `GET /api/inspection/templates/<tid>/chapters` → `GET /api/inspection/chapters/<cid>/queries`
- 写：`PUT /api/inspection/queries/<qid>` → **需 admin session**
- 凭据来源优先级：`env`（`CUSTOM_SQL_INSPECT_RX_ADMIN_USER` / `..._PASSWORD`）
  → 文件（`CUSTOM_SQL_INSPECT_RX_ADMIN_PWD_FILE`）
  → **都没有则该功能只读**（页面提示"未配置 RaccoonX 管理员凭据，只能查看不能修改"），**不报错崩页**
- session 内存缓存（带 TTL 1800s），**只在需要写时才登录**；遇 403 清缓存重登
- 凭据**不落 git**、**不进日志**

**134 dev 实际落地形态**（与上面优先级一致，只是路径不同）：

| 项 | 值 |
|----|-----|
| 口令源文件 | `/root/raccoonx_admin_pwd.txt`（root，600） |
| 复制给服务用户 | `/opt/archery/prod/.raccoonx_admin_pwd`（`archery:archery`，600） |
| `.env` 里只写路径 | `CUSTOM_SQL_INSPECT_RX_ADMIN_PWD_FILE=/opt/archery/prod/.raccoonx_admin_pwd` |

⚠️ **必须复制一份**：Archery 服务以 `archery` 用户运行，读不到 `/root/` 下 0600 root 的文件。
⚠️ **`.env` 里绝不写明文口令**（脚本 `scripts/_p2_creds_134.sh` 第 3 步有断言校验）。

### 决策 6：图表用 **pyecharts 2.0.4**（项目既有依赖）

`common/templates/dashboard.html` 已在用 `{{ chart.line1|safe }}` 的嵌入 HTML 模式 → 沿用，不引入新库。
离线可用：`common/static/echarts/echarts.min.js`（780KB）+ `CurrentConfig.ONLINE_HOST = "/static/echarts/"`（在 `archery/settings.py` 全局设置）。

### 决策 7：定时指标采集走 **django-q2**（不用 RaccoonX scheduler）

- 队列名 `sql_inspect_metrics`，cron 默认 `*/10 * * * *`（`CUSTOM_SQL_INSPECT_METRICS_CRON` 可改）
- 管理命令 `python manage.py sync_inspect_metrics_schedule [--status] [--disable]`
- 采集范围：**已纳入巡检管理的实例**（有 `InspectTask` 或被启用的定时巡检引用）—— 不扫全库实例，避免对未纳管实例产生无谓负载
- ⚠️ `Schedule.cluster` 必须写**各环境自己的 cluster 名**（`django_q.conf.Conf.CLUSTER_NAME`）：写死 → 两边都不跑；留空 → 两边都跑。134 dev 是 `134dev`，110 prod 是 `110prod`
- ⚠️ `django-q2` 的 `args` 必须是 tuple 字面量 `"(2,)"`；`schedule_type` 是单字符 `'C'`；**`croniter` 必须装**（可选依赖，缺了进程能起但一建 cron 就 `ImportError`），装完**必须重启 gunicorn + qcluster**（`django_q/conf.py` 是 import 期求值）

### 决策 8：全仓 `save(update_fields=...)` → `queryset.update()`

批量回填/更新走 `queryset.update()`，避免逐行 `save()` 触发 `pre_save` / `post_save` signal。

---

## 4. 数据模型

### 新表 `ext_inspect_metric`

| 字段 | 类型 | 说明 |
|------|------|------|
| `instance` | FK(sql.Instance) | 实例 |
| `task` | FK(InspectTask, null) | 巡检时采集则挂任务；独立采集为空 |
| `collected_at` | DateTime | 采集时刻 |
| `threads_connected` / `threads_running` / `max_used_connections` / `max_connections` | Integer(null) | 连接数 |
| `connection_usage_pct` | Float(null) | 连接使用率 |
| `uptime_seconds` | BigInteger(null) | 实例运行时长 |
| `questions` / `queries` / `slow_queries` | BigInteger(null) | 累计计数 |
| `table_locks_waited` | BigInteger(null) | 表锁等待 |
| `statements` | BigInteger(null) | 累计语句数 |
| `statement_avg_latency` | Float(null) | 语句平均延迟（秒） |
| `table_scans` | BigInteger(null) | 表扫描次数 |
| `file_ios` | BigInteger(null) | 文件 IO 次数 |
| `file_io_latency` | Float(null) | 文件 IO 延迟（秒） |
| `memory_current_bytes` / `memory_total_allocated` | BigInteger(null) | MySQL 进程内存 |
| `buffer_pool_size` | BigInteger(null) | 缓冲池配置值 |
| `buffer_pool_used_pct` | Float(null) | 缓冲池占用率 |
| `db_size_mb` | Float(null) | 库总大小 |
| `table_count` | Integer(null) | 表数量 |
| `lock_waits` / `innodb_lock_waits` | Integer(null) | 锁等待数 |
| `errors` | JSONField(list) | 采集失败的项（**降级留痕**） |
| `extra` | JSONField(dict) | 原始快照 |

**不加唯一约束**（沿用 DBA-bug 51 教训；同一实例同一时刻多次采集是合法场景）。

模型注释里**明确写了"不含 OS 层 CPU/内存/磁盘"**，防止后人误以为这是主机监控。

---

## 5. 交付物清单

**新增（12 个）**
- `services/metrics_collector.py` —— 指标采集器（逐项降级）
- `services/trend.py` —— 趋势聚合（分数趋势 + 指标趋势 + 实例概览）
- `services/charts.py` —— pyecharts 出图（健康分 Line / 风险堆叠 Bar / 5 组指标 Line）
- `services/rx_admin.py` —— RaccoonX admin 会话管理
- `services/baseline_client.py` —— 基线代理（`MUTABLE_FIELDS` 白名单）
- `services/query_config_client.py` —— 巡检项代理
- `templates/sql_inspect/trend.html` —— 趋势分析页
- `templates/sql_inspect/baseline_list.html` —— 基线配置页
- `templates/sql_inspect/query_config.html` —— 巡检项配置页
- `migrations/0003_phase2_metric.py`
- `management/commands/sync_inspect_metrics_schedule.py`
- `tests/test_sql_inspect_phase2.py`（38 项）

**修改（8 个）**
- `models.py` —— 加 `InspectMetric`
- `views.py` —— 加 8 个视图（页面 3 + API 5）
- `urls.py` —— 加 8 条路由
- `tasks.py` —— 巡检后自动采一次指标 + `collect_all_metrics()`
- `services/scheduler.py` —— 加 `sync_metrics_schedule()` / `describe_metrics_schedule()`
- `common/templates/base.html` —— 菜单加「巡检趋势 / 巡检基线 / 巡检项配置」
- `archery/settings.py` —— 加 `CUSTOM_SQL_INSPECT_RX_ADMIN_USER/PASSWORD/PWD_FILE`、`CUSTOM_SQL_INSPECT_METRICS_CRON`，全局 `CurrentConfig.ONLINE_HOST`
- `requirements.txt` —— **无新增**（pyecharts 2.0.4 已有）

**验证资产（保留在仓库）**
- `scripts/_e2e_p2_134.py` —— 端到端真跑（39 项断言）
- `scripts/_p2_deploy_134.sh` —— 迁移 + 注册 + 重启
- `scripts/_p2_creds_134.sh` —— 管理员凭据配置
- `scripts/_p2_check_query_state.sh` —— 无残留核对
- `scripts/_p2_cleanup_134.sh` —— 验收后清理

---

## 6. 134 dev 真跑证据

环境：134 dev / Archery `gunicorn:9003` / django-q2 / MySQL 8.0.22 / RaccoonX `5003`。

| 层级 | 结果 |
|------|------|
| Phase 2 单测 | **38/38 passed** |
| `sql_inspect` 全量回归 | **238 passed, 77 deselected**（8 个测试文件） |
| 端到端真跑 E2E | **39/39 全绿**（`scripts/_e2e_p2_134.py`） |
| 迁移 | `makemigrations --check` → No changes detected；`migrate sql_inspect` → `0003_phase2_metric` applied，`ext_inspect_metric` 29 列建好 |
| 定时采集注册 | `sql_inspect_metrics` 注册成功，cron `*/10 * * * *`，cluster = 本环境名 |
| 浏览器验收 | 三个页面全部通过（详见下） |

### 6.1 E2E 真跑实测到的真实数值

- 真实跑一次巡检 → 巡检结束后**自动落一次指标**（metric 挂 `task_id=34`）
- 实测采集值：连接数 `5` / 上限 `3000` / 使用率 `0.47%` / 语句延迟 `0.000444s` / `file_ios 135796` / 库 `448.38MB` / `140` 张表 / `errors` 空
- 手动采集独立落库一条
- 趋势聚合：**15 个分数点 + 16 个指标点**
- 5 组指标图全部出图，且 JS 资源走本地 `/static/echarts/`（离线可用）
- **基线真改 `999999` 再改回 `1`（恢复原状）**
- **巡检项真停用再启用（恢复原状）**
- 定时采集真跑：`{'total': 2, 'ok': 2, 'fail': 0}`
- 无残留校验通过

### 6.2 浏览器验收（真实 session + 一次性 Cookie 桥）

| 页面 | 验证点 | 结果 |
|------|--------|------|
| 巡检趋势 | 菜单三项都在；`?instance=1&days=30` 出「健康分趋势」图（Y 轴 0-100）；巡检记录数 15 / 水位采集次数 18 / 最近健康分 72 / 最近风险 3:1；5 个指标组标题与图例齐全；口径说明完整 | ✅ |
| 巡检基线 | 标题说明 + 筛选条 + 13 条 mysql 基线 + 可编辑期望值输入框 + 风险级别下拉 + 保存按钮 | ✅ |
| 巡检项配置 | 左侧「MySQL 默认巡检模板 69 项 / 21 章」→ **点模板出 21 章**（`GET /api/query_chapters/` 200）→ **点章节出 4 个巡检项带 SQL**（`GET /api/query_items/` 200）→ **点开关真 POST**（`POST /api/query_toggle/` 200，开关由蓝变灰）→ **改回原状**（开关恢复蓝色） | ✅ |

数据层无残留核对（`scripts/_p2_check_query_state.sh`）：

```
1|my_version|1   2|uptime|1   3|datadir|1   4|server_uuid|1   （其余同名项也全为 1）
全库 enabled=0 的巡检项数量 = 0
inspection_baseline: innodb_flush_log_at_trx_commit=1, sync_binlog=1  （已复原）
```

---

## 7. 真跑抓出并修掉的 8 个 bug

> 这一节是本 changelog 的核心 —— **代码写完 ≠ 功能跑通**。下面 8 个全部是 134 dev 真跑/浏览器验收阶段才暴露的，单测全绿时一个都看不出来。

### Bug 1 · `TitleOpts(pos=...)` 参数不存在

- **症状**：趋势页出图时 `TypeError: __init__() got an unexpected keyword argument 'pos'`
- **根因**：pyecharts 2.0.4 的 `TitleOpts` 没有 `pos` 参数（新版才有）
- **修法**：去掉 `pos`，位置改用 `GridOpts` 控制
- **验证**：5 组指标图全部出图

### Bug 2 · Django `{% if %}` 不支持带参数过滤器 → 模板 500

- **症状**：趋势页 `KeyError` → HTTP 500
- **根因**：模板里写 `{% if charts.groups|get_item:group %}` —— Django 模板的 `{% if %}` 里**不能带参数的过滤器**
- **修法**：在 view 里把分组预合并成 `metric_groups` 列表，模板只做遍历
- **验证**：趋势页 200，5 组指标图正常

### Bug 3 · `Decimal` 不能 JSON 序列化 → 巡检成功但一条指标都没落

- **症状**：**巡检显示成功，但 `ext_inspect_metric` 一条都没有**。根因被采集器的 `try` 吞掉，只在 `errors` 里留痕 → 表面看不出错
- **根因**：`sys.host_summary` 的 `statements` / `table_scans` / `file_ios` 是 `Decimal`，`json.dumps` 抛 `TypeError: Object of type Decimal is not JSON serializable`
- **修法**：① 加 `_jsonable()` 把 `Decimal → float`；② 落库失败改 `logger.exception` 记全栈；③ `save_metrics` 返回 `None` 不抛，绝不阻断巡检
- **验证**：E2E 实测 `file_ios 135796` 等数值全部落库，`errors` 空

### Bug 4 · `SHOW GLOBAL STATUS` 变量名是**驼峰**不是全大写

- **症状**：连接数恒为空 → 使用率算不出来；所有 `SHOW GLOBAL STATUS` 取值全部落空
- **根因**：MySQL 的变量名是 `Threads_connected` / `Max_used_connections` / `Uptime`（**首字母大写、其余小写**）。只有 `performance_schema.global_status` 才是全大写列名 —— 两者混了
- **修法**：`_rows_to_kv()` 把 key **统一小写**后再匹配
- **验证**：连接数 5 / 上限 3000 / 使用率 0.47%

### Bug 5 · `sys.host_summary` 延迟/内存列是**带单位的字符串**

- **症状**：`ValueError: could not convert string to float: '439.87 us'` → 延迟和内存类指标全丢
- **根因**：`statement_avg_latency='439.87 us'`、`file_io_latency='56.77 s'`、`current_memory='2.38 GiB'` 是**带单位字符串**，不是数字
- **修法**：加 `_to_seconds()` / `_to_bytes()` 做单位换算（us/ms/s × B/KiB/MiB/GiB）
- **验证**：语句延迟 `0.000444s` 正常落库

### Bug 6 · `buffer_pool_used_pct` 口径取错

- **症状**：缓冲池占用率算出来是个荒谬值
- **根因**：分母用了 `total_memory_allocated` —— 那是**整个 MySQL 进程**内存，不是缓冲池
- **修法**：改用 `Innodb_buffer_pool_bytes_data / innodb_buffer_pool_size`
- **验证**：内存指标组出图正常

### Bug 7 · `METRIC_FIELDS` 漏 5 个模型字段

- **症状**：模型有列，趋势页不画
- **根因**：`METRIC_FIELDS` 手写漏了 `max_connections` / `uptime_seconds` / `questions` / `queries` / `memory_total_allocated`
- **修法**：补齐
- **验证**：5 组指标图齐全

### Bug 8 · 窄视口下表格被 `overflow:hidden` 裁掉，「启用」列不可达

- **症状**：**浏览器验收时发现** —— 巡检项配置页的「启用」开关列完全被裁掉，开关点不到
- **根因**：`.sqlins-card { overflow: hidden }` + `table { width: 100% }` 但 `th` 是 `white-space: nowrap`、SQL 列 `max-width` 在表格布局里只是提示不是硬约束 → 表格最小宽度超出卡片宽度 → 被 `overflow:hidden` 直接裁断（不是滚动，是**裁掉**）
- **修法**：表格外包一层 `.sqlins-tbl-wrap { overflow-x: auto; overflow-y: hidden; }`。基线页（6 列表格，最右「操作/保存」列）**同病**，一并修
- **验证**：横向滚动实测 `actualDeltaX: 295 / 419`（到末尾），「启用」列与「保存」按钮均可达；开关真 POST 200 并复原；数据层 `enabled=0` 计数为 0

---

## 8. 遗留

- `sys.host_summary_by_disk_io` 等视图在 5.7/8.0 差异大 → 一律逐项降级
- 110 prod 是 MySQL 5.7.44，`sys` schema 与 8.0 不同 → 采集器已按"不存在就跳过"设计
- OS 层主机健康（真 CPU/内存/磁盘）**永久不在范围内**（除非将来单独立项 SSH）
- 110 prod **本轮零改动**；发版待产品负责人明确点头
