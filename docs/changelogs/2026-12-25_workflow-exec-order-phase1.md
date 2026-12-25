# 上线工单顺序（上线批次）· Phase 1 —— strict 卡点 + 只读看板 + 详情页区块

> 日期：2026-12-25
> 类型：feat（新增功能）
> 关联设计：`docs/designs/2026-12-18_workflow-exec-order-design.md`（§4 卡点规则 / §6 页面设计 / §7 权限）
> 关联规划：`docs/designs/2026-12-18_workflow-exec-order-dev-plan.md`（§3 Phase 1 交付物与验收）
> 架构图：`docs/designs/2026-12-18_workflow-exec-order-diagram.html`（结构与流向的权威图，与本阶段同 commit 更新）
> 上一阶段：`docs/changelogs/2026-12-25_workflow-exec-order-phase0.md`（数据模型 + 迁移 + app 骨架）

---

## 1. 这一阶段解决什么

Phase 0 只把"上线批次"的数据结构搭起来了（批次 / 成员 / 留痕三张表），**顺序本身还管不住**。
本阶段把 Phase 0 的数据真正接到工单执行链上：

1. **顺序卡点**（本阶段的核心价值）：工单属于某个批次时，顺序不对就**执行不了**，
   拦截话术必须明确告诉 DBA「该先执行 wf#xxx」，而不是只说一句"顺序不对"；
2. **只读看板 + 新建批次**：批次有了对外入口（Phase 1 若只有卡点没有入口，DBA 被拦后无处可去）；
3. **工单详情页区块**：在工单旁边挂上批次上下文（我的顺序 / 上一个 / 下一个 / 看板链接）。

> **零侵入是本阶段的底线**：不建批次 = 行为与改动前**完全一致**（见 §6 用例 C）。

## 2. 卡点契约

```python
check_gate(workflow) -> GateResult
```

| 返回 | 条件 | 行为 |
|------|------|------|
| `PASS` | 不在批次 / 前置成员全部 `workflow_finish` / 功能未启用 | 放行，行为与现在完全一致 |
| `PASS_NOTE` | `bypass=True`（插队豁免）/ 批次已中止 / 策略为 `warn` | 放行 + 标注原因 |
| `BLOCK` | 存在未完成的前置成员（strict 下） | 拦截 + 报「该先执行 wf#xxx」 |

**强度三档**（批次级可配，默认 `strict`）：

| 策略 | 规则 |
|------|------|
| `strict`（默认） | 前置成员必须**全部** `workflow_finish` 才放行 |
| `permissive` | 前置成员只要**不在执行中**就放行（已失败 / 已取消的前置允许跳过） |
| `warn` | 只提示不拦截（横幅 + 说明），允许强行执行 |

## 3. 两个拦截点

| 拦截点 | 位置 | 被卡时的行为 |
|--------|------|--------------|
| ① **人工**（`mode=auto` 与 `mode=manual` **同拦**） | `sql/sql_workflow.py::execute`，插在 `can_execute` / `on_correct_time_period` **之后**、`mode` 分支**之前** | 返回错误页（原因 + 该先执行谁 + 看板链接）；**工单状态不变、不入队、不删定时任务** |
| ② **定时 / 队列** | `sql/utils/execute_sql.py::execute`，插在 `select_for_update()` + 状态校验**之后**、置 `workflow_executing` **之前** | 不执行 + 标 `workflow_exception` + 写执行结果说明 + 写 Audit 日志；**不 raise** |

### 3.1 为什么 `manual`（线下手工执行）也要卡

`mode=manual` 会**直接把工单状态置为 `workflow_finish`**（补记"已线下执行完"）。
不拦它 ⇒ 被卡住的工单点一下「已手动完成」就变成 `finish` ⇒ **把后续所有工单一并解锁** ⇒ 卡点形同虚设。
⇒ `auto` / `manual` 共用同一个卡点；确实需要线下执行的，走插队豁免（Phase 2）。

