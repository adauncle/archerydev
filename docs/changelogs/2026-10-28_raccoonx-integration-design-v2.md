# 2026-10-28 RaccoonX 接入 Archery · 详细设计 v2（决策落地版）

## 一句话

在 2026-10-28 三个拍板决策（闭环 C / 范围 A / Phase 0 暂不执行）基础上，
重写 RaccoonX 接入 Archery 的**详细设计**：新建 markdown 全文（90KB）+ HTML 视觉版（84KB），
**取代** 8/21 的 v1 设计稿（该稿写于"没装过 RaccoonX"时，含 3 处假设值 + 1 处写错的解密方式 + 1 处会丢任务的异步机制）。

## 背景

`docs/plans/2026-10-28-raccoonx-integration-plan.md` 交付后，三个方向拍板落地。
8/21 的 v1 设计稿是**决策落地前**写的，直接拿去施工会踩 5 个坑 —— 本版逐条修正并记录原因。

## 产出

| 文件 | 类型 | 说明 |
|---|---|---|
| `docs/designs/2026-10-28_raccoonx-integration-design-v2.md` | 新增 | 详细设计全文，11 章 + 2 附录，约 90KB / 1400 行 |
| `docs/designs/2026-10-28_raccoonx-integration-design-v2.html` | 新增 | HTML 视觉版：4 张 inline SVG（架构 / ER / 时序 / 部署拓扑）+ 5 个页面线框 + 8 条规格表 |
| `scripts/check_html_delivery.py` | 修改 | 校验脚本支持**按文档分档案**（关键词 + 组件两套 profile）|
| `docs/changelogs/2026-10-28_raccoonx-integration-design-v2.md` | 新增 | 本 changelog |

## 本版**推翻**的 8/21 内容（逐条 + 原因）

| # | 8/21 写法 | 本版改成 | 原因 |
|---|---|---|---|
| 1 | 4 张表（含 `ext_inspect_datasource_map`）| **3 张表，砍掉映射表** | 触发 payload 是**直连凭据**不是 `datasource_id`，省一张表 + 一个同步脚本 + 消灭"双维护"风险 |
| 2 | `threading.Thread` 起轮询线程 | **django-q2 可重入轮询** | 110 prod 是 gunicorn 多 worker（当前 5 个），worker 被杀 / HUP 时后台线程连带消失 → 任务永远卡在"巡检中" |
| 3 | `AESDecryptor().decrypt(instance.password)` | **`instance.get_username_password()`** | **v1 写错了**。`Instance` 用的是 `django-mirage-field` 的 `EncryptedCharField` + `PasswordMixin`，正确入口是 `get_username_password()`（`sql/models.py`）|
| 4 | 模板 / 深度（基础·标准·深度）三档 | **不做这个概念** | RaccoonX 实际是"巡检章节管理"，跟"深度三档"不是一回事，臆造 UI 会被打脸 |
| 5 | 健康分"上游直接给" | **无则 Archery 侧自算**（high×8 + medium×3 + low×1）| 官方 README 全文**没提过健康分**，v1 的 `health_score` 是设计者自己加的字段 |
| 6 | 免登录报告链接直接给用户 | **只存 URL 不外链** | 免登录 = 无鉴权公开面；改为仅 DBA 在 admin 按需取 |
| 7 | 数据源同步脚本 `sync_raccoonx_datasources` | **删除** | 同 #1 |
| 8 | nginx 反代 `/raccoonx/` | **不写** | 决策 A 没有用户入口 → 不留没人用的公开面 |

## 本版新增的关键设计

| # | 设计 | 为什么 |
|---|---|---|
| 1 | `ext_inspect_task.raw_result` 整存原始返回 | 上游契约会变（已实测 3 个版本迭代）→ 契约升级时**离线重解析**即可，不用重跑几十分钟的巡检 |
| 2 | 客户端 `FIELD_ALIASES` 多候选字段名 + `_pick()` 降级 | 契约漂移是常态，**不许因字段缺失而崩**；上游换字段名时 Archery 侧零改动 |
| 3 | 明细表**明确不加** `(task, category, title)` 唯一约束 | 一次巡检整个库，"缺索引"规则会命中 N 张表 → N 条同 category+title 的 finding 是**合法场景**；加约束会让第二个 create 抛 IntegrityError 把整个事务回滚 → 引入比原 bug 更严重的新 bug |
| 4 | 巡检前先探测 `@@port` 真实端口 | 复用 8/31 gh-ost 修法 —— 110 prod 有 6 个 instance 配的是 **6446**（SSH 隧道/端口转发），MySQL 真实 listen 3306，gh-ost 1.1.10 不一致直接 FATAL |
| 5 | 复制 SQL 交互写成 **8 条可验收规格** | 决策 C 后它是**唯一落地通道**，从附赠功能升级为核心交互（含 `execCommand` 降级复制、可编辑、保留规则名+级别+受影响对象、给出提工单指引）|
| 6 | 前端形态定为 Django template + 手写 CSS | extension 层（`ddl_gh_ost` / `ddl_sync` / `dingtalk_oa`）**从来没在 extension 里引过 Vue**；图表用**本地已有的** `common/static/echarts/echarts.min.js`，零外网 |
| 7 | `CUSTOM_SQL_INSPECT_ENABLED` **默认 False** | 本功能依赖外部服务，没装就开会导致菜单可见但一点就报错 |
| 8 | 设计全文用 **✅已确定 / 🔶待实测** 分区标记 | Phase 0 未执行 → 明确哪些能现在写、哪些必须等实测（§10 列了 12 条回填清单）|

