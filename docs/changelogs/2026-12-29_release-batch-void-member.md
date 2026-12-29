# 上线批次 —— 作废成员（人工终止的工单）语义修正

> **日期**：2026-12-29
> **功能**：修正「工单被人工终止后重提」这一路径下，批次对作废工单的一整套处理
> **关联**：
> - `docs/designs/2026-12-18_workflow-exec-order-design.md` §3.4 / §3.5 / §4.1 / §4.3 / §5.5 / §10
> - `docs/changelogs/2026-12-29_release-batch-delete.md`（Phase 7 删除批次）
> - `docs/changelogs/2026-12-29_workflow-exec-order-phase6.md`（成员资格放宽到「审批中」）
> **影响范围**：仅 `sql/extensions/release_batch/`（本项目自有 app）+ 设计稿 / 架构图 / 使用手册。
> **不涉及**模型、迁移、权限码、路由、上游文件。
> **生产环境**：**零改动** —— 本轮只在 134 dev 验收，生产发布未授权。

---

## 1. 症状

用户在 134 dev 上手工验证时反馈（2026-12-29）：

> 人工终止重提的工单：
> 1. 点击移除：wf#10368 已经开始执行，顺序已锁定，不能移出批次。
> 2. 上线批次状态显示有异常

现场（批次 26「20261229」，主组 9）：

| seq | 工单 | 工单状态 | 说明 |
|---|---|---|---|
| 1 | wf#10306「测试」 | `workflow_manreviewing`（审批中） | |
| 2 | wf#10368「测试2」 | `workflow_abort`（**人工终止**） | 15:05:54 发起，终止后由 wf#10369 重提 |
| 3 | wf#10369「测试2」 | `workflow_manreviewing`（审批中） | 15:07:26 重提 |

## 2. 根因

**一处根因，七处症状**：批次里**已被人工终止的工单**（`workflow_abort`）被当成了"活着的成员"。

`workflow_abort` 的业务含义是**这张单作废了** —— DBA 填错了/不做了，主动终止，然后**重新提交**一张新单。
作废的单在批次里应该等同于"不在批次里"，但当前所有派生口径都把它算成了活成员：

| # | 位置 | 症状 | 后果 |
|---|---|---|---|
| 1 | `reorder.remove_member` | 移除被拒，报「wf#10368 已经开始执行，顺序已锁定，不能移出批次。」 | **报错与事实不符** —— 这张单从未执行过，是人工终止；用户被卡住，作废单永远留在批次里 |
| 2 | `models.derive_status` | 批次状态显示「有异常」（红底 badge） | 批次其实正常（终止的那张已重提），状态误报 |
| 3 | `models.progress` | 进度 `0/3 已完成` | 作废单算进分母 ⇒ 进度永远收不了口 |
| 4 | `models.next_item` | 「当前应执行」可能把作废单推上来 | wf#10306 完成后，wf#10368 会被推成"下一个该执行" ⇒ DBA 去执行一张作废的单 |
| 5 | `gate.check_gate` | strict 卡点下**作废单永久拦住后续工单** | **最严重**：wf#10369 永远执行不了；逃生口只有"切 permissive"或"给一张已终止的单插队豁免"，两者都不合理 |
| 6 | `detail.html` 执行列 | 作废单的「执行」列显示「已执行」 | 措辞误导（它没执行过，是被终止的） |
| 7 | `detail.html` 批次操作列 | 作废单仍显示「插队」按钮 | 给一张作废的单插队豁免毫无意义 |

> 第 5 条是设计遗留：`gate.py` 的文件头把 `workflow_exception` 与 `workflow_abort` 并列为
> 「已失败 / 已中止」，一并按"永久挡住后续"处理。
> 但**执行异常**与**人工终止**是两件事：
>
> | | 业务含义 | 该不该挡后面的单 |
> |---|---|---|
> | `workflow_exception`（执行异常） | 跑了但失败 —— 要人处理 | **挡**（现状保留） |
> | `workflow_abort`（人工终止） | 主动放弃、重提新单 —— 这张单作废了 | **不挡**（本轮修正） |

## 3. 修法：把「作废」提升为一等语义

新增一个统一判定 —— **作废成员** = 其工单已被**人工终止**。

```python
# ReleaseBatchItem
def is_void(self):
    """该成员对应的工单是否已被**人工终止**（作废）。

    作废的工单在批次里等于"不在批次里"：不挡后面的卡点、不计进度、
    不影响批次状态、不会被推成「下一个该执行」——
    但仍允许手动移出批次（它占着顺序位）。
    """
```

各口径的改法：

