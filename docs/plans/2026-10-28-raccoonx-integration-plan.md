# RaccoonX 接入 Archery · 实施规划

- **日期**：2026-10-28
- **主题**：把开源数据库巡检平台 RaccoonX（原名 DBCheck）接入 Archery，让 Archery 平台本身具备巡检能力
- **性质**：实施规划（不是详细设计 —— 详细设计已有，见 §1）
- **作者**：mavis
- **关联设计稿**：[2026-08-21_raccoonx-integration-design.md](../designs/2026-08-21_raccoonx-integration-design.md)（10 章节）

---

## 0. 一页纸速览

| 项 | 结论 |
|---|---|
| **RaccoonX 是什么** | 开源项目（原名 DBCheck，GitHub `fiyo/DBCheck`，Apache 2.0），21+ 种数据库、344+/800+ 巡检规则、Word/PDF 报告、REST API（API Key 认证）|
| **现状** | **134 dev / 110 prod 都没装**，全盘 `find` 零结果；Archery 侧 `sql/extensions/sql_inspect/` 目录不存在，**代码零落地** |
| **已有资产** | 8/21 详细设计稿（MD 36KB + HTML 70KB，10 章节）已就绪，权限模型/数据模型/页面设计可直接复用 |
| **缺什么** | 缺 Phase 0 可行性验证（设计里定的"生死线"从未跑过）+ 缺按真实 API 的勘误 + 缺全部代码 |
| **推荐路线** | **Phase 0 门槛验证（半天~1天）→ Phase 1 最小闭环（3~5天）→ Phase 2 DBA 增强（3~5天）→ Phase 3 待拍板** |
| **最大风险** | RaccoonX 给不出"建议加索引"（那整个项目没有存在理由 —— 8/19 的 SQLAdvisor 就是这么被否掉的）|
| **需要拍板** | ① 巡检发现的工单闭环在哪边做 ② 范围只做巡检还是也接监控大屏 |

---

## 1. 现状盘点（本次实地核查结论）

### 1.1 已有资产

| 资产 | 位置 | 状态 |
|---|---|---|
| 详细设计稿 | `docs/designs/2026-08-21_raccoonx-integration-design.md` + `.html` | ✅ 完整（10 章节，可直接施工）|
| 设计 changelog | `docs/changelogs/2026-08-21_raccoonx-integration-design.md` | ✅ 8 条关键拍板记录 |
| 8 阶段拍板 | 设计稿 §"关键拍板" | ✅ perm 4 个全注册、实例隔离复用 `instancepermission`、AI 默认关、第一阶段只支持 MySQL |

### 1.2 缺失项（本次实地核查）

```
134 dev 核查（2026-10-28）:
  /opt/            → 无 raccoonx 目录（有 archery / goinception / gh-ost / doris ...）
  ps -ef | raccoon → 无进程
  ss -lntp         → 5003 端口无监听（只有 goinception 4000）
  find / -iname '*raccoon*' → 零结果

Archery 仓库核查:
  sql/extensions/  → ddl_gh_ost / ddl_sync / dingtalk_oa / sqlexport / audit_drivers
                     **无 sql_inspect/** → 代码一行未写
```

→ **结论：8/21 设计稿的 Phase 0（可行性验证）从未执行**，整个项目停在"设计完成、代码零行"的状态。

### 1.3 RaccoonX 实际能力（官方 README 核实）

| 维度 | 事实 |
|---|---|
| 部署 | 源码：`git clone` → `pip install -r requirements.txt` → `python web_ui.py`，**Python 3.10+**，端口 **5003** |
| 容器 | `docker run jackge12345/dbcheck`（**我们不用 Docker**，走裸机 systemd，跟 goinception 同套路）|
| 巡检 | 344+ 规则（官网版）/ 800+（ghcr v26.10.22.2 README）；MySQL 35+ 规则 |
| 报告 | Word / PDF，**自动脱敏**（IP/端口/账号），分享链接免登录（`/share/<share_id>`）|
| 通知 | 定时任务 + 邮件 / Webhook（企微/钉钉/自定义）|
| AI | 本地 Ollama（离线）/ OpenAI / DeepSeek（云端）→ **按 8/19 教训默认关** |
| 工单 | **RaccoonX 自己有工单闭环**（诊断结果一键生成工单，危险写操作审批后放行 + 快照 + 回滚）|
| 版本 | 社区版 v26.9.11.0（官网）· ghcr v26.10.22.2（最新）· 设计稿锁的 v26.8.15.0 已落后 3 个版本 |
| 许可 | Apache 2.0，社区版免费 |