## 涉及文件

| 文件 | 类型 | 说明 |
|---|---|---|
| `docs/designs/2026-10-28_raccoonx-integration-design-v2.md` | 新增 | 详细设计全文 |
| `docs/designs/2026-10-28_raccoonx-integration-design-v2.html` | 新增 | HTML 视觉版 |
| `scripts/check_html_delivery.py` | 修改 | 加 `PROFILES` / `COMPONENT_PROFILES` 两套按文档分档案的校验规则 |
| `docs/changelogs/2026-10-28_raccoonx-integration-design-v2.md` | 新增 | 本 changelog |

## 验证

### 闸门一（构建期）：8 项全 PASS

锚点完整性 / 四处编号一致（侧边 9 · 移动 9 · 顶栏 9 · 章节 9）/ 关键词 24 项达标 /
零外网资源 / 身份标识黑名单 / 待办类内容黑名单 / 组件 13 项齐全 / 基本结构。

### 闸门二（浏览器端到端）：全过

- **console 0 条**（warn + error）
- **network 仅 1 条 document**（零外网依赖）
- 目录 9 项与正文标题逐条核对一致；语义树确认全部 h2 / h3 与表格单元格文本
- 逐屏目视确认 4 张 inline SVG **真实渲染**：架构图（3 进程 2 库 1 回环链路）、ER 图（3 表 + 1:N + ⚠ 不加唯一约束）、时序图（4 泳道 ①~⑪ + 可重入分支框）、部署拓扑图（134/110 双机 + FW 隔离）
- 5 个页面线框（`.wire`）与 8 条规格表（`.spec`）渲染正常

### 过程中修掉的 2 个真 bug

| # | bug | 现象 | 根因 | 修法 |
|---|---|---|---|---|
| 1 | **横向溢出 132px** | 页面底部出现横向滚动条，窄屏下内容被切 | **CSS Grid 的 `min-width:auto`** —— 网格项不肯收缩到内容宽度以下，`main` 被 `.wire` / 表格的 min-content 撑到 732px（视口仅 624px）。移动端断点写的 `grid-template-columns:1fr`（= `minmax(auto,1fr)`）而不是 `minmax(0,1fr)` | 网格项统一 `min-width:0`；所有 `1fr` 改 `minmax(0,1fr)`；`.wire` 补 `max-width:100%` |
| 2 | ER 图文字溢出 | `ext_inspect_schedule` 框里的长文本跑到旁边警告框下面 | SVG `<text>` 不换行，超出框宽 | 拆成两行 + 框高 56→62 |

**bug 1 的排查教训（值得记住）**：
第一次探针测量报 `OVERFLOW=0`，是因为**测量时机不对** —— 探针在 `load` 时测，此时 FilePanel 还没展开完，
测到的 `clientWidth=1265` 是展开前的宽度；等面板稳定到 624px 后才暴露出真实溢出。
→ **探针必须"持续刷新"而不是"一次性测量"**，否则会在错误的宽度上得出"没问题"的结论。

### 探针清理

临时探针文件（`docs/designs/_probe_v2.html` / `docs/plans/_probe_plan.html` / `scripts/_make_probe.py`）
用完即删，仓库不残留。

## 后续

| # | 事项 | 状态 |
|---|---|---|
| 1 | Phase 0 门槛验证 | 待启动（runbook 已就绪）|
| 2 | Phase 1 施工 | **被 Phase 0 阻塞**（硬约束）|
| 3 | §10 的 12 条回填清单 | Phase 0 跑完后逐条填回本文档 |

## 关联

- 实施规划：`docs/plans/2026-10-28-raccoonx-integration-plan.md` · `.html`
- Phase 0 Runbook：`docs/plans/2026-10-28-raccoonx-phase0-runbook.md`
- 决策 changelog：`docs/changelogs/2026-10-28_raccoonx-integration-decisions.md`
- 被取代的 v1 设计稿：`docs/designs/2026-08-21_raccoonx-integration-design.md`