| 口径 | 改前 | 改后 |
|---|---|---|
| 可移出批次 | ✗「已经开始执行，顺序已锁定」 | **✓ 允许** |
| 可调序 | ✗ | ✗（作废的单不需要位置 —— 保持） |
| 挡卡点（strict / permissive / warn） | ✗ 永久挡住 | **✓ 不挡** |
| 计批次状态 | 算「有异常」 | **不算** |
| 计进度分母 | 算 | **不算**（分母 = 有效成员数） |
| 被推成「下一个该执行」 | 会 | **不会** |
| 看板「执行」列 | 「已执行」 | **「已终止」** |
| 看板「插队」按钮 | 显示 | **隐藏**（只留「移除」） |
| `workflow_exception`（执行异常） | 挡 + 算异常 + 计进度 | **全部保持现状** |

### 3.1 代码落点

| 文件 | 改动 |
|---|---|
| `sql/extensions/release_batch/models.py` | 新增 `ReleaseBatchItem.is_void()`；`item_status_counts()` 拆出 `effective` / `void` 计数；`derive_status()` / `progress()` 用有效成员数；`next_item()` 跳过作废成员 |
| `sql/extensions/release_batch/services/reorder.py` | 新增 `is_removable()`（可移出）与 `is_movable()`（可调序）**分开**；`remove_member()` 改用 `is_removable()`，并按状态给准确报错文案 |
| `sql/extensions/release_batch/services/gate.py` | 前置成员的「未完成」集合排除作废成员（三档强度共用这一处） |
| `sql/extensions/release_batch/services/board.py` | `member_view()` 带出 `void` 标记 |
| `sql/extensions/release_batch/views.py` | 列表页 / 看板页：进度用有效成员数；带出作废成员数 |
| `sql/extensions/release_batch/templates/release_batch/detail.html` | 执行列「已终止」；作废单隐藏插队控件；新增作废成员提示条 |
| `sql/extensions/release_batch/templates/release_batch/list.html` | 进度单元格标注「另有 N 个已终止」 |

### 3.2 报错文案按状态说准

`remove_member` 原来只有一句话："wf#x 已经开始执行，顺序已锁定，不能移出批次。"
对一张**从未执行**、只是被人工终止的工单，这句话是错的。本轮拆成按状态分别说：

| 状态 | 文案 |
|---|---|
| 排队中 / 定时执行中 / 执行中 | 「wf#x 正在执行中，不能移出批次。」 |
| 已完成 | 「wf#x 已执行完成，它的上线顺序记录要保留，不能移出批次。」 |
| 执行异常 | 「wf#x 执行异常，请先处理异常或中止整个批次。」 |
| **人工终止（作废）** | **不再拒绝** —— 可移出 |

### 3.3 进度口径

批次头部原来显示「进度 0/3 已完成」—— 分母含作废单，永远凑不齐。改后：

- 分母 = **有效成员数**（不含作废）；
- 看板与列表页在有作废成员时追加说明：「另有 N 个工单已人工终止，不计入进度，建议移出批次」。

> 顺序位置的分母（`当前应执行：wf#x（顺序 1/3）`、删除确认里的「含 N 个工单」）
> **仍然是全部成员数** —— 作废成员确实占着 `seq` 位置，移出后才会整段重排。

## 4. 不做的事

| # | 项 | 原因 |
|---|---|---|
| 1 | **工单被终止时自动把它移出批次** | 会静默改变批次内容与顺序；终止可能是误操作（万一要恢复）；且要挂钩上游终止流程。自��移出 + 看板提示 + 一键「移除」已经够用 |
| 2 | 把 `workflow_exception` 也改成不挡 | 执行异常要人处理，挡是对的 —— 与「主动放弃」不是一回事 |
| 3 | 给作废成员加「恢复」入口 | 超出本轮范围；作废成员可移出即可，重提走的是新工单 |

## 5. 验证（134 dev 真跑）

> 环境：134 dev（`172.20.2.134`，`/opt/archery/prod`，gunicorn 9003）—— 唯一真跑场地。
> 全部证据来自**真实 HTTP 打运行中的 gunicorn:9003**。

### 5.1 单元测试

| 范围 | 结果 |
|---|---|
| `tests/test_release_batch_void_member.py`（**新增**） | **17 passed** |
| release_batch 全量（9 个测试文件） | **181 passed**（Phase 7 基线 164 + 本轮 17） |

新增用例逐条对应上面的症状与边界：