### 3.2 为什么定时到点被卡**不 raise**

`execute_sql.execute` 是 django-q 任务的入口。若在此 `raise`，django-q 会把任务标记为失败，
`execute_callback` **不会回写** ⇒ 工单状态永远停在 `workflow_timingtask` ⇒ DBA 看不到任何提示。
⇒ 被卡路径在 `execute` 内**自行收尾落库**（状态 + 执行结果 + Audit），然后正常返回。

> **已知副作用**：正常返回 ⇒ django-q 认为任务成功 ⇒ 触发 `execute_callback` ⇒ 该 hook 发现状态不是
> `workflow_executing` 而抛一次错 ⇒ django-q 任务列表里出现一条 failed 记录。
> 这是**无害**的（状态与结果已在 `execute` 里落库，正确性不受影响），设计稿 §4.5 已拍板接受。

### 3.3 校验顺序（不泄露批次信息）

**先** `can_execute`（权限）/ `on_correct_time_period`（时间窗），**再**顺序卡点 ⇒
权限不过时，页面不会泄露"这个工单在某个批次里"。

## 4. 文件落位

### 4.1 新增（都在 `sql/extensions/release_batch/` 内，app 隔离）

| 文件 | 作用 |
|------|------|
| `services/__init__.py` | services 包 |
| `services/gate.py` | **卡点判定核心**：`check_gate` + 三档强度 + 异常顺序检测 + 开关旁路 |
| `services/board.py` | 看板 / 详情页区块的取数：可见范围判定、成员打码、批次上下文 |
| `views.py` | 只读看板列表页 / 批次看板页 / 新建批次 |
| `urls.py` | 3 个端点 |
| `templates/release_batch/list.html` | 批次列表 |
| `templates/release_batch/detail.html` | 批次看板 |
| `migrations/0002_releasebatch_perm.py` | 幂等补建 4 个权限码 |

### 4.2 上游文件改动（4 个，均加 `## CUSTOM-MODIFIED` 注释头）

| 文件 | 改动 |
|------|------|
| `sql/sql_workflow.py` | `execute()` 主卡点（`mode` 分支之前） |
| `sql/utils/execute_sql.py` | `execute()` 二次防线 + 定时到点被卡的收尾 |
| `sql/views.py` | `detail()` 往 context 里加批次区块数据 |
| `sql/templates/detail.html` | 工单详情页「上线批次」区块 + 卡点提示条 |
| `sql/models.py` | `Permission.Meta.permissions` 加 4 个权限码 |
| `common/templates/base.html` | 菜单项 |
| `archery/settings.py` | 功能总开关 |
| `archery/urls.py` | 路由 include |

### 4.3 测试

| 文件 | 覆盖 |
|------|------|
| `tests/test_release_batch_gate.py` | 卡点判定（8 个场景）+ 两个拦截点 |
| `tests/test_release_batch_views.py` | 看板列表 / 看板页 / 新建批次 / 权限 / 可见范围与打码 |

## 5. 权限

新增 4 个权限码，落在 `sql` app（与既有 `menu_slowquery` 同套路，ContentType 仍是 `sql | permission`）：

| 权限码 | 名称 | 用途 |
|--------|------|------|
| `sql.menu_releasebatch` | 菜单 上线批次 | 左侧菜单入口 |
| `sql.view_releasebatch` | 查看上线批次 | 批次列表页 + 批次看板页 |
| `sql.add_releasebatch` | 新建上线批次 | Phase 1 的「新建批次」 |
| `sql.change_releasebatch` | 调整上线批次 | Phase 2 的加成员 / 调序 / 插队 / 中止（权限码本阶段先建好） |

**可见范围**（设计稿 §7，落在 `services/board.py`）：

