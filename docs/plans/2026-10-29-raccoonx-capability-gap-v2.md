# RaccoonX 能力差距盘点 v2 —— Archery「数据库巡检」还缺什么

日期：2026-10-29
类型：范围盘点 / 下一阶段输入（纯调研，无代码改动）
范围：`sql/extensions/sql_inspect/`（Archery 侧）↔ RaccoonX v26.10.27.1（134 dev `/opt/raccoonx/`）
前置：`docs/changelogs/2026-10-29_raccoonx-inspection-capability-inventory.md`（第一轮盘点，范围锁定「数据库巡检」大类）
关联：`docs/plans/2026-10-28-raccoonx-integration-plan.md`

---

## 0. 触发

产品负责人在 RaccoonX Web 界面肉眼比对后提出：Archery 侧缺 **服务器巡检 / AWR 报告分析 /
诊断历史 / 历史趋势分析** 四项。本文把「肉眼看到的」还原成「代码里到底是什么」，
并补上肉眼没看到但同样属于数据库巡检范畴的缺口。

---

## 1. 先说结论（一句话版）

| 用户点名的 4 项 | 真实性质 | 建议 |
|---|---|---|
| **历史趋势分析** | 真实缺口，且**数据骨架已在 Archery 库里**，但数据库指标完全拿不到 | **做**（P0） |
| **服务器巡检** | 是 **OS 层主机巡检**（SSH + CPU/内存/磁盘），不是数据库巡检 | **可选**（见 §4.3） |
| **AWR 报告分析** | **Oracle 专用**，MySQL 环境不适用 | **不做** |
| **诊断历史** | 是 **AI 智能诊断**的历史记录，属另一条能力线 | **暂不做** |

额外发现 2 个真实缺口（用户肉眼没点到，但同属"数据库巡检"核心）：
**巡检基线配置**、**巡检项自定义**。

---

## 2. Archery 侧现有能力（路 2 落地后的实测清单）

| 能力 | 状态 | 落点 |
|------|------|------|
| 单实例手动巡检 | ✅ | `tasks.py` → RaccoonX `POST /api/v1/inspect` |
| 批量体检（按资源组） | ✅ | `tasks.py::create_batch_tasks`（Redis 信号量并发闸门） |
| 定时巡检 | ✅ | `services/scheduler.py`（django-q2，**不用** RaccoonX scheduler） |
| Word 报告下载 | ✅ | `services/raccoonx_client.py::download_report_file` |
| 钉钉通知 | ✅ | `services/notify.py` |
| 缺索引建议（DDL） | ✅ | `services/index_advisor.py`（Archery 侧自算） |
| 健康分 | ✅ | `services/health_score.py`（自算，不用上游） |
| 巡检历史（记录视角） | ✅ | `ext_inspect_task` 表 + 任务列表页 |
| 失败原因展示 | ✅ | `InspectTask.error_message` |

---

## 3. 四项点名功能的代码级定性

### 3.1 历史趋势分析 —— 真实缺口 ✅

**RaccoonX 侧实现**
- 端点：`GET /api/trend?db_type=&host=&port=`（`modules/web/app.py:3751`）
- 数据源：`data/history.db` 的 `snapshots` 表
  字段：`instance_key / ts / report_time / risk_count / health_status /`
  `cpu_usage / mem_usage / disk_usage_max / connections / max_connections /`
  `max_used_connections / queries_total / cache_hit_ratio / connection_usage_pct /`
  `db_version / context_json`
  —— 字段设计本来就是给趋势图用的
- 写入方：`HistoryManager.save_snapshot()`（`modules/inspection/db_history.py:137`）

**🔴 实测关键发现：这条数据通道在 Archery 这条路上是断的**

| 检查 | 结果 |
|------|------|
| `history.db` → `snapshots` 行数 | **0** |
| `history.db` → `history_instances` 行数 | **0** |
| `GET /api/trend` 返回 | `{"ok": true, "trend": {}, "comparison": {}}` |
| `GET /api/history_instances` 返回 | `{"instances": [], "ok": true}` |

**根因**：`save_snapshot()` 的调用点只有
`modules/web/app.py:1700`（**交互式 Web 巡检**）、
`modules/inspection/analyzer.py:2842`（`analyze_context` 内部）、
`modules/entrypoints/main_oracle_full.py:3509`（Oracle CLI）。
而 Archery 走的是 `modules/inspection/run.py::run_mysql()` → `data.generate_report()`
→ **不经过上面任何一个调用点** → **API 模式触发的巡检根本不写快照**。