| 用例 | 钉住什么 |
|---|---|
| `test_void_member_can_be_removed` | 作废成员能移出批次，工单本身还在 |
| `test_void_member_not_movable` | 可移出与可调序**分开**（作废的不可调序） |
| `test_running_member_still_not_removable` | 正在跑的仍不能移出 |
| `test_remove_refuse_message_is_accurate` | 报错文案按状态说准，不是一律「已经开始执行」 |
| `test_void_member_does_not_block_gate` | 作废前置**不挡**卡点 |
| `test_exception_member_still_blocks_gate` | **边界**：执行异常仍挡 |
| `test_pending_member_still_blocks_gate` | **边界**：审批中仍挡（Phase 6 语义不变） |
| `test_void_member_does_not_make_batch_exception` | 批次状态不是「有异常」 |
| `test_exception_member_still_makes_batch_exception` | **边界**：执行异常仍算「有异常」 |
| `test_void_member_excluded_from_progress` | 进度分母不含作废（total=3 / effective=2 / void=1） |
| `test_finished_batch_with_void_member_is_finished` | **边界**：有效成员都完成 ⇒ 批次「已完成」 |
| `test_next_item_skips_void_member` | 「下一个该执行」跳过作废单 |
| `test_board_shows_terminated_not_executed` | 看板执行列显示「已终止」而非「已执行」 |
| `test_board_void_member_has_no_bypass_control` | 作废单不给插队控件 |
| `test_board_warns_about_void_members` | 看板给作废成员提示条 |
| `test_list_page_progress_excludes_void` | 列表页进度分母不含作废 + 标注已终止数 |
| `test_remove_void_member_writes_log` | 移出作废成员照常写 `remove_item` 留痕 |

### 5.2 真实 HTTP 验证

> ⚠️ 破坏性验证（真移除成员）只在**专用测试批次** `rb_void_测试批次`（id=65）、
> 专用账号 `rb_void_bot`、专用工单 `rb_void_wf1~3` 上做。
> 用户自己的批次与工单只做**只读**断言。

**27 项断言，失败 0 项：**

| 断言 | 结果 |
|---|---|
| 列表页：测试批次那一行进度是 `0/2 已完成`（分母不含作废） | PASS |
| 列表页：同一行标注「1 个已终止」 | PASS |
| 看板：批次状态是「待执行」**不是**「有异常」 | PASS |
| 看板：进度 `0/2 已完成` + 头部「1 个已终止」 | PASS |
| 看板：有作废成员提示条（含「人工终止」「不计入进度」） | PASS |
| 作废行：执行列显示「已终止」，**不再显示**「已执行」 | PASS |
| 作废行：**不给插队控件**（只留「移除」） | PASS |
| 「当前应执行」有值，且**不是**那张作废单 | PASS |
| 真移除：返回 302，**没有错误提示**，成功提示「已把 wf#10371 移出批次，剩余成员顺序已重排。」 | PASS |
| 移除后：不再有「不可插队」的行、进度仍 `0/2`（有效成员没少）、不再提示作废、状态仍「待执行」 | PASS |
| 用户自己的批次 id=26 仍在 | PASS |

> **过程中的一段插曲**：第一次跑 HTTP 验证时，断言"用户的批次 id=13 / id=42 仍在"失败 ——
> 查库发现这两个批次**已经不在了**，留痕 id=109 / id=110 显示操作人是 `archery`（用户本人的超管账号），
> 时间 15:06:19 / 15:06:24 ⇒ **是用户自己用刚上线的「删除批次」功能删掉的**（随后 15:06:34 把工单重新加回了批次 26）。
> 本轮**不做任何恢复** —— 用户的显式操作优先于本项目此前的还原。

### 5.3 全仓回归（`pytest tests/`）

**8 failed / 2 skipped** —— 与 Phase 7 的基线**逐条一致**
（7 条钉钉 OA 既有夹具 bug + 1 条 `test_probe_403_upstream.py` 既有缺陷），**本轮无新增回归**。

### 5.4 残留清零

| 断言 | 结果 |
|---|---|
| Z1 验证用测试批次残留 = 0 | PASS |
| Z2 验证用测试工单残留 = 0 | PASS |
| Z3 验证用测试实例残留 = 0 | PASS |
| Z4 验证用测试留痕残留 = 0 | PASS |
| Z5 验证用账号已停用（并改随机密码） | PASS |
| Z6 用户的批次 id=26 仍在 | PASS |
| Z7 用户的 wf#10306 / wf#10368 / wf#10369 都在 | PASS |

## 6. 关联文件

- `sql/extensions/release_batch/{models,views}.py`
- `sql/extensions/release_batch/services/{reorder,gate,board}.py`
- `sql/extensions/release_batch/templates/release_batch/{list,detail}.html`
- `tests/test_release_batch_void_member.py`
- `docs/designs/2026-12-18_workflow-exec-order-{design.md,design.html,diagram.html}`
- `docs/manuals/2026-12-28_release-batch-usage.html`