- 超管 / 审计员（`sql.audit_user`）：全量；
- 有 `sql.sql_review` 或 `sql.sql_execute_for_resource_group`：看**本组**（按批次**主组**判定）；
- 其他人：只看**自己创建**的批次；
- 批次**允许跨组**收工单；跨组成员工单在看板上**按该工单自身权限打码**（无权查看的成员只显示工单号与状态）。

## 6. 开关（两个，别搞混）

| 开关 | 默认 | 管什么 |
|------|------|--------|
| `CUSTOM_RELEASE_BATCH_ENABLED` | **off** | **功能总开关**：看板路由 + 菜单 + 卡点。off ⇒ 整套功能不生效（110 prod 保持现状） |
| `CUSTOM_RELEASE_BATCH_GATE_ENABLED` | **on** | **卡点旁路**（救火通道）：只旁路顺序卡点，其它功能不受影响 |

> 卡点的实际生效条件 = `CUSTOM_RELEASE_BATCH_ENABLED` **且** `CUSTOM_RELEASE_BATCH_GATE_ENABLED`。
> 理由：卡点一旦拦住工单，DBA 必须有地方去调顺序 —— **只开卡点不开看板**会让人无路可走。
> 救火路径：**只**改 `CUSTOM_RELEASE_BATCH_GATE_ENABLED=false` + 重启 gunicorn 与 qcluster ⇒ 卡点整体旁路，
> 批次数据仍保留，恢复后改回 `on` 再重启即可。

## 7. 与设计稿的偏差（3 处，均为落地时的实际情况）

| # | 设计稿写法 | 实际落地 | 原因 |
|---|-----------|---------|------|
| 1 | 被卡时写 `error_message` | 写 **`SqlWorkflowContent.execute_result`**（ReviewSet 的 `errormessage`）+ **Audit 日志**（`operation_info`） | `SqlWorkflow` **没有** `error_message` 列（查过 `sql/models.py`：该模型只有 `status` / `finish_time` 等，无错误说明字段）。平台里"执行错误说明"的落点就是 `execute_result`，两处都写 ⇒ 工单日志页签与执行结果都能看到 |
| 2 | 看板用 Element UI | 看板用 **Bootstrap 3** | `common/templates/base.html` 引入的是 **Bootstrap 3 + jQuery**，**没有** Element UI（Element UI 只在 `sql/templates/sqlworkflow.html` 那类页面里用）。服务端渲染的 Django 模板页与 `sql/templates/detail.html`、gh-ost 面板保持同一套栈，不引新框架；Phase 3 的工单列表页两列仍按原计划走 Element UI |
| 3 | 「环检测」 | **真实环检测（DFS）+ 重复顺序号检测 + 前置已失败检测** | `seq` 是全序时，"前置集合"恒为 `seq` 更小者 ⇒ **数学上不可能出现互相等待**。真正会让人卡死的现实场景是：① 前置工单已 `workflow_exception` / `workflow_abort`（strict 下后续工单被永久拦住）；② 并发调序写出重复 `seq`。三者都做了检测并给出对应的话术（见 §8） |

## 8. 拦截话术

**strict 被拦**（单行，`error.html` 直接渲染）：

> 该工单属于上线批次「会员中心 v2 上线」，当前顺序 3/8；前面还有 2 个工单未完成：wf#150（顺序 1）、wf#151（顺序 2）；请先完成它们，或到批次看板（/release_batch/detail/12/）调整顺序。

**附加提示**（按检测结果追加）：

| 检测到 | 追加话术 |
|--------|---------|
| 前置工单已失败 / 已中止 | 前置工单 wf#150 已失败或已中止，strict 卡点会持续拦住后续工单；可把批次策略切为 permissive，或对该工单使用插队豁免 |
| 批次内顺序号重复 | 检测到批次内存在重复顺序号（并发调整顺序导致），请重新调整顺序 |
| 顺序互相等待（环） | 检测到顺序互相等待，请调整顺序或用插队豁免解开 |

**详情页区块**额外显示：所属批次 / 我的顺序 / 上一个 / 下一个 / 看板链接；已插队显示橙色提示"已插队，可直接执行"。

