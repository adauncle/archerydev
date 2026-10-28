# 2026-10-28 RaccoonX 接入决策落地 + Phase 0 执行 runbook

## 一句话

RaccoonX 接入 Archery 的三个方向拍板落地（闭环 **C 只做展示** / 范围 **A 只做巡检** / Phase 0 **暂不执行**），
规划文档同步改写 3 处连锁影响，并把 Phase 0 六步写成可逐步照做的 runbook + 配套 API 探测脚本存进仓库。

## 背景

`docs/plans/2026-10-28-raccoonx-integration-plan.md` 交付后，产品负责人拍板三个方向。
其中两项与规划给出的推荐不同（推荐 A + A + 立即执行 Phase 0，实际拍板 C + A + 暂缓），
因此规划文档必须回写，不能留着"待拍板"。

## 决策记录

| # | 议题 | 拍板结果 | 与规划推荐是否一致 |
|---|---|---|---|
| ① | 巡检发现的风险，闭环在哪一边做 | **C · 只做展示**，Phase 3 工单联动**不做** | ❌ 不同（规划推荐 A）|
| ② | 接入范围 | **A · 只做巡检**（任务列表 / 详情 / 一键巡检 / 定时 / 趋势看板）| ✅ 一致 |
| ③ | Phase 0 何时执行 | **暂不执行**，执行步骤写成 runbook 存仓库待命 | ❌ 不同（规划建议立即执行）|

**决策 ① 的理由**：先看业务认不认巡检结论。巡检结论本身没价值的话，Phase 3 做了也没人用；
反过来结论有价值的话，"人肉复制 SQL"这一步的人工成本会自然暴露出来 ——
**那才是值得投入 Phase 3 的真实信号**，比现在凭想象写一套工单联动靠谱。

## 连锁影响（本次回写的核心）

| 影响 | 方向 | 落地动作 |
|---|---|---|
| "两套工单体系打架"风险 | ✅ **消失** | 风险登记表里该行划掉；不接 RaccoonX 工单闭环，也没有第二个审批入口 |
| 巡检结论的落地通道 | ⚠️ **收窄为"复制 SQL"** | Phase 1 的复制交互从附赠功能升级为**核心交互**：一键复制 + 可编辑 + 保留 finding 原文/规则名/严重级别 + 旁边给"提工单"文字提示（指向现有 SQL 上线工单入口，**不做自动联动**）|
| Phase 1 工期 | ⚠️ 微升 | 原方案不含复制细节；但相对原 Phase 3（工单联动）仍省 3~5 天 |
| 不需要实现的 | ➖ 减法 | Archery 侧工单创建 API、finding → SQLWorkflow 映射、gh-ost 联动触发 |
| **Phase 0 未执行** | 🔴 **新增硬约束** | **Phase 0 没跑完，Phase 1 不许开工** —— 规划纠正的 3 处偏差全是拿 README 推的、不是实测的 |

## 顺带修正的一个模型错误

8/21 设计稿的生死线原话是"拿那条 50 万行全表扫描 SQL 走一遍，看报告里有没有建议加索引"。
但 **RaccoonX 是"巡检数据库"的工具，不是"审一条 SQL"的工具**（那是 SOAR 的形态）——
RaccoonX 的产物是**库级风险条目 + Word 报告**，不是单条 SQL 的优化报告。

因此生死线拆成两问，并给出 **A / B / C / D 四结局判定矩阵**：

| 结局 | 库级能不能发现"缺索引" | 能不能对具体 SQL 给"加索引"建议 | 处置 |
|---|---|---|---|
| A | ✅ | ❌ | 项目成立，由 Archery 侧把"表缺索引"转成可执行建索引 DDL |
| B | ✅ | ✅ | 项目成立且价值最高，复制 SQL 交互照做 |
| C | ❌ | ❌ | **停下来重新评估**，不硬上 Phase 1 |
| D | ❌ | ❌ | **整个项目停**，改走 v0.4.1 慢 SQL 索引解析路线 |

8/19 的教训（SQLAdvisor / SOAR 都"装上了但业务上没用"被否）不允许重演，
所以 **C、D 结局必须认账停手，不能降标准硬上**。

## Phase 0 runbook 的实测参数（全部在 134 dev 实地探测，不是猜的）

| 项 | 实测值 |
|---|---|
| Python | `/usr/local/bin/python3.11` = 3.11.6（满足 RaccoonX 的 3.10+）|
| venv / pip | venv 可用 · pip 24.0 |
| git | **1.8.3.1（老）** → 优先走 tarball 不走 clone |
| 磁盘 / 内存 | `/` 63G 总 / 34G 空闲 · 内存 64G / 41G 可用 |
| 5003 端口 | 无监听（可用）|
| `archery` 用户 | 存在（uid=1000），用作 systemd 服务账号 |
| Archery MySQL 实例 | id=1 `archery` @ `172.20.2.134:3306` user=`dbops`（密码运行时从 `Instance` 记录解密，不落文件）|