**结论**：即使 Archery 侧直接去调 `/api/trend`，拿到的也永远是空。
→ 趋势必须**在 Archery 侧自建数据通道**。

**Archery 侧现状**
- ✅ 已有骨架：`ext_inspect_task` 有 `health_score / risk_high / risk_medium / risk_low /
  risk_info / created_at / instance` → **健康分与风险数的趋势曲线，数据现成，零额外通道**
- 🔴 缺数据库层指标：实测 `InspectTask.raw_result` 里**一个指标都没有**

  `raw_result` 实测全文（task #25）：
  ```json
  {"ok": true, "host": "172.20.2.134",
   "result": {"host": "...:3306", "db_type": "mysql", "findings": [], "categories": [],
              "risk_level": "pass", "report_path": "...docx", "total_score": 100,
              "inspected_at": "...", "risk_breakdown": {...}, "duration_seconds": 3.0},
   "status": "completed", "db_type": "mysql", "task_id": "2f827571", "created_at": "..."}
  ```
  —— **没有 context**，所以 CPU / 内存 / 连接数 / QPS / 缓存命中率 / 慢查询数一个都拿不到。

**方案**：Archery 侧自采指标。直连目标实例查 `performance_schema` / `information_schema`，
抽 6~8 个指标写进新的历史表。**不依赖 RaccoonX，也不读 RaccoonX 的 SQLite**
（沿用既定决策：唯一数据通道原则 + 不碰上游文件）。

### 3.2 服务器巡检 —— 范围问题，不是"缺功能"

**RaccoonX 侧实现**
- 端点：`POST /api/server_inspect`（`app.py:5369`），入参是 **SSH 凭据**
  （`ssh_host / ssh_port / ssh_user / ssh_password / ssh_key_file / ssh_key_password`）
- 执行：`modules/server/inspect.py::run_server_inspection()`，通过 **SSH 登录 Linux 主机**
- 采集项：CPU 使用率 / 内存(含 swap) / 磁盘 / top 进程（`get_cpu_info` `get_memory_info`
  `get_disk_info` `get_top_processes`）
- 历史表：`server_inspection_history`（含 `health_score / cpu_usage / memory_usage /
  disk_usage_max / issues_json / result_json`）
- 阈值表：`server_thresholds`（`inspection.db`）

**实测**：134 上 `server_inspection_history` 表**根本不存在**（`no such table`）
→ 这个模块**从未在这台机器上跑过**，是纯新功能。

**边界判断**：这是**主机 OS 巡检**，不是数据库巡检。按"Archery 只做数据库巡检一大类"的
既定范围，它属于**范围外**。

**折中方案（推荐给"想做"的人）**：不做完整服务器巡检（不引入 SSH 凭据管理），
而是在数据库巡检里加 **MySQL 主机层健康**（CPU / 内存 / 磁盘 IO / 连接数水位），
用 SQL 从数据库视角取（`SHOW GLOBAL STATUS` + `sys` schema），**不需要 SSH**。

### 3.3 AWR 报告分析 —— 不适用 ❌

**代码级证据**：`oracle_check_awr`（`main_oracle_full.py:1194`）、
`oracle_check_awr_v19`（同文件 584 行）、`POST /api/awr/upload`（`app.py:6424`）
上传的是 **Oracle AWR HTML 报告**（截图里那个"上传 AWR 报告"页面），
产物落到 `data/awr_uploads/`。

→ **纯 Oracle 能力**。我们是 MySQL 8.0，**不适用，不做**。
MySQL 的对位能力是 `performance_schema` / `sys` 视图，**我们已经用它做了缺索引建议**。

### 3.4 诊断历史 —— 另一条能力线

- 端点：`/api/intelligence/history`（`modules/intelligence/views.py:88`）、
  `/api/intelligence/history/<id>`（GET / DELETE）
- 存储：`data/intelligence_diagnoses.db`（`modules/intelligence/diagnosis_store.py`）
- 前提：配了 AI backend —— `dbc_config.json` 的 `ai.online_enabled`，
  实测默认 `False`，我们**没配**
- 我们的缺索引建议是**规则自算**，不走 AI → 与「智能诊断中心」是两条线

