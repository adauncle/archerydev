# RaccoonX 巡检能力盘点 · 「数据库巡检」大类补齐清单 + 鉴权分层实测

- 日期：2026-10-29
- 范围：调研（只读探查，无业务代码改动）
- 决策人：产品负责人（拍板：Archery 只做「数据库巡检」这一大类）
- 执行：mavis

## 背景

产品负责人给出 RaccoonX 的完整功能清单（一、数据库巡检 / 二、实时监控+智能基线+拓扑 / 四、SQL 治理审批审计），
问「Archery 对接了哪些」，并拍板：**Archery 只考虑完善「一、数据库巡检」这一大类就够了**。

上一轮（对照回复）里，我把不少能力标成"未接"，但没区分两种"未接"：

- **做不了**（RaccoonX 没 API / 是它 Web UI 内部能力）
- **有现成 API 但 Phase 1 没调** ← 这一轮才查清，性质完全不同，成本低得多

## 实测：RaccoonX 巡检类端点全清单

源码位置 `134:/opt/raccoonx/modules/web/app.py`（`/api/*` 直挂）与 `modules/web/api.py`（`/api/v1/*` 蓝图）。

| 能力 | 端点 | 实测 | Phase 1 状态 |
|---|---|---|---|
| 巡检基线规则库 | `/api/inspection/baselines` (GET/POST) + `/<bid>` (GET/PUT/DELETE) + `/init` + `/reset` | 200 / **129 KB** | 未接 |
| 巡检模板 | `/api/inspection/templates` (GET/POST) + `/<tid>` (GET/PUT/DELETE) | 200 / 6.4 KB | 未接 |
| 阈值配置 | `/api/server_thresholds` (GET/POST) | 200 / 4.5 KB | 未接 |
| 检查项(查询)CRUD | `/api/inspection/chapters/<cid>/queries` (GET/POST) + `/api/inspection/queries/<qid>` (GET/PUT/DELETE) | 路由存在 | 未接 |
| 章节拖拽排序 | `/api/inspection/chapters/reorder` (POST) | 路由存在 | 未接 |
| **调度器（定时巡检）** | `/api/scheduler/jobs` (GET/POST) + `/<job_id>` (PUT/DELETE) + `/toggle` + `/run` + `/cancel` + `/api/scheduler/reload` | 200（当前 0 个 job） | 未接 |
| 巡检历史 | `/api/server_inspect_history` + `/api/history_instances` | 200 | 未接 |
| 趋势数据 | `/api/trend` | 200（当前数据少） | 未接 |
| 通知配置 | `/api/notifier/config` + `test-email` + `test-webhook` | 200 | 未接 |
| **报告下载** | `/api/download/<task_id>` + `/api/download_pdf/<task_id>` + `/api/report_detail/<filename>` | 路由存在 | 未接（Phase 1 只存了文件名） |
| 巡检触发 | `/api/v1/inspect` + `/api/v1/inspect/<task_id>` | 200 | ✅ **已接** |
| 报告列表 | `/api/reports` | 200 / 50 KB | ✅ **已接** |
| 体检 | `/api/v1/health` | 200 | ✅ **已接**（体检命令用） |

**关键修正**：定时巡检**不需要 Archery 自己搭调度器** —— RaccoonX 自带 scheduler，Phase 2 设计稿里
"用 django-q2 自己排" 的方案可以改为"调 RaccoonX scheduler API"，少一套调度状态机、少一份漂移风险。

**章节列表没有 GET 端点** —— 只有 `/api/inspection/chapters/<int:cid>` 单条 GET；
章节列表应从 `/api/inspection/templates/<tid>` 侧拿（模板含章节）。

## ⚠️ 安全实测：RaccoonX 存在鉴权分层（app.py 那批端点完全无鉴权）

### 实验设计（A/B/C 三组对照）

```
A 组: /api/v1/*   → 正确 key / 错误 key / 无 key
B 组: /api/*      → 正确 key / 错误 key / 无 key
```

### 结果（134 dev 实测）

| 端点 | 正确 key | 错误 key | 无 key |
|---|---|---|---|
| `/api/v1/health` | 200 | 200 | 200 |
| `/api/v1/inspects` | 200 | **500** | **500** |
| `/api/inspection/baselines` | 200 | **200** | **200** |
| `/api/inspection/templates` | 200 | 200 | 200 |
| `/api/server_thresholds` | 200 | 200 | 200 |
| `/api/scheduler/jobs` | 200 | 200 | 200 |
| `/api/reports` | 200 | 200 | 200 |
| `/api/trend` | 200 | 200 | 200 |
| `/api/notifier/config` | 200 | 200 | 200 |
| `/api/history_instances` | 200 | 200 | 200 |

### 结论

