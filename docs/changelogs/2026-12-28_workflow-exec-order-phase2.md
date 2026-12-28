# 上线工单顺序（上线批次）· Phase 2 —— 调序 / 插队 / 留痕 / 通知

> 日期：2026-12-28
> 关联设计：`docs/designs/2026-12-18_workflow-exec-order-design.md`（§5.1 / §5.2 / §5.3 / §5.4 / §5.5 / §6.2 / §7）
> 关联规划：`docs/designs/2026-12-18_workflow-exec-order-dev-plan.md`（§4）
> 架构图：`docs/designs/2026-12-18_workflow-exec-order-diagram.html`
> 上一阶段：`docs/changelogs/2026-12-25_workflow-exec-order-phase1.md`
> 上游基线：Archery v1.14.0

---

## 1. 这一阶段做了什么

Phase 1 把「顺序不对就执行不了」立住了，但**顺序本身没法调** —— 批次只能建、不能长。
Phase 2 补齐写操作侧，让批次真正能用起来：

| 能力 | 说明 |
|------|------|
| **加入工单** | 批次看板上手工把工单塞进批次，追加到队尾 |
| **移除工单** | 从批次移除（不删工单本身），移除后整段重排 |
| **调整顺序** | 上移 / 下移 / 置顶 / 置底 / 移到第 N 位 |
| **插队豁免** | 单个工单豁免顺序约束（原因必填），可撤销 |
| **操作留痕** | 每次写操作写 `ReleaseBatchLog`，看板「操作记录」页签可见 |
| **通知** | 顺序被调整 / 工单被卡 / 定时到点被卡 → 复用既有通知通道 |
| **中止批次 / 变更卡点强度** | 批次卡死时的两个逃生口（设计稿 §6.2 / §7 已列） |

## 2. 交付物

### 2.1 新增文件

| 文件 | 作用 |
|------|------|
| `sql/extensions/release_batch/services/reorder.py` | 写操作服务层：加成员 / 移除成员 / 整段重排 / 插队豁免 / 中止批次 / 变更策略 |
| `sql/extensions/release_batch/services/notify.py` | 批次事件的收件人解析与文案构造（收件人 = 成员工单提交人 + 批次创建人） |
| `tests/test_release_batch_reorder.py` | Phase 2 单测 |

### 2.2 修改文件

| 文件 | 改动 |
|------|------|
| `sql/extensions/release_batch/models.py` | 补 `WORKFLOW_STATUS_REVIEW_PASS` / `WORKFLOW_STATUS_MANREVIEWING` 常量；新增 `is_seq_locked()`（顺序是否锁定，与 `is_locked()` 的"执行锁定"区分） |
| `sql/extensions/release_batch/services/board.py` | `batch_rows()` 标注每个成员的可重排区间（`movable` / `min_seq` / `max_seq` / `can_up` / `can_down`） |
| `sql/extensions/release_batch/views.py` | 新增 6 个写端点 |
| `sql/extensions/release_batch/urls.py` | 新增 6 条路由 |
| `sql/extensions/release_batch/templates/release_batch/detail.html` | 操作列 / 加入工单表单 / 插队计数 / 环提示 / 成功提示条 |
| `sql/notify.py` | 新增 `EventType.RELEASE_BATCH` + `ReleaseBatchEvent` + `render_release_batch()` + `notify_for_release_batch()`；webhook 类通道的 group 取值改为容错写法 |
| `sql/sql_workflow.py` | 主卡点被拦时发「工单被卡」通知 |
| `sql/utils/execute_sql.py` | 定时/队列路径被拦时发「定时到点被卡」通知 |
| `sql/views.py` | 配置页上下文注入 `release_batch_notify_enabled` 默认值（未设置 = 开） |
| `common/templates/config.html` | 系统配置页新增「上线批次顺序通知」开关 |
| `docs/designs/2026-12-18_workflow-exec-order-diagram.html` | 架构图同步（写操作链路 + 通知链路） |
| `docs/designs/2026-12-18_workflow-exec-order-design.md` | §5.4 / §6.2 落点修正 + Phase 2 状态回填 |
| `docs/designs/2026-12-18_workflow-exec-order-dev-plan.md` | Phase 2 状态回填 |