→ **暂不做**。等明确要"AI 诊断"这条线时再立项。

---

## 4. 额外发现的两个真实缺口

### 4.1 巡检基线配置 —— P0，低成本

**证据**：Archery 侧拿到的 issue 里就有基线项（实测 task #25 的 finding）：

```
title = "基线: expire_logs_days"
col3  = "当前值=0, 期望值=7"
col4  = "binlog 保留天数应 >= 7 天"
```

说明 RaccoonX 的基线是**可配置**的：
- 表：`inspection.db` 的 `inspection_baseline`
- API：`GET/POST/PUT/DELETE /api/inspection/baselines[/<id>]`（`app.py:4825` 起）
- 还有 `/api/inspection/baselines/init`、`/reset`

**Archery 侧现状**：直接用 RaccoonX 的默认基线，**DBA 想改期望值必须切到 RaccoonX UI**。

**为什么重要**：期望值不贴合业务 → DBA 被误报骚扰 → 重演 8/19 的"不信"。
（参见 `docs/changelogs/2026-08-19_110prod-soar-install.md`）

**方案**：Archery 侧加一个"基线配置"页，代理读写 `/api/inspection/baselines`
（该端点在无鉴权面内，走回环安全）。**成本低，纯代理 + 表单**。

### 4.2 巡检项自定义 —— P1

RaccoonX 有完整的模板/章节/查询项配置：
`/api/inspection/templates|chapters|queries` + `chapters/reorder` + `templates/import|export`。

**Archery 侧现状**：巡检项完全由 RaccoonX 决定，DBA 想增删巡检项要去 RaccoonX UI。

**方案（可选）**：Archery 侧提供一个"巡检项"只读视图 + 勾选启用/停用
（写回 `inspection_query.enabled`）。全量模板编辑不建议做（复杂度高、收益低）。

---

## 5. 建议排期

| 优先级 | 项 | 成本 | 价值 | 依赖 |
|---|---|---|---|---|
| **P0** | 巡检基线配置（代理 `/api/inspection/baselines`） | 低 | 高（消除误报） | 无 |
| **P0** | 历史趋势分析（健康分 / 风险数曲线） | 低 | 高（数据现成） | 无 |
| **P1** | 数据库指标采集 + 指标趋势（CPU/内存/连接数/QPS/缓存命中率/慢查询） | 中 | 高（趋势的含金量） | 无（直连目标实例） |
| **P1** | 巡检项勾选启停 | 中 | 中 | 无 |
| **P2** | MySQL 主机层健康（数据库视角，不走 SSH） | 中 | 中 | 无 |
| **—** | AWR 报告分析 | — | — | Oracle 专用，不适用 |
| **—** | 诊断历史 | — | — | AI 线，未立项 |
| **—** | 完整服务器巡检（SSH） | 高 | 中 | 超范围 + 要管 SSH 凭据 |

---

## 6. 附：RaccoonX 42 个菜单的粗分类

> 分类依据：菜单 code + 已实测端点。未逐一实测的按名称判断。

**属"数据库巡检"范畴**
- 已有：数据库巡检 / 定时巡检 / 报告 / 数据库巡检历史 / 工作流编排 / 工作流任务
  （后两项我们走 Archery 工单流，更合规）
- 缺口：历史趋势分析 / 巡检基线配置 / 巡检项自定义 / 服务器巡检 / 服务器巡检历史

**不适用（异构数据库 / 云生态）**
- AWR 报告分析（Oracle）/ 达梦离线存储检查（DM）/ BIC-AQ 知识库（阿里云）

**另一条能力线（未立项）**
- 智能诊断中心 / 诊断历史（AI）/ 情报中心 / 自治 / 文档知识库

**运维工具箱（范围外）**
- SQL 编辑器 / 远程 Shell / 慢查询监控 / 连接监控 / 屏幕监控 / 插件市场 /
  灾备 / 数据管理 / 国产化 / 同构 / 架构师 / 运行日志 / 巡检向导 / 数据源管理 /
  SQL 审核 / 关于

---

## 7. 未决事项（等产品负责人拍板）

1. 本轮做哪几项？（建议 P0 两项先做）
2. "服务器巡检"要不要突破既定范围做完整版（含 SSH 凭据管理）？
3. 是否开"AI 智能诊断"这条线？
