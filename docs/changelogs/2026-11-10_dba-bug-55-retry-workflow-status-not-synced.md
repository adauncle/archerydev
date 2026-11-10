# gh-ost 重试成功后工单仍停在「执行异常」（DBA-bug 55）

**日期**: 2026-11-10
**作者**: mavis
**关联 commit**: 与本文件同 commit 提交 —— `fix(sql): gh-ost 重试后工单状态不同步 —— retry 要把工单拉回执行态`
**关联工单**: 110 prod wf#5059「联合承运运单表新增索引」（DdlGhostTask #62）
**根因类别**: 代码 bug（retry 路径漏了工单状态重置）

## 1. 现象

DBA-bug 54 修复发布到 110 prod 后，业务方点「重试」，gh-ost **真跑成功了**：

| 核验项 | 结果 |
|---|---|
| `SHOW INDEX FROM hly_platform.waybill_union_carrier` | `idx_project_id (project_id)` **已落地** ✅ |
| `SHOW CREATE TABLE` | `KEY idx_project_id (project_id)` 在位；业务 COMMENT / `utf8mb4_bin` / ROW_FORMAT 全部保留 ✅ |
| 行数 | **205,233**（改前基线 205,224，+9 为期间业务正常写入，无丢失）✅ |
| 影子表残留 | 无（`_gho` / `_del` / `_ghc` 全清）✅ |
| `DdlGhostTask #62` | `status = success` ✅ |

**但工单状态是错的**：

| 字段 | 实际值 | 应该是 |
|---|---|---|
| `SqlWorkflow #5059.status` | **`workflow_exception`** | `workflow_finish` |
| `SqlWorkflow #5059.finish_time` | **2026-11-10 10:17:24**（上次失败那一刻） | 成功那一刻 |
| `DdlGhostTask #62.current_stage` | `copying` | `done`（详见 DBA-bug 56） |
| `DdlGhostTask #62.progress_pct` | `86` | `100`（详见 DBA-bug 56） |

⇒ **DDL 成功了，业务方看到的却是「执行异常」**。

## 2. 根因

### 2.1 首次执行路径：工单会被置成 `workflow_executing`

`sql/utils/execute_sql.py:29`：

```python
SqlWorkflow(id=workflow_id, status="workflow_executing").save(update_fields=["status"])
```

工单执行 → 工单进 `workflow_executing` → gh-ost task 跑 → poller 终态 → 同步回 `workflow_finish`。

### 2.2 失败后：工单停在 `workflow_exception`

poller 把失败的 task 终态化时，同步把工单置成 `workflow_exception`。
这是**上次失败留下的终态**。

### 2.3 重试路径漏了工单状态 —— 真正的 bug

`sql/extensions/ddl_gh_ost/views.py:retry()` 只重置了 **task**（status / started_at / ghost_pid / progress_*），
**没有动工单状态**。于是重试期间工单仍然是 `workflow_exception`。

### 2.4 poller 的状态守卫把同步挡掉

`sql/extensions/ddl_gh_ost/services/poller.py:272-278`：

```python
# 仅在工单处于"已审核通过待执行"或"执行中"时同步
if wf.status not in ("workflow_review_pass", "workflow_executing", "workflow_timingtask"):
    logger.info("_sync_workflow_status: skip task=%s wf=%s current_status=%s (not in expected)", ...)
    return
```

这个守卫本身是**对的**（不要打乱 `manreviewing` 这类上游状态）。
但它没料到「工单状态是上一轮失败留下的 `workflow_exception`」这种情况 ——
重试成功后 `_sync_workflow_status` 计算出的 `target = "workflow_finish"` 是对的，
却被守卫直接 `return` 掉了。

⇒ **链条**：失败 → 工单 `workflow_exception` → retry 不动工单 → poller 同步被守卫跳过 → 工单永远停在「执行异常」。

## 3. 影响

1. **业务方会重提单** —— 看到「执行异常」自然认为 ALTER 没做，再提一单同样的 DDL。
   第二次会因 `Duplicate key name 'idx_project_id'` 直接失败，把「看起来失败」变成「真的失败」。
2. **工单详情页状态错误** —— DBA/业务看到的工单状态与数据库实际状态不符。
3. **DBA-bug 9 的多 task 语义受影响** —— 一个工单里 task A 失败、task B 成功时，
   B 的成功同样会被守卫跳过（虽然最终结果恰好也是 `workflow_exception`，不产生额外错误，
   但「retry 后成功」这条主路径是彻底断的）。
4. **`finish_time` 停在失败时刻** —— 工单耗时统计失真。

## 4. 决策

修 `retry()`（把工单拉回执行态），**不动** poller 的状态守卫。

理由：守卫的存在是为了不覆盖上游状态（`manreviewing` 等），
放宽它会引入「工单因与 gh-ost 无关的原因异常、却被 gh-ost 改成 finish」的风险。
而「retry = 把工单拉回可执行状态」本来就是 retry 的应有语义。

## 5. 修法

`sql/extensions/ddl_gh_ost/views.py:retry()`：