### 2.3 新增路由

```
POST /release_batch/<batch_id>/member/add/     加入工单
POST /release_batch/<batch_id>/member/remove/  移除工单
POST /release_batch/<batch_id>/reorder/        调整顺序
POST /release_batch/<batch_id>/bypass/         插队豁免 / 撤销插队
POST /release_batch/<batch_id>/abort/          中止批次
POST /release_batch/<batch_id>/policy/         变更卡点强度
```

全部归 `sql.change_releasebatch` 权限。

## 3. 关键设计决策

### 3.1 整段重排，不做单点改 seq（设计稿 §5.2）

`seq` 没有唯一约束（Phase 0 已定），但**连续性 1..N 必须成立**。
所有顺序变更一律走：读全部成员 → 摘出目标 → 插入目标位 → **整段重写 seq = 1..N**（单事务）。

### 3.2 并发控制：锁批次行，不锁成员行（设计稿 §5.2）

批次可跨组 ⇒ 多人可能同时调顺序。整段重排是"读全部 → 改全部 → 写全部"，两个事务并发会写乱顺序。

做法：**先 `select_for_update()` 锁住批次行**（`release_batch` 表的一行），再读成员、整段重写、写留痕 —— 全程一个事务。
锁批次行而不是锁成员行的理由：成员行数多、锁顺序不定容易死锁；批次行是**唯一入口**，锁它就串行化了本批次的所有写操作。

### 3.3 可重排区间 = 目标成员所在的「连续可重排段」

设计稿 §5.1 的三档规则落到一个可执行的判定上：

- **未开始**（`workflow_review_pass` / `workflow_manreviewing`）⇒ 可重排；
- **已开始**（`queuing` / `timingtask` / `executing` / `finish` / `exception` / `abort`）⇒ 顺序锁定。

关键约束：**目标位置必须落在目标成员自己所在的连续可重排段内**。
这样做的理由：若允许把成员移到别的段，就会挤动已执行的成员 —— 违反 §5.1「已执行成员顺序锁定，只读」。
效果上等价于「已执行成员的 `seq` 永远不变」，且不需要额外的锁定表。

举例（`✓` = 未开始，`✗` = 已开始）：

| 成员序列 | 可重排段 | 结论 |
|----------|----------|------|
| `✓ ✓ ✓` | [1,3] | 全部可任意重排（批次未开始，§5.1 第一行） |
| `✗ ✓ ✓` | [2,3] | 1 号锁定；2、3 之间可互换 |
| `✓ ✗ ✓` | {1} / {3} | 两段都只有 1 个成员 ⇒ 都不动（不能挤动中间的已执行成员） |
| `✗ ✗ ✓` | [3,3] | 只能追加新工单，不能动 3 号 |

### 3.4 插队豁免：单个工单 + 原因必填 + 可撤销

- `bypass=True` 时 `bypass_reason` 必填（`ReleaseBatchItem.save()` 已有校验，Phase 0 落的）；
- 豁免**只对该工单生效**，不影响同批次其它成员；
- 看板顶部显示「有 N 个插队工单」；
- 撤销 = 再点一次（`bypass=False` 且清空原因），留痕记 `unbatch`。

### 3.5 通知：复用既有通道，不新建通道

按设计稿 §5.4，新增 `notify_for_release_batch(event)`，在 `sql/notify.py` 里：

- 新增 `EventType.RELEASE_BATCH`；
- 新增 `ReleaseBatchEvent` 载荷（标题 / 正文 / 收件人 / 抄送 / 组 / 批次 / 工单）；
- `LegacyRender.render_release_batch()` 渲染成 `LegacyMessage`；
- **钉钉群机器人 / 飞书机器人 / 企微群机器人 / 邮件 / 钉钉个人 / 飞书个人 / 企微个人 / 通用 webhook 全部沿用既有 sender**，一个通道都没新建。