### 踩出来的三个网络坑（都会直接卡住 Phase 0）

| # | 坑 | 现象 | 解法 |
|---|---|---|---|
| 1 | **GitHub 默认分支是 `main` 不是 `master`** | `codeload.../refs/heads/master` → **404** | 用 `refs/tags/v26.10.27.1` |
| 2 | **`raw.githubusercontent.com` 不通** | curl 20 秒 0 字节 | README / requirements.txt 走 `api.github.com` 的 contents 接口 |
| 3 | **pypi 极慢** | simple index 47MB，20 秒只下 12MB | 换 `mirrors.aliyun.com/pypi/simple/` + `--timeout 120 --retries 5` |

附带纠正版本信息：最新 tag 是 **`v26.10.27.1`**（规划里写的 v26.10.22.2 已不是最新）；
仓库描述为 "RaccoonX(DBCheck): Database Inspection Tool"，**2026-10-28 当天仍在推送**。

## 涉及文件

| 文件 | 类型 | 说明 |
|---|---|---|
| `docs/plans/2026-10-28-raccoonx-integration-plan.md` | 修改 | 3 处连锁影响回写 + §5 改为"已拍板" + Phase 3 整节改写 + 风险登记调整 + §7 改为"下一步"状态表 |
| `docs/plans/2026-10-28-raccoonx-phase0-runbook.md` | **新增** | Phase 0 六步执行 runbook（判定矩阵 / 环境实测 / 命令 / 判定 / 回滚 / 10 个已知坑 / 6 项待确认清单 / 产出模板）|
| `docs/plans/2026-10-28-raccoonx-integration-plan.html` | 修改 | HTML 视觉版同步决策：顶栏与目录改名、架构图边界提示、时间线 Phase 0/Phase 3、风险表、§6 整节重写为"决策落地" |
| `scripts/raccoonx_api_probe.sh` | **新增** | 4 个 API 端点契约实测脚本，原始响应落盘 + 生成待人工确认清单 |
| `scripts/check_html_delivery.py` | 修改 | ① 第 6 项"待办黑名单"由"不适用"改为**真正启用**（决策已拍板）② 关键词表新增 4 项决策落地内容 ③ 修 Windows 控制台中文乱码 |

## 验证

### 文档一致性

- 规划 md / HTML / runbook 三份文档的决策口径一致（闭环 C / 范围 A / Phase 0 待启动）
- HTML 双闸门**全过**：
  - **闸门一（构建期）**：8 项全 PASS —— 锚点完整性 / 四处编号一致 / 关键词 20 项达标 / 零外网资源 / 身份标识黑名单 / **待办类内容黑名单（本次新启用）** / 组件齐全 / 基本结构
  - **闸门二（浏览器端到端）**：console 0 错 / network 仅 1 条 document（零外网）/ 目录文本逐条核对 / 关键节语义内容核对 / 截图肉眼确认 SVG 架构图、时间线、决策卡真实渲染

### 环境探测

134 dev 只读探测（**未安装任何东西**）：Python 3.11.6 / venv 可用 / pip 24.0 / git 1.8.3.1 /
`/` 34G 空闲 / 内存 41G 可用 / 5003 无监听 / `archery` 用户存在 / MySQL 8.0.22 客户端在 /
Archery 实例 id=1 与 id=2 的连接信息 / `archery_prod` 现有表行数与大小。

### 探测脚本清理

临时探测文件 `scripts/_probe134_raccoonx.py` / `scripts/_probe134_net.sh` 用完即删，
仓库只保留长期有用的 `scripts/raccoonx_api_probe.sh`。

## 后续

| # | 事项 | 状态 | 谁做 |
|---|---|---|---|
| 1 | Phase 0 门槛验证 | **待启动** —— runbook 已就绪 | 产品负责人安排后由 mavis 执行 |
| 2 | Phase 1 最小闭环 | **被 Phase 0 阻塞**（硬约束）| 待 Phase 0 结论为"做" |
| 3 | Phase 2 DBA 增强 | 排在 Phase 1 之后 | — |
| 4 | Phase 3 工单联动 | **已砍掉**（决策 C）| 除非将来重新提出 |

## 关联

- 实施规划：`docs/plans/2026-10-28-raccoonx-integration-plan.md` · `.html`
- Phase 0 runbook：`docs/plans/2026-10-28-raccoonx-phase0-runbook.md`
- 详细设计稿：`docs/designs/2026-08-21_raccoonx-integration-design.md`
- 8/19 业务痛点原文：`docs/changelogs/2026-08-19_110prod-soar-install.md`