1. **预检通过后、启动 gh-ost 前**：若 `workflow.status == "workflow_exception"`，
   置为 `workflow_executing` + 清空 `finish_time`（与首次执行路径对齐）。
2. **gh-ost 启动失败时**：把工单拉回 `workflow_exception` + 写 `finish_time`，
   否则工单会停在 `workflow_executing` 永远不动。

非 `workflow_exception` 的工单状态（如 `workflow_review_pass`）**不动** ——
守卫本来就认这些状态，不需要改。

## 6. 改动清单

| 文件 | 改动 |
|---|---|
| `sql/extensions/ddl_gh_ost/views.py` | `retry()` 重置工单状态 + 启动失败回滚工单状态 |
| `tests/test_ddl_ghost_retry_state_sync.py` | 新增 4 项单测 |

> 未改任何上游文件；改动落在 `sql/extensions/ddl_gh_ost/` 扩展内。

## 7. 验证

### 7.1 单测 A/B（134 dev，Django 5.2.16）

`tests/test_ddl_ghost_retry_state_sync.py` —— 4 项针对本 bug：

| 测试 | 断言 |
|---|---|
| `test_retry_resets_workflow_from_exception_to_executing` | 重试后工单 = `workflow_executing`，`finish_time` 清空 |
| `test_retry_start_failure_restores_workflow_exception` | 启动失败 → 工单回 `workflow_exception` |
| `test_retry_keeps_review_pass_workflow_untouched` | `workflow_review_pass` 的工单不被改动 |
| `test_sync_workflow_status_reaches_finish_after_retry` | **端到端**：retry → task 成功 → 工单真的变 `workflow_finish` |

**A/B 对照**（同一份测试，只换代码版本）：

| | 结果 |
|---|---|
| 修复前 | **3 failed** / 3 passed —— 其中 `assert 'workflow_exception' == 'workflow_finish'` **逐字复现生产现象** |
| 修复后 | **6 passed**（含 DBA-bug 56 的 2 项） |

⇒ 测试不是空断言，失败信息与生产现象一致。

### 7.2 生产侧核验（只读）

修复发布后，wf#5059 / task #62 的真跑结果见 §1（索引落地 / 205233 行无损 / 无残留）。

### 7.3 存量状态修正脚本的演练（134 dev，合成数据）

`scripts/dev_verify/_b55_fix_wf5059.py` —— 修 wf#5059 / task #62 那两行状态，
**带 4 道护栏**，任一条不成立就中止且不写任何数据：

1. task 状态必须是 `success`
2. wf 必须只挂这一个 ghost task
3. wf 状态必须是 `workflow_exception`（不覆盖别的状态）
4. ★ **目标库上索引必须真的存在**（查 `information_schema.STATISTICS`）——
   DDL 没真落地就不许把工单标成成功

134 dev 上用合成现场真跑（`archery_dev.b55_drill_t` + `idx_b55`）：

| 用例 | 结果 |
|---|---|
| **负向**：指向不存在的索引 | `FIX_ABORTED` —— 护栏拦下，状态**原样未动**（86% / copying / workflow_exception）✅ |
| **正向**：索引真实存在 | `FIX_ALL_PASS` —— task 变 `stage=done / pct=100 / rows=5/5 / eta=0`；wf 变 `workflow_finish` + `finish_time` ✅ |

演练现场已清理（合成工单/任务/测试表/临时脚本全删，134 dev 服务 active）。

## 8. 遗留与注意

1. **wf#5059 的工单状态行需要一次性修正** —— DDL 已成功落地，但 `status` / `finish_time`
   仍是失败时的值。修正脚本 `scripts/dev_verify/_b55_fix_wf5059.py` 已备好并演练通过（见 §7.3）。
   **已于 2026-11-10 14:41 获授权后在 110 prod 执行，护栏放行（目标库索引确认存在），
   wf#5059 已变 `workflow_finish`、task#62 快照已刷成 100% / done。
   发布记录见 `2026-11-10_dba-bug-55-56-push-110prod.md`。**
2. **smart 模式下 retry 不会重跑小表原生 ALTER** —— `start()` 会调 `_trigger_native_alters()`，
   `retry()` 不会。本次工单 `native_alter_results` 为空（只有大表一条），不受影响；
   但「多条语句的工单失败后重试」场景下，小表部分需要重新提交。
   **本次不修**（属于 retry 语义的设计范围问题，另立任务）。
3. **本次只覆盖 ghost task** —— rebuild task 无关联工单，不受影响。

## 9. 关联文件

- `sql/extensions/ddl_gh_ost/views.py` —— `retry()` 工单状态重置
- `sql/extensions/ddl_gh_ost/services/poller.py` —— `_sync_workflow_status()` 状态守卫（**本次不改**，仅加注释说明）
- `sql/utils/execute_sql.py` —— 首次执行路径把工单置 `workflow_executing` 的地方
- `tests/test_ddl_ghost_retry_state_sync.py` —— 4 项单测
- 前序 changelog：`2026-11-10_dba-bug-54-ghost-proxy-port-to-replica.md`（本 bug 由它的验收暴露）