三个事件（设计稿 §5.4 原表）：

| 事件 | 通知内容 | 收件人 |
|------|----------|--------|
| 顺序被调整 | 「批次 X 的执行顺序已调整：wf#153 从第 4 位移到第 3 位（原因）」 | 成员工单提交人（主送）+ 批次创建人（抄送） |
| 工单被卡 | 「批次 X 的 wf#152 未执行：顺序未满足，应先执行 wf#150」 | 该工单提交人（主送）+ 批次创建人（抄送） |
| 定时到点被卡 | 「批次 X 的 wf#152 定时执行未执行：顺序未满足…」 | 同上 |

通知失败**绝不影响业务动作** —— 调序 / 插队本身已经落库，通知只是附加动作，异常一律 try/except 吞掉并记 ERROR 日志。

### 3.6 通知开关：独立配置项 `release_batch_notify_enabled`（默认开）

设计稿 §5.4 写的是「复用现有 `notify_phase_control` 思路：批次相关通知独立成一个阶段位，可在系统配置里单独开关；默认开」。

落地时选的是**独立 SysConfig 项**而不是 `notify_phase_control` 里的一个阶段位，理由：

- `notify_phase_control` 的语义是「多选一关闭」，一旦系统里已经设过这个值（例如 `Apply,Pass,Execute`），
  新加的阶段位**默认是关的** —— 与「默认开」直接冲突；
- 平台配置页的保存逻辑是 `SysConfig.replace()`：**先 purge 全部配置项，再按表单重建**。
  任何**没有出现在配置页表单里**的配置项，都会在管理员保存配置时被删掉。
  ⇒ 想让这个开关活得久，就必须让它出现在配置页表单里。

所以：在 `common/templates/config.html` 的系统设置区加一个独立开关（key = `release_batch_notify_enabled`），
未设置时按 **开** 处理（`sql/views.py` 的配置视图把默认值注入成 `"true"`）。

> 这是与设计稿措辞的一处**有意偏差**（阶段位 → 独立配置项），理由如上。

### 3.7 中止批次 / 变更卡点强度

Phase 1 的卡点提示语里已经告诉用户「可把批次策略切为 permissive」——但那时**没有界面能切**。
Phase 2 补上这两个写操作（`change_releasebatch` 权限），否则提示语指向的操作不存在。
两者用到的字段（`is_aborted` / `abort_reason` / `abort_time` / `policy`）与操作类型（`abort` / `policy_change`）
在 Phase 0 的模型里就已经留好，**本阶段无模型变更、无数据库迁移**。

## 4. 落地偏差说明

| # | 设计稿/规划的写法 | 本阶段的落地 | 原因 |
|---|-------------------|---------------|------|
| 1 | §5.4「独立成一个阶段位」 | 独立 SysConfig 项 `release_batch_notify_enabled` | 见 §3.6：放进 `notify_phase_control` 会与「默认开」冲突 |
| 2 | §5.1「未开始 / 进行中 / 已执行」三档 | 落到「目标成员所在的连续可重排段」 | 见 §3.3：三档描述需要一个可执行、可校验的判定 |
| 3 | §5.2 只提「锁批次行」 | 锁批次行 + 锁成员行（`select_for_update`） | 只锁批次行时，成员行仍可能被并发写；两把锁一起拿，顺序固定为批次→成员，不会死锁 |
| 4 | §6.2 看板用 Element UI | 沿用 Bootstrap 3（与 Phase 1 看板一致） | `base.html` 只引 Bootstrap3 + jQuery；Element UI 留给 Phase 3 的 `sqlworkflow.html`（该页本来就是 Element UI） |
| 5 | §5.4 三个通知事件 | 同三个事件 | 「加成员 / 移除成员」不发通知（设计稿没列），避免噪音 |
| 6 | §3.5 不变式 #3「已 executing/finish/exception 的成员顺序锁定」 | `is_locked()` 额外纳入 `workflow_abort`；并**新增** `is_seq_locked()` | 已终止的工单同样不该被拖动顺序（它的位置是别人等待的依据）。另：原 `is_locked()` 同时被看板用来决定"是否隐藏「去执行」按钮"，而排队中/定时执行中的工单其实还能点执行 ⇒ 两种"锁定"必须分开，用 `is_seq_locked()` 管调序控件、`is_locked()` 管执行按钮 |

