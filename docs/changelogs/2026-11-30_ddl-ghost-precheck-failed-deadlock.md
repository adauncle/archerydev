# gh-ost 两个相邻尾巴：precheck_failed 死锁「立即执行」+ 全走 INSTANT 时 native 记录是假状态

> 日期：2026-11-30
> 类型：bugfix（UI 状态 / 分流副作用）
> 影响模块：`sql/views.py`、`sql/templates/detail.html`、`sql/extensions/ddl_gh_ost/views.py`、`sql/extensions/ddl_gh_ost/templates/ddl_gh_ost/progress.html`
> 关联：`docs/changelogs/2026-11-30_ddl-instant-shape-gate-multicolumn.md`（形态门修复，本次是其直接后果的收尾）

---

## 1. 症状

形态门修复（`b5ee39c`，已上 110 prod）把大表多列 ADD COLUMN 判成走原生 INSTANT 之后，
暴露了两个相邻的尾巴。

### 尾巴 1：预检失败的工单永远没有「立即执行」按钮，且连取消都点不到

`sql/views.py:1314-1321` 把 `precheck_failed` 算进 active：

```python
has_active_ghost_task = any(
    t.status in ("queued", "running", "cut_over", "precheck_failed") for t in ghost_tasks
)
```

`is_can_execute = can_execute(...) and not has_active_ghost_task` ⇒ 按钮消失。

问题在于 `precheck_failed` 的语义是**「死在预检阶段」**，不是「在跑」：
没有 gh-ost 进程、没有 PID、`started_at` 为空，它**永远不会自己动**。

更糟的是出口也被堵死：

| 出口 | 后端 | 前端按钮 |
|---|---|---|
| 取消 gh-ost task | `cancel` 端点只拦 `is_terminal`（success/failed/cancelled/rolled_back），`precheck_failed` **能取消** | `progress.html:176` 条件是 `status in "running,cut_over,queued"` → **按钮不显示** ❌ |
| 重跑预检后重试 | `retry` 端点有完整的重跑预检逻辑（DBA-bug-54） | status 白名单只有 `("failed","cancelled")` → **被拒** ❌ |

⇒ 用户陷入死锁：按钮没有、取消点不到、重试被拒。工单永远卡在审核通过。

触发路径：lazy auto-enable 建的 task 预检没过（表不存在 / 磁盘不足 / binlog 非 ROW /
落点只读 / ENGINE 非 InnoDB / 表被改名等）—— **与业务 SQL 无关，纯粹是环境问题**。

### 尾巴 2：全部走 INSTANT 时，页面上的「小表原生 ALTER 执行结果」是假状态

smart 模式下，小表 ALTER 记录写在 `wf.native_alter_results`，由
`_trigger_native_alters()` 执行 —— 而它**只在 gh-ost 的 `start` 端点里被调用**。

形态门修好后，「一条 ALTER 加几列的末尾加列」会被整体判成 INSTANT：

- 不建 gh-ost task ⇒ 没有 `start` 端点 ⇒ `native_alter_results` 里的记录**永远 pending**
- 但 `_enable_ghost_for_workflow` 仍然会把它写进 `wf.native_alter_results`
- 页面照常渲染「小表原生 ALTER 执行结果 N 条（待执行）」+「已加入小表原生 ALTER 队列 · 提交后会自动跑原生 ALTER」绿条

⇒ 绿条承诺「提交后会自动跑原生 ALTER」，实际上**永远不会自动跑**。
真实执行路径是工单页的「立即执行」按钮（普通工单执行链路），跟这条绿条毫无关系。

顺带一个次生风险：`has_native_alter=True` 会让 `can_enable_ghost=False`，
「启用 gh-ost」按钮不显示（DBA-bug-13 的防循环守卫）。但如果按上面的思路改成
「没有 ghost task 时不写 native_alter_results」，`has_native_alter` 就会变 False，
「启用 gh-ost」按钮会重新出现 —— 而点了它还是判成 INSTANT、不建 task ⇒ **新的循环点**。

---

## 2. 根因