---

## 2. 三个必须先纠正的认知偏差

设计稿是 8/21 写的，写的时候**没装过 RaccoonX**，所以里面的 API 与数据形态是**假设值**。本次核实官方 README 后，发现 3 处关键出入，直接影响施工方案：

### 偏差 1 · 触发巡检的 payload 不是"数据源 ID"，是"直连凭据"

设计稿 §7.3 写的是：

```python
# 设计稿假设
self._request("POST", "/api/v1/inspect", json={
    "datasource_id": datasource_id, "template": template, "db_name": db_name,
})
```

**官方实际**：

```bash
curl -X POST http://localhost:5003/api/v1/inspect \
  -H "X-API-Key: YOUR_KEY" -H "Content-Type: application/json" \
  -d '{"db_type": "mysql", "host": "192.168.1.100", "port": 3306,
       "user": "root", "password": "****"}'
# 异步: 追加 "mode": "async" → 返回 task_id
```

**影响（利好）**：

- Phase 1 **不需要** `ext_inspect_datasource_map` 表，也**不需要** `sync_raccoonx_datasources` 同步脚本
  → 直接解 Archery 的 instance 密码传过去即可，省 1 天工期 + 消灭"双维护"风险（设计稿 §9 自己列的中风险项）
- 数据模型从 **4 张表降到 3 张表** → 110 prod 上线少一个 migration（5.7 演练风险下降）
- 代价：每次巡检都要传凭据（内存明文，与 gh-ost 现状一致，8/12 已接受该风险）

> ⚠️ **未确认项**：payload 里**没有 `db_name` 字段**（README 未列），"巡检整个库还是指定库"待 Phase 0 实测。设计稿里的"库选择"下拉框依赖这个，Phase 0 必须确认。

### 偏差 2 · "健康分 0-100"没有依据

设计稿在数据模型、页面、看板里反复用 `health_score`（0-100）和"健康分趋势"。但官方 README 描述的输出是**风险条目列表**（severity / category / title / description / 修复 SQL），**没有任何地方提到健康分**。

**处理**：

- Phase 0 拿真实返回结构说话
- 若 RaccoonX 确实没有健康分 → **Archery 侧自己算**（按 finding 的 severity 加权：high×10 + medium×3 + low×1，再按 finding 总数归一化），算法写在 `services/health_score.py`，口径写进 changelog
  → 好处：健康分口径是我们自己的，DBA 说了算，不受上游改算法影响
- 若 RaccoonX 真的有 → 直接用它的

### 偏差 3 · `threading.Thread` 轮询在 gunicorn 下会丢任务

设计稿 §7.6 用 `threading.Thread` 起轮询线程。110 prod 是 **gunicorn 多 worker**（当前 5 个），
worker 被杀 / 重启 / HUP 时，**后台线程连带消失，任务永远停在"巡检中"**。

**修正**：改用项目现成的 **django-q2**（AGENTS.md 明确"项目用 `django_q.tasks.schedule`，没有 Celery"），
轮询做成可重入的 qcluster task（`max_retries` + `retry()` 语义），跟 `ddl_gh_ost/services/poller.py` 同套路。

### 附：其他需要修的点

| 设计稿写法 | 修正 |
|---|---|
| 版本锁 v26.8.15.0 | 锁**当前稳定版**（实测时确认 ghcr v26.10.22.2 / 社区版 v26.9.11.0），并写"版本升级必须跑 Phase 0 回归"的约束 |
| 巡检"模板 / 深度（基础·标准·深度）" | RaccoonX 实际是**巡检章节管理**（每种库可独立增删/排序/启停章节），概念不对齐 → Phase 0 确认后改 UI 口径，**不要臆造"深度"三档** |
| 4 张表 migration（0001~0003） | 3 张表（0001 task+finding / 0002 schedule）|
| `RACCOONX_API_KEY` 存 Archery `.env` | 沿用 Archery 惯例：存 `SysConfig()`（自动加密）+ 环境变量二选一，**不进 git 跟踪文件** |