## 9. 验证（134 dev 端到端，真跑）

### 9.1 单测（134 dev，pytest）

| 文件 | 项数 | 结果 |
|------|------|------|
| `tests/test_release_batch_gate.py` | 21 | **全过**（卡点判定 10 + 两个拦截点 8 + 顺序异常检测 3） |
| `tests/test_release_batch_views.py` | 12 | **全过**（列表页 / 看板页 / 新建批次 / 权限 / 可见范围 / 跨组打码） |
| 慢查 7 个文件 + Phase 0 | 219 | **全过**（回归无影响） |
| **合计** | **252** | **252 passed / 0 failed** |

### 9.2 端到端真跑（真实 HTTP 打运行中的 gunicorn + 真实 django-q 队列/worker）

脚本 `scripts/_e2e_134_phase1.py`（一次性，不入库），在 134 dev 上以 `archery` 用户跑
`manage.py shell`，真实登录 → 真实 POST `/execute/` → 真实读库核对。

| 分段 | 结果 |
|------|------|
| **主用例（A / C / D + 看板 + 详情页）** | **PASS 16 / FAIL 0** |
| **用例 B（定时到点被卡，真实 django-q Schedule）** | **PASS 5 / FAIL 0** |
| **用例 E（卡点旁路开关）** | **PASS 2 / FAIL 0** |
| **残留检查** | **PASS 1 / FAIL 0** |

**逐条证据**

| # | 断言 | 实测 |
|---|------|------|
| A0 | 登录成功 + 会话已登录 | `/authenticate/` 返回 `{"status":0,"msg":"ok"}`；`/index/` 跳 `/sqlworkflow/`（不跳登录页） |
| A1 | 批次列表页 200 且含批次名 | ✅ HTTP 200 |
| A2 | 批次看板页 200，含 3 个成员与顺序 | ✅ |
| A3 | 看板显示「下一个该执行」= 第一个未完成成员 | ✅ wf#10279（顺序 1） |
| A4 | 工单详情页有「上线批次」区块 + **红色**卡点提示条 | ✅ 含「我的顺序 3/3」 |
| A5 | 错序执行（mode=auto）被拦 | ✅ 页面出现「前面还有 2 个工单未完成」 |
| A6 | 话术给出「该先执行谁」 | ✅ 同时列出 wf#10279 / wf#10280 |
| A7 | **被拦后工单状态不变** | ✅ 仍是 `workflow_review_pass`（不是 queuing / finish） |
| A8 | **被拦后没有入队** | ✅ django-q 无该工单任务 |
| D1 | **线下手工执行（mode=manual）同样被拦** | ✅ 同样出现拦截话术 |
| D2 | manual 被拦后状态不变 | ✅ 状态未变、`finish_time` 为空（**没有**变成 `workflow_finish`） |
| A9 | **调序后放行**（模拟 Phase 2 的整段重排：seq 1↔3 互换） | ✅ 302 跳详情页，不再是拦截页 |
| A10 | 放行后工单被置 `workflow_finish`（manual 语义） | ✅ |
| A11 | mode=auto 在顺序满足时也放行 | ✅ 状态变 `workflow_queuing`（说明过了卡点） |
| C1 | **零侵入**：不在批次的工单行为与改动前完全一致 | ✅ 302 放行 + `workflow_finish` |
| B1 | 定时任务到点后状态离开 `workflow_timingtask` | ✅（真实 django-q Schedule 到点触发） |
| B2 | 被卡后状态 = `workflow_exception` | ✅ |
| B3 | 执行结果写明「顺序未满足」与应先执行谁 | ✅ 原文：`顺序未满足：该工单属于上线批次「rb_p1_e2e 上线批次-timing」，当前顺序 2/2；前面还有 1 个工单未完成：wf#10277（顺序 1）；请先完成它们，或到批次看板（/release_batch/detail/7/）调整顺序。` |
| B4 | 工单日志有「执行结束/异常」记录且写明原因 | ✅ `执行结果：顺序未满足：…` |
| B5 | **没有真的执行** | ✅ 执行结果的 `stagestatus` = 「顺序未满足，未执行」（无引擎报错 / 无执行行） |
| E1 | **旁路后同样的错序执行放行** | ✅ 302（开关 `CUSTOM_RELEASE_BATCH_GATE_ENABLED=False` + 重启 gunicorn/qcluster） |
| E2 | 旁路后工单被置 `workflow_finish` | ✅ 说明卡点确实没拦 |
| — | **A/B 对照**：同一份数据、同一路径 | ✅ 开关 **off ⇒ 放行**；开关 **on ⇒ 拦截**（复跑主用例 16/16 仍全过） |
| — | **残留检查** | ✅ 工单 / 批次 / 成员 / 留痕 / 假实例 全部归 0；django-q 排期与任务记录无残留 |
| — | dev 健康检查 | ✅ `/login/` 200、`/release_batch/list/` 302（未登录跳登录页）、gunicorn 日志近 30 分钟 **0 条 traceback** |