| # | 根因 | 位置 |
|---|---|---|
| 1 | `precheck_failed` 被当成「在跑」 | `sql/views.py:1314-1321` |
| 2 | progress 面板的取消按钮条件漏了 `precheck_failed` | `ddl_gh_ost/templates/ddl_gh_ost/progress.html:176` |
| 3 | retry 端点 status 白名单漏了 `precheck_failed`；`not task.precheck_passed` 拦截把 precheck_failed 挡在「重跑预检」逻辑之前 | `ddl_gh_ost/views.py` retry |
| 4 | 没有 gh-ost task 时仍然写 `native_alter_results` | `ddl_gh_ost/views.py::_enable_ghost_for_workflow` |
| 5 | `can_enable_ghost` 没有 `not enable_gh_ost` 守卫 | `sql/views.py:1339-1347` |

---

## 3. 修法

### 改动 1：`precheck_failed` 不再算 active（`sql/views.py`）

- `has_active_ghost_task` / `active_ghost_tasks` 移除 `precheck_failed`
- 新增 `precheck_failed_ghost_tasks` / `has_precheck_failed_ghost_task` 两个上下文
- ⇒ 「立即执行」按钮回来，工单不再死锁

### 改动 2：工单页显示预检失败告警块（`sql/templates/detail.html`）

precheck_failed 存在时，在 gh-ost 面板上方显示红色告警块：

- 逐条列出失败的预检项（`name` + `message`）
- 失败项是 `table_type`（ENGINE 非 InnoDB / ROW_FORMAT=Compressed）时**额外标红**：
  这类表走普通 ALTER 同样会锁表重建，必须先修正表引擎/行格式
- 给出两个出口：① 在下方进度面板点「重新预检并重试」② 点「取消迁移」解除阻塞后走「立即执行」

> 安全兜底：预检 6 项里只有 `table_type` 失败时普通 ALTER 才有锁表风险
> （磁盘/权限/binlog/落点只读/表不存在 这些失败时普通执行只会报错，不会锁表）。

### 改动 3：progress 面板补按钮（`ddl_gh_ost/templates/ddl_gh_ost/progress.html`）

- 「取消迁移」按钮条件加 `precheck_failed`
- 新增「重新预检并重试」按钮（`status == "precheck_failed"` 时显示），调 `/gh_ost/retry/<id>/`

### 改动 4：retry 端点放开 `precheck_failed`（`ddl_gh_ost/views.py`）

- status 白名单 `("failed", "cancelled")` → `("failed", "cancelled", "precheck_failed")`
- `not task.precheck_passed` 的拦截对 `precheck_failed` 放行
  （它本来就该走下面 DBA-bug-54 的「重跑预检」逻辑 —— 预检失败的正解就是重跑）

### 改动 5：没有 ghost task 时不写 native 队列（`ddl_gh_ost/views.py`）

- `_enable_ghost_for_workflow`：`if small_alters:` → `if small_alters and created_tasks:`
- ⇒ 全部走 INSTANT 时 `native_alter_results` 为空，页面不再出现假状态表格和绿条

### 改动 6：`can_enable_ghost` 加 `not enable_gh_ost` 守卫（`sql/views.py`）

- `enable_gh_ost=True` 说明提交人已经申请过 gh-ost，lazy auto-enable 已经处理过，
  再显示「启用 gh-ost」按钮点了也是白点（改动 5 之后会形成循环点）
- ⇒ 按钮只在**提交人没勾 gh-ost** 时显示（DBA 兜底路径），语义更准确

### 改动 7：存量工单防御（`sql/templates/detail.html`）

- 「小表原生 ALTER 执行结果」表格块 + 「已加入小表原生 ALTER 队列」绿条块
  都加 `and has_ghost_task` 条件
- ⇒ 修复前已经写入 native 记录的存量工单，页面也不会再显示"待执行"的假状态

### 不改动的部分

- `AFTER` / `FIRST` 仍不走原生（口径不变）
- gh-ost 的 `queued` / `running` / `cut_over` 仍是 active，「立即执行」仍被挡住（防双 ALTER）
- Doris 跨库同步路线不受影响

---

## 4. 验证

> 环境：134 dev（`172.20.2.134`，`/opt/archery/prod`，端口 9003）—— 唯一真跑场地。
> 110 prod 在产品负责人当轮授权后于 18:01~18:02 发布，复验见 §5.2。

### 4.1 单测 —— 29/29 通过

新增 `tests/test_ddl_ghost_precheck_failed_deadlock.py`（29 项），覆盖 A~H 八组：