1. **`/api/v1/*`（Archery 现在用的那批）有 `X-API-Key` 校验** —— 错误 key 被拦下（返回 500 而非 401，
   说明 RaccoonX 鉴权失败分支的响应构造有 bug，但**确实拦住了**）。
2. **`/api/*`（app.py 直挂的大批）完全无鉴权** —— 正确 key / 错误 key / 无 key 结果完全一致。
   这批里包含：**完整巡检规则库（129 KB）、巡检模板、阈值、调度器 job 列表、通知配置、报告列表、历史实例**。
3. **API Key 存放在数据库 `SysConfig('raccoonx_api_key')`（51 字符，已配置）**，**不在 `.env` 里** ——
   `.env` 里只有 `CUSTOM_SQL_INSPECT_ENABLED=True` 和 `RACCOONX_API_URL=http://127.0.0.1:5003`。
   取 key 必须读 DB（`common/config.py::SysConfig`），读 `.env` 拿不到。

### 部署红线升级（有实测证据了）

设计文档早就写了"只监听回环 / 不反代 / 不绑公网"，当时是**推断**（因为 `/api/reports` 无鉴权）。
现在有了**系统证据**：无鉴权面比预想大得多 —— 不只是报告列表，是**规则库 + 调度器 + 通知配置**。

→ **`iptables` 回环限制是当前唯一防线。** 一旦有人把 5003 反代出去或绑公网 IP，
   等于公开完整巡检规则库与调度器。任何后续部署改动都必须复核这条。

→ 另记：`/api/pro/datasources*` 系列能读写数据源配置（含加密连接串），属**巡检范围外**，
   本次未接、也不接。**它同样在无鉴权面上** —— 这是"绝对不要反代"的另一条硬理由。

## 产出：给「数据库巡检」这一大类的补齐清单

### A. 已在 Phase 1 完成（134 dev 已验证）
- 触发巡检 / 轮询 / 取报告 / 归一化 / 落库 / 详情页 / 一键复制 / 重跑 / 取消 / 轮询刷新
- **索引建议自算**（RaccoonX 在 MySQL 8.0 给不出，Archery 侧补位）
- 健康分自算（高×8 + 中×3 + 低×1）
- 假阳性过滤 + 排除原因落库
- 实例权限隔离（复用上游资源组）
- 巡检链路体检命令

### B. 「数据库巡检」这一大类里还没做的（按价值排序）

| # | 能力 | 实现路径 | 价值 | 工作量 |
|---|---|---|---|---|
| B1 | **定时巡检** | 调 RaccoonX `/api/scheduler/jobs` CRUD | 高（19 个实例不可能手点） | 中 |
| B2 | **按分组批量体检** | Archery 侧循环调 `/api/v1/inspect` | 高（同上） | 小 |
| B3 | **Word/PDF 报告下载** | 调 `/api/download/<task_id>` + `/api/download_pdf/<task_id>` | 高（月度汇报直接要文件） | 小 |
| B4 | 趋势看板 | Archery 侧用自有表算（数据已在 `ext_inspect_task`） | 中 | 中 |
| B5 | 钉钉通知 | 复用 `sql/extensions/dingtalk_oa/` driver（**不用** RaccoonX 的 notifier） | 中 | 小 |
| B6 | 巡检规则查看/自定义 | 调 `/api/inspection/baselines` + `queries` CRUD | 低-中（需 DBA 提新规则） | 大 |
| B7 | 章节拖拽编排 | 调 `/api/inspection/chapters/reorder` | 低 | 大 |

### C. 明确不做（拍板）
- 监控大屏 / 智能基线 / 拓扑 / 容量预测 / 告警推送
- RaccoonX 侧的 SQL 审核 / 只读会话 / 会话查杀 / 审计日志
- （闭环走 Archery 原生的「SQL 上线 → 库表变更」工单，决策 C）

## 踩坑

1. **PowerShell 吞嵌套引号** —— `python scripts/_ssh.py 134 "... python manage.py shell -c \"...\""` 会被 PowerShell
   解析成 PowerShell 语法，直接报 `此语言版本中不支持"from"关键字`。
   → **任何 `manage.py shell -c` 一律走脚本文件 → scp → `manage.py shell < file`**。
2. **`SysConfig` 在 `common/config.py`，不在 `sql/models.py`** —— `from sql.models import SysConfig` 会 ImportError。
3. **RaccoonX API Key 在数据库不在 .env** —— 从 `.env` 读永远拿到空串。

## 关联

- `docs/changelogs/2026-10-29_raccoonx-phase1-implementation.md`（Phase 1 实施 + §16 验证证据）
- `docs/designs/2026-10-28_raccoonx-integration-design-v2.md` §1.1 决策 / §2.4 边界 / §3.11 通知(Phase 2)
- `docs/changelogs/2026-10-28_raccoonx-integration-decisions.md`（三个已拍板决策）