---

## 3. 推荐实施路线

```
┌─ Phase 0 ──────────┐  ┌─ Phase 1 ─────────────┐  ┌─ Phase 2 ─────────┐  ┌─ Phase 3 ────────┐
│ 门槛验证 (0.5~1天)  │→ │ 最小闭环 (3~5天)      │→ │ DBA 增强 (3~5天)  │→ │ 工单闭环 (待拍板)│
│ 生死线, 不通过就停 │  │ 菜单+列表+详情+一键巡检│  │ 定时+看板+钉钉    │  │ 巡检→Archery工单│
└────────────────────┘  └──────────────────────┘  └──────────────────┘  └─────────────────┘
        ↑ 先做这个                                                      ↑ 等 Phase 1 用起来再评
```

### Phase 0 · 门槛验证（0.5~1 天）—— **不通过就整个项目不做**

8/21 设计稿定过一条硬规矩，**必须原样继承**：

> 拿 8/19 那条 50 万行全表扫描 SQL 走一遍。SOAR 给 100 分 OK 但没给 add index 建议，
> RaccoonX 真给出来才算数。**如果 RaccoonX 也给不出来，整个项目都不做**，
> 改走 v0.4.1 慢 SQL 索引解析路线。

8/19 的教训原文：SQLAdvisor 装上了但跑不出 add index（IN 多值报错 / 单表 SEGFAULT），
SOAR 装上了但业务场景不给建议 —— **两个工具都"装上了"但"业务上没用"，被否掉**。
RaccoonX 不能重复同样的坑。

| 步骤 | 做什么 | 判定 |
|---|---|---|
| 0.1 | 134 dev 装 RaccoonX 源码（Python 3.10 venv + systemd + `archery` 用户，`/opt/raccoonx/`），**不用 Docker** | 5003 端口起来 |
| 0.2 | RaccoonX Web UI 配 1 个 MySQL 数据源（134 dev 自己的 `172.20.2.134:3306`）| 测试连接通过 |
| 0.3 | 跑一次全库巡检，**AI 模式关闭**（8/19 数据出境教训）| 拿到 Word 报告 |
| 0.4 | **业务验证（生死线）**：用 8/19 那条 `WHERE create_time >= '...'` 的 50 万行全表扫描，看报告里有没有"建议加 idx_xxx 索引" | **给不出 → 停** |
| 0.5 | 用 `curl` 实测 4 个 API 端点，把**真实 payload / 返回结构**抄下来 | 填掉设计稿的所有假设 |
| 0.6 | 确认"健康分"是否存在、"巡检库"怎么指定、`db_name` 字段叫什么 | 出结论 |

**产出**：
- `docs/designs/2026-10-28_raccoonx-api-probe.md`（**实测** API 契约，替换设计稿里的假设）
- 一次拍板：**做 / 不做**

> **需要你点头的动作**：0.1 要在 134 dev 装 RaccoonX（新增 `/opt/raccoonx/` 目录 + 一个 systemd 服务 + 5003 端口）。
> 只动 134 dev，不碰 110 prod。

### Phase 1 · 最小闭环（3~5 天）

目标：**业务 RD 在 Archery 页面里点一下就能看到自己库的风险**。

| 模块 | 内容 | 复用/新建 |
|---|---|---|
| Extension 脚手架 | `sql/extensions/sql_inspect/`（`__init__/apps/admin/models/urls/views` + migrations）| 跟 `ddl_gh_ost/` 同构 |
| 数据模型 | 3 张表：`ext_inspect_task` / `ext_inspect_finding` / `ext_inspect_schedule` | **砍掉** `datasource_map`（偏差 1）|
| RaccoonX 客户端 | `services/raccoonx_client.py`：health / trigger / get_task / list_tasks | 新建，4 个端点 |
| 凭据解密 | `services/credentials.py`：解 Archery instance 密码 | 复用 `common/utils/aes_decryptor.py` |
| 异步执行 | `tasks.py` + qcluster 轮询 | **改设计稿的 threading**（偏差 3）|
| 健康分 | `services/health_score.py`（若无上游健康分则自算）| 新建（偏差 2）|
| 权限 | 4 个 perm（`view/add/change/delete_inspecttask`）+ `{% if perms %}` 菜单 + `_is_inspect_admin()` 实例隔离 | **完全复用** gh-ost 任务管理（commit `c80c1ad`）|
| 页面 | 3 个：任务列表 / 详情 / 一键巡检弹窗 | 复用 `ddl_gh_ost/task_list.html` 风格 |
| 通知 | 高风险推钉钉 | 复用 `dingtalk_oa` driver |