| 组 | 覆盖点 |
|---|---|
| A | `precheck_failed` 不算 active → 「立即执行」按钮回来 |
| B | 告警块出现 + 列出失败预检项 + `table_type` 额外标红（且**只有** `table_type` 才提示锁表） |
| C | `queued` / `running` / `cut_over` 仍然挡住按钮（防双 ALTER 不能被修坏）+ 混合场景 |
| D | 无 ghost task 时不渲染 native 表格 / 绿条；有 ghost task 时正常渲染 |
| E | `enable_gh_ost=True` 时不显示「启用 gh-ost」按钮（防循环点）；没勾时 DBA 兜底按钮仍在 |
| F | `retry` 放行 `precheck_failed` → 重跑预检；仍不过是转回 `precheck_failed` + 明确原因 |
| G | `queued` / `running` / `cut_over` / `success` 仍 409；`failed` / `cancelled` 仍可重试 |
| H | progress 面板 `precheck_failed` 出「重新预检并重试」+「取消迁移」；`queued` 仍是「启动 gh-ost」 |

跑法：

```bash
python scripts/_pytest134.py "tests/test_ddl_ghost_precheck_failed_deadlock.py" --reuse-db
# 29 passed in 21.64s
```

### 4.2 134 dev 端到端 —— 19/19 通过（A/B 对照）

脚本：`scripts/_e2e_precheck_deadlock_134.py`（真工单 + 真实例 + 真模板渲染，走 Django test client 全 WSGI 栈）。

**改动后：19/19 通过**

| 断言 | 结果 |
|---|---|
| E1 ★ `precheck_failed` 工单详情页出现「立即执行」按钮（死锁解除） | ✅ |
| E2a~E2d 告警块出现 + 列出 `table_type` 失败原因 + 标红锁表提示 + 给出两个出口 | ✅ |
| E3 ★ 进度面板有 `retryBtn` + `cancelBtn`，重试按钮打到 `/gh_ost/retry/` | ✅ |
| E4 ★ `queued` 工单详情页**无**「立即执行」按钮（防双 ALTER 不回归） | ✅ |
| E5a~E5c 存量 native 记录 + 无 ghost task → 详情页**无** native 表格 / **无**绿条 | ✅ |
| E6a~E6d `retry` 端点：预检重跑不过 → 409 + task 保持 `precheck_failed` + 明确原因；预检通过 → 200 + task 转 `running` | ✅ |
| E7 清理干净（工单 / ghost task 归零） | ✅ |

**改动前（A/B 对照）：7/19 通过 —— 故障被完整复现**

把 134 dev 上的 4 个文件换回改动前版本（md5 校验：`sql/views.py` = `81340117…`、`detail.html` = `edbaab88…`、
`ddl_gh_ost/views.py` = `637939c6…`、`progress.html` = `0bb831c2…`），跑**同一套**脚本：

| 断言 | 改动前 | 现象 |
|---|---|---|
| E1 ★ | ❌ | 「立即执行」按钮**消失** —— 死锁复现 |
| E2a~E2d | ❌ | 告警块完全没有，用户看不到任何原因 |
| E3 ★ | ❌ | 进度面板**既无 retryBtn 也无 cancelBtn** —— 取消也点不到 |
| E5b | ❌ | 「已加入小表原生 ALTER 队列」绿条照常显示 —— 假状态复现 |
| E6a | ❌ | `retry` 被白名单拒：`当前状态 precheck_failed，只能重试 failed/cancelled` |
| E6b~E6d | ❌ | 预检不重跑、`precheck_passed` 不刷新、`retry` 永远 409 |

⇒ 改动前 **死锁的三条路（执行 / 取消 / 重试）全被堵死**，改动后三条路全部打开，且互不掩盖。

### 4.3 全仓回归 —— 零回归

```bash
python scripts/_pytest134.py "tests/" --deselect tests/test_sql_inspect_tasks.py --reuse-db
```

- 改动前基线：**705 passed / 7 failed**（712 项）
- 改动后：**734 passed / 7 failed**（741 项）= 基线 712 + 新增单测 29
- 7 个 failed 与改动前**逐条一致**，全部是钉钉 OA 线既有夹具 bug
  （`ext_group_dingtalk_auditor` 外键 1452，resource_group_id=25 不存在），与本次改动无关：
  - `tests/test_dingtalk_oa_integration.py::test_dingtalk_driver_start_success_writes_running`
  - `tests/test_dingtalk_oa_integration.py::test_reconcile_force_fallback_after_3_failures`
  - `tests/test_dingtalk_person_notifier.py::TestDingdingPersonNotifierRouting::`（5 项）

⇒ **零回归**。

---

## 5. 上线记录

### 5.1 134 dev（已完成）