## 5. 验证

### 5.1 单测（134 dev，pytest）

| 文件 | 项数 | 结果 |
|------|------|------|
| `tests/test_release_batch_reorder.py` | **29** | **全过**（加成员 4 / 调序 7 / 移除 2 / 插队 2 / 中止与策略 3 / 事务原子性 1 / 通知 4 / 视图端点 6） |
| 回归（慢查 6 个文件 + Phase 0/1 的 3 个文件） | 247 | **全过**（上线批次改动没影响既有功能） |
| **合计** | **276** | **276 passed / 0 failed** |

**关于全量套件里的 7 项失败**（`tests/test_dingtalk_person_notifier.py` 5 项 +
`tests/test_dingtalk_oa_integration.py` 2 项）：
报错落在**钉钉 OA 扩展**内部（`select_related('workflow')` 字段不存在、`ext_group_dingtalk_auditor`
外键约束），与上线批次无关。已做 **A/B 对照**证明：把 `sql/notify.py` 换回 **git HEAD 版本**
（Phase 2 之前）再跑同样两个文件，**失败的是同样的 7 项** ⇒ 属**既有失败**，非本次引入。
（对照用 `scripts/_git_show.py` 取 HEAD 版本，测完已恢复 Phase 2 版本。）

### 5.2 端到端真跑（134 dev，真实 HTTP 打运行中的 gunicorn + 真实 DB + 真实通知通道）

脚本 `scripts/_e2e_134_phase2.py`（一次性，不入库），以 `archery` 用户跑 `manage.py shell`，
真实登录 → 真实 POST 各写端点 → 真实读库核对。

> **通知怎么验的**：把平台**既有**的通用 webhook 通道（`sql.notify:GenericWebhookNotifier`，
> 本来就在 `ENABLED_NOTIFIERS` 里）临时指向 E2E 进程内的本地 HTTP 监听器 ⇒
> **运行中的 gunicorn 进程**真的把通知 POST 出来 ⇒ 监听器收到载荷 = 通知真的发出去了。
> 这同时证明了"复用既有通道"这件事本身 —— 没有为批次新建任何通道。

**结果：PASS 36 / FAIL 0**