**验证标准**：业务 RD 登录 Archery → 侧边栏看到"数据库巡检" → 选自己有权访问的库 → 点一键巡检
→ 列表出现任务 → 详情看到风险条目 → **能复制建议 SQL**。DBA 看到全公司库。

### Phase 2 · DBA 增强（3~5 天）

| 模块 | 内容 |
|---|---|
| 定时配置 | `schedule_list/new/edit/delete/run`，走 **django-q2 schedule**（跟 v0.4.5 rebuild 一致）|
| 趋势看板 | 健康分分布 / Top10 高风险库 / N 天趋势（Archery 侧聚合 + ECharts）|
| 钉钉日报 | 定时跑完推汇总，复用 `dingtalk_oa` driver |

**验证标准**：DBA 配 cron → 到点真跑 → 钉钉真收到日报。

### Phase 3 · 工单闭环（**待你拍板，不排期**）

见 §5 决策点 ①。RaccoonX 自己带工单闭环（危险写操作审批 + 快照 + 回滚），
与 Archery 的 SQL 工单 + gh-ost **功能重叠** —— 必须先定边界再动手。

---

## 4. 风险登记

| 风险 | 等级 | 应对 | 参照教训 |
|---|---|---|---|
| **RaccoonX 给不出"加索引"建议** | 🔴 极高 | Phase 0 0.4 生死线验证，给不出就停 | 8/19 SQLAdvisor/SOAR 双双"装上但没用" |
| **API 契约与设计稿假设不符** | 🔴 高 | Phase 0 0.5 实测抄契约，以实测为准重写客户端 | 本规划已修正 3 处（凭据 payload / 健康分 / threading）|
| **RaccoonX 迭代快，API 漂移** | 🟡 中 | 锁版本 + 升级必跑 Phase 0 回归 + 客户端做**契约容错**（字段缺失降级不崩）| 8/18 教训（1.10.0→1.14.0 切换历史 bug）|
| **Archery 密码在内存明文** | 🟡 中 | 跟 gh-ost 现状一致接受；后续可换 SSH 跳板 + 只读账号 | 8/12 已接受 |
| **数据出境（云端 LLM / BIC-QA 云知识库）** | 🔴 高 | `ai_mode=disabled` + **不配** BIC-QA 云端 API Key | 8/19 教训 |
| **巡检任务卡在"巡检中"** | 🟡 中 | qcluster 轮询 + 超时兜底标 failed（不是 threading）| 本规划偏差 3 |
| **两套工单体系打架** | 🟡 中 | Phase 3 开工前必须拍板边界 | 本规划 §5 决策点 ① |
| **110 prod 上线 migration 风险** | 🟡 中 | 3 张表（不是 4 张）+ 5.7 演练 + 备份脚本 | 8/18 五步必做 |
| **RaccoonX 资源占用** | ⚪ 低 | 134 dev 8GB 内存，只开 MySQL 巡检，不开 AI/监控大屏 | 8/19 教训 |
| **业务 RD 权限乱勾** | ⚪ 低 | 默认不勾 perm，DBA 手动给（跟 8/13 一致）| 8/13 教训 |

---

## 5. 需要决策人拍板的 2 件事

### 决策点 ① 巡检发现的风险，闭环在哪一边做？

RaccoonX **自带**工单闭环（诊断一键生成工单 → 审批 → 执行 → 快照 → 回滚），
Archery **也有**SQL 工单 + 审批 + gh-ost。两者重叠，必须选一条主线。