| 项 | 值 |
|---|---|
| 部署路径 | `/opt/archery/prod` |
| 备份锚点 | `/opt/archery/prod/_bak_precheck_deadlock_20261130/`（改动前 4 个文件 + `new/` 子目录放新版，用于 A/B 还原） |
| 覆盖文件 | `sql/views.py`、`sql/templates/detail.html`、`sql/extensions/ddl_gh_ost/views.py`、`sql/extensions/ddl_gh_ost/templates/ddl_gh_ost/progress.html` |
| md5（部署后） | `b4cbe499cafbd2d72cc9089b02ec0a73` / `cbbb69d35299fd383646759fe936e306` / `849a6e58558e5fbd2653099d4e32da1e` / `fe8d32c279dbd4022223e4e01e4e1117` |
| 属主 / 权限 | `archery:archery` 664 |
| 重启 | `archery-prod-gunicorn`（9003，4 workers）+ `archery-prod-qcluster`，双服务 `active` |

### 5.2 110 prod（已发布，2026-11-30 18:01~18:02）

> 产品负责人当轮明确授权「上生产」后执行。

| 项 | 值 |
|---|---|
| 部署路径 | `/dbdata/archery_v114_c9236a0` |
| 备份锚点 | `/dbdata/archery_v114_c9236a0/_bak_precheck_deadlock_20261130/`（`cp -a` 保留原属主/权限/时间戳） |
| 覆盖文件 | `sql/views.py`、`sql/templates/detail.html`、`sql/extensions/ddl_gh_ost/views.py`、`sql/extensions/ddl_gh_ost/templates/ddl_gh_ost/progress.html` |
| 部署前 md5（干净基线） | `81340117e79e3d179f481bce8430ddb4` / `edbaab88b90cec0ec3218de069a15312` / `637939c6aa2ba5bb0be5e0ec580fe07e` / `0bb831c20b539a1129b50a3bacc960f8` |
| 部署后 md5（双向校验一致） | `b4cbe499cafbd2d72cc9089b02ec0a73` / `cbbb69d35299fd383646759fe936e306` / `849a6e58558e5fbd2653099d4e32da1e` / `fe8d32c279dbd4022223e4e01e4e1117` |
| 属主 / 权限 | `archery:archery` 664 |
| 重启 | 18:02:49，`archery-v114-gunicorn`（9123，4 workers）+ `archery-v114-qcluster`，双服务 `active` |

**生产复验 12/12 通过**（脚本 `scripts/_precheck_deadlock_prod_verify.py`）：

- **不写生产数据**：所有临时工单 / ghost task 都在一个事务里造，结束时
  `transaction.set_rollback(True)` 整体回滚；回滚后核对 `workflow_name LIKE 'pdv%'` = 0、
  `table_name LIKE '%prod_verify%'` = 0 ⇒ 生产数据零变化
- **不连业务实例**：大表检测 `build_big_table_alert` 在进程内 mock（本次改动不涉及该路径）
- 断言：A0 详情页 200 / **A1 `precheck_failed` 出现「立即执行」按钮** / A2a~A2c 告警块 + 失败项 +
  `table_type` 标红 / **A3 `queued` 仍无「立即执行」**（防双 ALTER 不回归） /
  **A4a~A4b 存量 native 记录不再渲染表格与绿条** / **A5 进度面板 `retryBtn` + `cancelBtn`** / A6 回滚归零

**形态门不回归复验**（只读，`scripts/_shape_gate_prod_verify.py`，真实实例「物流-好慧运-变更」MySQL 8.0.43
+ 真实工单 #5156 的 6 条语句）：**6/6 全部 `use_ghost=false` / `threshold_source=instant` / `table_gate=true`**
⇒ 本次改动没有影响形态门分流。

**零副作用对账**（部署前后逐字段对比）：

| 项 | 部署前 | 部署后 | 结论 |
|---|---|---|---|
| `DdlGhostTask` 总数 | 70 | 70 | ✅ 一致 |
| ghost 状态分布 | queued 0 / running 0 / cut_over 0 / precheck_failed 0 / success 54 / failed 7 / cancelled 6 | 完全相同 | ✅ 一致 |
| `DdlSyncHistory` | 100 | 100 | ✅ 一致 |
| `DdlSyncAuditLog` | 39 | 39 | ✅ 一致 |
| wf#5156 `native_alter_results` | 5 条全 success | 5 条全 success | ✅ 一致 |
| 最新 ghost task | id 73 @16:17:48 success | id 73 @16:17:48 success | ✅ 一致 |
| `SqlWorkflow` 总数 | 5153 | 5154 | ⚠️ +1 = **业务方在部署窗口内真实提交**的工单 #5166「好慧运上线需要初始化sql数据」（wyh @18:04:05），非演练残留 |

