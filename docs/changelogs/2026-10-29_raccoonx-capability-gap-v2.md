# RaccoonX 能力差距盘点 v2

日期：2026-10-29
类型：文档 / 范围盘点（纯调研，无代码改动）
范围：`docs/plans/2026-10-29-raccoonx-capability-gap-v2.md`

## 触发

产品负责人在 RaccoonX Web 界面肉眼比对后提出：Archery 侧缺
「服务器巡检 / AWR 报告分析 / 诊断历史 / 历史趋势分析」四项，要求盘点差距。

## 产出

`docs/plans/2026-10-29-raccoonx-capability-gap-v2.md` —— 把"肉眼看到的"还原成
"代码里到底是什么"，并补上肉眼没看到、但同属数据库巡检范畴的缺口。

## 四项定性结论

| 点名项 | 代码级定性 | 结论 |
|---|---|---|
| 历史趋势分析 | `GET /api/trend` 的数据源 `history.db/snapshots` **0 行** | 真实缺口 |
| 服务器巡检 | SSH 登录 Linux 采 CPU/内存/磁盘，存 `server_inspection_history` | OS 层，超出"数据库巡检"范围 |
| AWR 报告分析 | `oracle_check_awr` / `oracle_check_awr_v19` / 上传 Oracle AWR HTML | Oracle 专用，不适用 |
| 诊断历史 | `/api/intelligence/history` → `intelligence_diagnoses.db`，需配 AI backend | 另一条能力线，未立项 |

## 最硬的一条实测发现

**RaccoonX 的趋势通道在 Archery 这条路上是断的**：

- `save_snapshot()` 的调用点只有交互式 Web 巡检（`app.py:1700`）、
  `analyzer.py:2842`（`analyze_context` 内部）、Oracle CLI
- Archery 走 `run.py::run_mysql()` → `generate_report()` → **不经过任何调用点**
  → **API 模式触发的巡检不写快照**
- 实测：`snapshots` 0 行、`history_instances` 0 行、
  `/api/trend` 返回 `{"trend": {}}`、`/api/history_instances` 返回 `{"instances": []}`
- 且 Archery 侧 `InspectTask.raw_result` 里**一个数据库指标都没有**
  （RaccoonX `/api/v1/inspect` 不返回 context）

→ 结论：趋势**必须在 Archery 侧自建数据通道**，不能依赖 RaccoonX。

## 额外发现两个真实缺口

1. **巡检基线配置**（P0，低成本）：issue 里就有基线项
   （`基线: expire_logs_days / 当前值=0, 期望值=7`），
   RaccoonX 侧可配（`inspection_baseline` 表 + `/api/inspection/baselines` CRUD），
   Archery 侧未暴露 → DBA 改期望值必须切到 RaccoonX UI → 误报骚扰风险
2. **巡检项自定义**（P1）：`/api/inspection/templates|chapters|queries` 全套 CRUD，
   Archery 侧未暴露

## 建议排期

P0 巡检基线配置 + 历史趋势分析（健康分/风险数，数据现成）；
P1 数据库指标采集 + 巡检项勾选启停；
P2 MySQL 主机层健康（数据库视角，不走 SSH）；
不做 AWR（Oracle 专用）、暂不做诊断历史（AI 线）。

## 影响范围

- 无代码改动，110 prod 零改动
- 未决事项：做哪几项 / 服务器巡检是否突破范围 / 是否开 AI 线 —— 等产品负责人拍板