### 9.3 迁移与开关（dev）

- `migrate release_batch` ⇒ `release_batch.0002_releasebatch_perm` 应用成功，
  幂等建了 4 个权限码（`sql.menu_releasebatch` / `view_releasebatch` / `add_releasebatch` / `change_releasebatch`）；
- dev `.env` 新增 `CUSTOM_RELEASE_BATCH_ENABLED=True`（原件已备份 `.env.bak_phase1_20261225_180451`）；
- 期间用 `CUSTOM_RELEASE_BATCH_GATE_ENABLED=False/True` 切换做用例 E，**已恢复为 True**；
- `sql` app 的历史漂移迁移（`0009_*`）在 dev 上**不存在**，本阶段也没生成（权限迁移放在 `release_batch` app）。

## 10. 已知副作用与遗留

| # | 事项 | 说明 |
|---|------|------|
| 1 | django-q 的 failed 任务记录 | 设计稿假设「被卡时 django-q 任务列表会多一条 failed 记录」。**dev 上观察不到** —— `Q_CLUSTER.save_limit=0`（不落任务记录）。正确性不受影响：状态与结果已在 `execute` 里落库。prod 的 `save_limit` 若非 0，会出现那条无害的 failed 记录 |
| 2 | `sql` app 的**既有迁移漂移**仍在 | `makemigrations` 仍会顺带给 `sql` app 生成 `0009_*`。本阶段的权限迁移**没有**放进 `sql` app（放 `release_batch.0002`）规避撞名。**Phase 4 发布 prod 前要单独确认 prod 库有没有那些列** |
| 3 | 批次被卡**没有通知** | 通知在 Phase 2 落地；Phase 1 先靠 Audit 日志 + 详情页可见 |
| 4 | 加成员 / 移除成员 / 调序 / 插队豁免 / 中止批次 | **Phase 2** |
| 5 | 工单列表页两列 + 批次筛选 | **Phase 3** |
| 6 | 110 prod | **零改动**（Phase 4 才发布） |

## 11. 踩坑记录（本次实测踩到的）

### 11.1 ★ 路由表是**导入期**建好的 ⇒ 单测改设置来不及生效

- **现象**：单测里把 `settings.CUSTOM_RELEASE_BATCH_ENABLED` 置 True，闸点仍返回 `PASS`（应当 `BLOCK`）。
- **根因**：`archery/urls.py` 里的 `if getattr(settings, "CUSTOM_RELEASE_BATCH_ENABLED", False): urlpatterns += [...]`
  在**模块导入时**执行 ⇒ settings 早已导入（改不动），urlpatterns 也不会重建。
  在 `tests/conftest.py` 的 `pytest_configure` 里设 `os.environ` 也**来不及**（pytest-django 更早 import 了 settings）。