| # | 断言 | 实测 |
|---|------|------|
| B0 | 登录成功 | `/authenticate/` HTTP 200 + `status=0` |
| B1 / B1b | 加入工单 ⇒ 追加到队尾；连续加 3 个 ⇒ seq = 2,3,4（队首是已锁定成员） | `[(1,10294), (2,10291), (3,10292), (4,10293)]` |
| B2 | 重复加入同一工单 ⇒ 拒绝并提示所在批次 | 302 + `?err=该工单已属于上线批次…` |
| B3 / B3b | 加入工单（超管可见）⇒ 成功；撤销后 seq 仍连续 | seq 回到 `[1,2,3,4]` |
| B4 / B4b | 调序（移到第 2 位）⇒ 302 + 成功提示；seq 仍连续 1..N | `[(1,10294), (2,10293), (3,10291), (4,10292)]` |
| **B5 / B5b** | **★ 调序通知经既有 webhook 通道真实发出** | 收到 1 条 `event=reordered`；正文含批次名 / `wf#10288` / 原因「E2E 客户要求」 |
| B6 / B6b | 调到第 1 位（**越出可重排段**）⇒ 拒绝；顺序没变 | 302 + `?err=目标顺序 1 超出可调整范围（2..4）…` |
| B7 / B7b | 调序**已开始**的成员 ⇒ 拒绝；其 seq 没被挤动 | 302 + `?err=…已经开始执行，顺序已锁定…`；locked 仍为 1 |
| B8 / B8b | 插队**原因为空** ⇒ 拒绝；`bypass` 仍为 False | 302 + `?err=插队豁免必须填写原因。` |
| B9 | 插队带原因 ⇒ `bypass=True` 且原因落库 | `bypass=True reason=E2E 客户催` |
| B10 / B10b | 看板页 200 且顶部显示插队计数；含调序控件与插队按钮 | HTTP 200，含「1 个插队工单」「置顶」「插队」「加入工单」 |
| B11 | 撤销插队 ⇒ `bypass=False` 且原因清空 | `bypass=False` |
| B12 / B12b / B12c | 移除成员 ⇒ 302 + 成功提示；**剩余成员整段重排（seq 连续）**；被移除的确实没了 | `[(1,10294), (2,10293), (3,10292)]` |
| B13 / B13b | 留痕含 `add_item` / `reorder` / `bypass` / `unbatch` / `remove_item`；reorder 留痕记了前后位置 | 11 条留痕；`before=4 after=2` |
| B14 | 顺序未满足执行 ⇒ 被拦（错误页含批次名 + **工单状态未变**） | HTTP 200，`status=workflow_review_pass`（未入队） |
| **B15 / B15b** | **★ 被卡通知经既有 webhook 通道真实发出** | 收到 1 条 `event=blocked`；正文含批次名 / `wf#10292` / 「应先执行 wf#10294」 |
| B16 / B17 / B18 | 变更卡点强度 ⇒ permissive 落库；中止原因为空 ⇒ 拒绝；中止带原因 ⇒ `is_aborted=True` | 均符合预期 |
| B19 | 留痕与成员都在（数据未丢） | 成员 3 / 留痕 12 |

### 5.3 残留检查与日志

| 项 | 结果 |
|----|------|
| 批次 / 成员 / 留痕 / 工单 / 工单内容 / E2E 用户 / E2E 实例 | **全部 0** |
| 临时 webhook 配置项（`generic_webhook_url`） | **0**（跑完已还原） |
| gunicorn 日志近 40 分钟 `Traceback` 计数 | **0** |
| 平台真实数据（`release_batch` 三张表总数） | 0 / 0 / 0（该功能在 dev 上还没有真实业务数据，本次全部是 E2E 造的） |

## 6. 踩坑记录

### 6.1 ★ `Model.delete()` 会把实例的 pk 置 `None` ⇒ "删完再过滤"会**过滤不掉**已删对象

**现象**：移除批次中间的一个成员后，剩余成员的 `seq` **一个都没变**（删掉 2 号，3 号还是 3 号）。

**根因**：Django 的 `Model.delete()` 在删完之后会执行 `setattr(instance, pk.attname, None)`。
于是代码里

```python
item.delete()
rest = [m for m in members if m.id != deleted_id]   # ← deleted_id 是删除前的 id
```

里 `item.id` 已经是 `None` 了，而 `None != deleted_id` **成立** ⇒ 已删成员没被过滤掉 ⇒
`rest` 里仍然有它 ⇒ 整段重排时它占着一个位置，后面的人序号一个都不用动 ⇒ **静默失效**。

**修法**：**先算"剩下的成员"，再删**。

```python
deleted_id = item.id
rest = [m for m in members if m.id != deleted_id]   # 先算
item.delete()                                        # 再删
_resequence(rest)
```

**为什么值得记**：这个 bug 不报错、测试若只断言"删除成功"就发现不了；
是端到端真跑里逐条核对 `seq` 才暴露出来的。**凡是"先改集合再删对象"的代码都要警惕这一点。**

### 6.2 工单状态的显示名走 i18n，断言不能写字面量