| 选项 | 做法 | 优点 | 缺点 |
|---|---|---|---|
| **A（推荐）** | Archery 侧只做"发现 + 展示 + 复制 SQL"，**Phase 3 做"一键转 Archery DDL 工单"**（走现有审批 + gh-ost）| 单一工单体系，跟 Archery 审批流/权限/审计全打通；gh-ost 无锁变更已有 | Phase 3 要写工单联动 |
| B | 巡检在 RaccoonX 跑，**RaccoonX 自己闭环**，Archery 只做入口跳转 | 改动最小（甚至只需一个 iframe + SSO）| 两套工单并存，DBA 要在两个系统审批；Archery 的 gh-ost 能力用不上；权限/审计割裂 |
| C | 只做展示，Phase 3 都不做 | 最快见效，先看用户认不认巡检结论 | 巡检结论无法直接落地，闭环断在"人肉复制 SQL" |

**建议 A**：Archery 已有成熟的审批流 + gh-ost + 归档 + 回滚，巡检建议落到自己的工单体系里，
才叫"接入 Archery 管理"；RaccoonX 定位为**巡检引擎**而不是第二套工单系统。

### 决策点 ② 接入范围

| 选项 | 范围 | 建议 |
|---|---|---|
| **A（推荐）** | 只做**巡检**（任务列表 / 详情 / 一键巡检 / 定时 / 看板）| 一个场景做透，验证价值后再扩 |
| B | 巡检 + RaccoonX **实时监控大屏**（iframe 嵌 RaccoonX Web UI）| 大屏是 RaccoonX 强项，嵌进来成本低，但它是"看监控"不是"管工单"，且首屏加载重 |

**建议 A**。监控大屏随时能加（iframe 一条 URL），但它不解决"巡检结论怎么落地"这个真问题。

---

## 6. 与当前工作线的衔接

| 维度 | 说明 |
|---|---|
| **版本线** | 设计稿按 v0.5.0-alpha 排期；**实际已到 v0.9.x**。本规划不再绑定旧版本号，落地时按当时 release 线重新标版本 |
| **环境拓扑** | 134 dev = **唯一真跑场地**（装 RaccoonX + 造场景 + 端到端验证）；110 prod = 只读验证 + 发版 |
| **部署形态** | 裸机 systemd + nginx 反代（**不用 Docker**，跟 goinception 同套路）|
| **凭据** | RaccoonX API Key 走 `SysConfig()`（自动加密）；不落 git 跟踪文件 |
| **发版纪律** | 134 dev 验证通过 → commit → 推 110 prod（scp + md5 + 重启双服务 + 只读复核）|
| **文档纪律** | 每个 Phase 结束写 changelog（`docs/changelogs/YYYY-MM-DD_*.md`），设计变更回写 `docs/designs/` |

---

## 7. 立即可执行的第一步

**Phase 0**。它不写任何 Archery 业务代码，不动 110 prod，只在 134 dev 装一个开源工具 + 跑一次巡检，
产出两样东西：

1. `docs/designs/2026-10-28_raccoonx-api-probe.md` —— **实测**的 API 契约（替换设计稿的假设）
2. 一次明确结论：**这个项目做 / 不做**

> 8/21 到现在两个月，Archery 从 v0.5.0-alpha 走到了 v0.9.x，
> 期间 RaccoonX 从 v26.8.15.0 迭代到 v26.10.22.2。
> **在装之前，所有"它能做什么"的说法都还是两个月前的假设 —— 装上跑一次，比再写十页设计稿有用。**

---

## 关联

- 详细设计稿：[2026-08-21_raccoonx-integration-design.md](../designs/2026-08-21_raccoonx-integration-design.md) · [HTML 版](../designs/2026-08-21_raccoonx-integration-design.html)
- 设计 changelog：[2026-08-21_raccoonx-integration-design.md](../changelogs/2026-08-21_raccoonx-integration-design.md)
- 8/19 业务痛点原文：[2026-08-19_110prod-soar-install.md](../changelogs/2026-08-19_110prod-soar-install.md)
- RaccoonX 官网：<http://dbcheck.top/> · GitHub：<https://github.com/fiyo/DBCheck>
- 项目规范：[customization.md](../customization.md) · [troubleshooting.md](../troubleshooting.md)