- **修法**：
  1. 闸点判定在**调用时**读设置 ⇒ 单测用 pytest-django 的 `settings` fixture（autouse）置 True 即可；
  2. 路由改用**测试专用 URLConf** `sql/extensions/release_batch/urls_test.py`（复用真实 `archery.urls` 再把 release_batch 挂上去），
     单测用 `settings.ROOT_URLCONF` 指过去 ⇒ 模板里的 `{% url %}` 也能反解。
  3. 真实路由（`archery/urls.py` 那段 include）由 **dev 端到端真跑**验证 —— 单测验证不了"导入期建表"这件事。

### 11.2 ★ `items.first()` 两次调用拿到的是**两个不同实例** ⇒ 改的状态没保存

- **现象**：测试里 `done.items.first().workflow.status = "workflow_finish"` 再
  `done.items.first().workflow.save(...)` ⇒ 库里状态没变（仍是 `workflow_review_pass`），
  派生状态因此停在 `pending`，页面列表被状态筛掉 ⇒ 断言"批次名不在页面里"。
- **根因**：两次 `items.first()` 是两次查询、两个 `ReleaseBatchItem` 实例、两个 `SqlWorkflow` 实例；
  改的是**前一个**的内存值，保存的是**后一个**（还带着旧值）⇒ 白改。
- **修法**：先 `item = done.items.first()`，再 `item.workflow.status = ...; item.workflow.save(...)`（同一个实例）。
- **泛化**：**凡是"改关联对象属性再保存"，必须用同一个实例**，别把取对象和改对象拆成两次查询。

### 11.3 ★ `SqlWorkflow` 没有 `error_message` 列

- **现象**：设计稿 §4.5 要求"工单状态 → `workflow_exception`；`error_message` 写明…"，
  但 `sql/models.py` 的 `SqlWorkflow` 只有 `status` / `finish_time` 等字段，**没有** `error_message`。
- **修法**：平台里"执行错误说明"的落点是 `SqlWorkflowContent.execute_result`（执行回调也是写它）
  ⇒ 被卡路径写 `execute_result`（ReviewSet 的 `errormessage`）+ 写 Audit 日志（`operation_info`），
  两处都写 ⇒ 工单日志页签与执行结果都能看到。话术前缀「顺序未满足：」以贴合设计稿措辞。

### 11.4 ★ 403 错误页渲染链会掐断 MySQL 连接（dev 环境既有行为）

- **现象**：单测打 403 路径时报 `MySQLdb.OperationalError: (2006, '')` + 事务被打成 broken。
- **对照**：同款 perm 守卫对**上游** `ddl_sync` 做同样测试，行为完全一样 ⇒ **dev 环境既有行为**，非本次引入
  （见 `docs/changelogs/2026-12-22_slowquery-phase1-l1-l2-report.md` §⑥）。
- **修法（测试侧）**：权限用例改成**直接调被装饰的 view 函数**并断言抛 `PermissionDenied`，不走 403 错误页渲染链。

### 11.5 ★ `sql` app 的迁移漂移会撞名 ⇒ 权限迁移放 `release_batch` app

- **现象**：`sql` app 有既有漂移（`sqlexportworkflow.group_id` 等列是 10 月手工脚本入库的，迁移状态没记）
  ⇒ `makemigrations` 会生成 `sql/0009_alter_permission_options_...`。
- **修法**：本次新增的 4 个权限码迁移放在 **`release_batch.0002_releasebatch_perm`**（RunPython 幂等建 `auth_permission` 行，
  ContentType 仍用 `sql | permission`），依赖钉在既有 `sql.0008` 上 ⇒ **完全不碰 `sql` app 的迁移序列**，也不会撞名。
  （沿用 `sql/migrations/0008_v0_slowquery_analyzer_perm.py` 的成熟写法：只用 RunPython、**不用** AlterModelOptions，
  因为 prod 的 `sql` app 0001 是残缺 stub，state 里没有 `permission` 模型。）