`workflow.get_status_display()` 在 dev 上返回的是**中文**（如「执行中」），
不是 `workflow_executing`。写断言时按字面量断言会假失败。
⇒ 断言改用稳定的那部分（错误文案里的「已审批通过」与工单号）。

### 6.3 平台配置页的保存逻辑会 **purge 掉没进表单的配置项**

`common/config.py::SysConfig.replace()` 是「先 `purge()` 删掉**全部**配置项，再按表单 `bulk_create` 重建」。
⇒ 任何**没有出现在 `common/templates/config.html` 表单里**的配置项，
管理员点一次「保存」就没了。
⇒ 想让自定义配置活得久，**必须把它加进配置页表单**（本阶段的 `release_batch_notify_enabled` 就是这么做的）。

### 6.4 `notify_phase_control` 的语义是「多选一关闭」，新阶段位默认是**关**的

既有代码里是 `"Execute" in sys_config.get("notify_phase_control").split(",") if ... else True` ——
即**配了值就只发配了的阶段**，没配才全发。
所以把批次通知做成 `notify_phase_control` 的一个新阶段位，在系统已经设过这个值的环境里
**默认是关的**，与设计稿「默认开」直接冲突。
⇒ 改用独立配置项 `release_batch_notify_enabled`（未设置 ⇒ 视为开），并在配置页给出显式开关。

### 6.5 造「已开始」的成员不能走 `add_member`

`add_member` 本来就该拒绝状态不是「已审批通过」的工单（设计稿 §5.5）——
所以测"已开始的成员不能调序"时，**夹具必须直接建成员**（`ReleaseBatchItem.objects.create`），
否则夹具自己就先抛 `BatchOperationError`，测的就不是想测的东西了。

### 6.6 造「越界调序」必须把锁定成员放在**队首**

可重排段是"连续可重排成员"构成的段。如果批次里全是未开始的成员，**整段都可调**，
"越界调序"这个场景根本造不出来（第一次跑 E2E 就是这样：4 条断言失败，其中 3 条是场景没造对）。
⇒ 端到端夹具要先把一个"已开始"的成员**直接放在队首**，后面的未开始成员才被切成 `[2..N]`。

### 6.7 并发控制的锁顺序：先批次行、后成员行

整段重排要锁**批次行**（本批次所有写操作的唯一入口）→ 再锁成员行。
顺序固定 ⇒ 两个并发调序不会交叉持锁 ⇒ 不会死锁。
（若直接锁成员行，成员行数多且锁顺序不定，反而是死锁温床。）

## 7. 风险与后续

- **110 prod 零改动**：本阶段所有代码只在 134 dev 验证，发布仍属 Phase 4，需逐项授权。
- **`sql` app 既有迁移漂移**仍未处理（Phase 1 已记）：本阶段**无模型变更** ⇒ 不新增迁移，不触碰漂移。
- **Phase 4 发布前仍需单独确认** prod 库有没有 `sqlexportworkflow.group_id/group_name` 等列
  （prod 的 `sql` app 0001 是残缺 stub，state 里没有 `permission` 模型，禁用 `AlterModelOptions`）。
- **Phase 3**（工单列表页两列 + 批次筛选）待开工，与本阶段互不重叠，可直接做。
- **Phase 4 建议 Phase 2 + Phase 3 一起上 prod**：Phase 2 提供了调序 / 插队能力，
  若 prod 上只有 Phase 1（能拦不能调），被卡的用户没有自救手段。
- **并发强度的上限**：当前只验证了"单事务 + 锁批次行"的正确性，**未做真正的并发压测**
  （两个用户同时点调序）。锁语义上是安全的（批次行串行化），但真并发下的表现建议在 Phase 4 冒烟时补一轮。
- **`release_batch_notify_enabled` 默认开**：上线到 prod 后，如果平台**没配**任何通知通道，
  通知会因为"通道未配置"被既有 `should_run()` 跳过（行为正确、不报错）；
  若已配钉钉/邮件，则调序与被卡会**真的发出去** —— prod 启用前建议先确认收件人范围。