**部署后日志**：`archery-v114-gunicorn` + `archery-v114-qcluster` 自 18:00 起
**0 条** error / traceback / exception / critical。

**回滚命令**（如需回退）：

```bash
cd /dbdata/archery_v114_c9236a0
cp -a _bak_precheck_deadlock_20261130/sql/views.py sql/views.py
cp -a _bak_precheck_deadlock_20261130/sql/templates/detail.html sql/templates/detail.html
cp -a _bak_precheck_deadlock_20261130/sql/extensions/ddl_gh_ost/views_dir/views.py sql/extensions/ddl_gh_ost/views.py
cp -a _bak_precheck_deadlock_20261130/sql/extensions/ddl_gh_ost/templates/ddl_gh_ost/progress.html sql/extensions/ddl_gh_ost/templates/ddl_gh_ost/progress.html
systemctl restart archery-v114-gunicorn && systemctl restart archery-v114-qcluster
```

---

## 6. 踩坑

1. **`precheck_failed` 不是「在跑」，是「死在预检阶段」** —— 把终态含义的状态塞进 active 列表，
   会让「有活动任务」的守卫把工单永久锁死。
2. **出口要和状态一起设计** —— 后端 `cancel` 支持 `precheck_failed`，前端按钮条件却漏了，
   前后端不一致就把用户堵死了。⇒ 修状态守卫时，**逐条核对「这个状态下用户还剩几条出路」**。
3. **「队列」必须有消费者** —— `native_alter_results` 只被 `start` 端点消费，
   没有 ghost task 时它就是永远 pending 的死数据，写进去只会误导页面。
4. **移除一个守卫前要检查连带** —— 把 `native_alter_results` 改成不写，
   `has_native_alter` 就变 False，「启用 gh-ost」按钮会重新出现 ⇒ 必须补 `not enable_gh_ost` 守卫，
   否则修掉一个循环点又造出另一个。
5. **134 dev 跑 pytest 必须加 `--reuse-db`** —— `settings.py` 把测试库名固定成 `test_archery`，
   不加 `--reuse-db` 时 pytest-django 会 DROP + CREATE；134 dev 的 MySQL 8.0.22 装了
   `connection_control` 插件（`connection_control_min_connection_delay=600000` ms = 10 分钟），
   建库过程里新开的连接被**延迟 600 秒**，表现为 pytest 挂在建库阶段、CPU 时间不涨、像死锁。
   判据：MySQL `information_schema.PROCESSLIST` 里那条连接 `command=Connect`、
   `state=Waiting in connection_control plugin`。
   ⇒ **不要**去调 connection_control 参数或改 dbops 账号权限（134 dev 的 MySQL 与
   DolphinScheduler / SeaTunnel 共用，属「除目标组件外一律不许变更」范围）。
6. **Django 的 `JsonResponse` 没有 `.json()` 方法**（那是 requests / DRF 的），
   且中文默认 `ensure_ascii=True` 被转成 `\uXXXX` ⇒ 断言必须
   `json.loads(resp.content.decode("utf-8"))["error"]`。
7. **单测里跑 `detail()` 必须隔离 lazy auto-enable** —— 视图渲染时若
   `enable_gh_ost=True` + `status=workflow_review_pass` + 无 ghost task，会真调
   `_enable_ghost_for_workflow()` 去连实例跑 6 项预检。⇒ monkeypatch
   `ghost_views._enable_ghost_for_workflow` + `table_risk.build_big_table_alert`，
   并把实例指向不可达端口（`127.0.0.1:1`）让漏网连接立刻 refused。
8. **生产上做「造数据验证」必须显式 `transaction.set_rollback(True)`** ——
   `with transaction.atomic():` 块**正常结束会提交**！只在块尾写一句「待会回滚」是假的，
   临时工单会真留在生产库。⇒ 回滚标记要显式打，且回滚后再查一次计数核对归零。
9. **生产 `SqlWorkflow.workflow_name` 长度上限短**（约 50 字符）——
   演练工单名带长前缀会 `Data too long for column 'workflow_name'`（1406），
   临时 tag 用短前缀（如 `pdv-`）。
