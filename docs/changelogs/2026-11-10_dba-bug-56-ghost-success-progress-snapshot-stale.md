# gh-ost 成功后进度页还显示「86% / copying」（DBA-bug 56）

**日期**: 2026-11-10
**作者**: mavis
**关联 commit**: 与本文件同 commit 提交 —— `fix(sql): gh-ost 成功终态刷新进度快照 —— 别让成功任务停在 86%`
**关联工单**: 110 prod wf#5059 / DdlGhostTask #62
**根因类别**: 代码 bug（终态收尾漏刷进度字段）

## 1. 现象

DBA-bug 54 修复后 task #62 在生产真跑成功，但任务详情页显示的是**上一次心跳的快照**：

| 字段 | 实际值 | 应该显示 |
|---|---|---|
| `DdlGhostTask #62.status` | `success` ✅ | success |
| `DdlGhostTask #62.current_stage` | **`copying`** | `done` |
| `DdlGhostTask #62.progress_pct` | **`86`** | `100` |
| `DdlGhostTask #62.progress_rows_copied / total` | **`177000 / 205233`** | `205233 / 205233` |
| `DdlGhostTask #62.progress_eta_seconds` | 非 0 | `0` |

页面表现（`sql/templates/detail.html` 的 ghost task 表格 + `progress.html` 进度面板）：

- 进度百分比大字：**86%**（下面却写着「成功」）
- 当前阶段：**copying**
- 已复制/总行：**177000 / 205233**

⇒ 看着像「跑到一半就停了」，与「已完成」自相矛盾。

## 2. 根因

`sql/extensions/ddl_gh_ost/services/poller.py:_finalize_task()` 只写了三个字段：

```python
task.status = new_status
task.finished_at = timezone.now()
task.error_message = ...
```

**从不刷新 `progress_*` 字段**。这些字段的写入只发生在 `poll_loop()` 的心跳循环里，
而心跳循环的最后一轮读到的还是复制中途的日志行（gh-ost 退出得非常快，
poller 在进程死亡分支直接调 `_finalize_task`，没来得及解析最后几行）。

⇒ 进度字段停在最后一次心跳的值上。

### 2.1 为什么只有部分页面显示错

| 页面 | 写法 | 结果 |
|---|---|---|
| `task_list.html:214-216` | `{% if t.status == "success" %}` 特判 → 写死 100% | ✅ 正确 |
| `progress.html:113/134/141/147` | 直接吐 `task.progress_pct` / `task.current_stage` | ❌ 86% / copying |
| `detail.html:271` | 直接吐 `{{ t.progress_pct }}%` | ❌ 86% |

⇒ **同一个 task 在任务列表看着是 100%，点进详情却是 86%** —— 典型的自相矛盾。

## 3. 影响

1. **业务方/DBA 会误判任务没跑完** —— 详情页写着 86% / copying，很容易以为卡住了。
2. **同一页面里自相矛盾** —— 任务列表 100%，详情页 86%，用户会怀疑数据错乱。
3. **API 输出的进度数据也是旧值** —— 不是纯模板问题，后端数据本身就是错的。

## 4. 决策

**在数据层修**（`poller.py`），不改模板。

理由：模板特判（`{% if status == "success" %}100%`）只是遮住症状 ——
后端存的就是 86%，API 返回的也是 86%，进度条以外的消费方（告警、报表、其它页面）拿到的还是旧值。
在 `_finalize_task()` 里把成功态的快照刷对，所有消费方同时正确。

## 5. 修法

`sql/extensions/ddl_gh_ost/services/poller.py:_finalize_task()`：

成功终态时补写进度字段：

```python
if new_status == "success":
    task.progress_pct = 100
    task.current_stage = "done"
    task.progress_message = "迁移完成（cut-over 成功）"
    task.progress_eta_seconds = 0
    if task.progress_rows_total:
        task.progress_rows_copied = task.progress_rows_total
```

`progress_rows_copied = progress_rows_total` 是准确的 —— gh-ost 在 cut-over 之前会把所有行拷完。

**失败终态一律不动进度字段** —— 失败就要保留失败现场，不能伪装成 100%。

## 6. 改动清单

| 文件 | 改动 |
|---|---|
| `sql/extensions/ddl_gh_ost/services/poller.py` | `_finalize_task()` 成功终态刷新进度快照 |
| `tests/test_ddl_ghost_retry_state_sync.py` | 新增 2 项单测 |

> 未改任何上游文件；改动落在 `sql/extensions/ddl_gh_ost/` 扩展内。

## 7. 验证

### 7.1 单测 A/B（134 dev，Django 5.2.16）

| 测试 | 断言 |
|---|---|
| `test_finalize_success_refreshes_progress_snapshot` | 成功终态 → `progress_pct == 100`、`current_stage == "done"`、`rows_copied == rows_total`、`eta == 0` |
| `test_finalize_failed_keeps_progress_snapshot` | **失败终态保持 86% / copying**（不能伪装成 100%） |

**A/B 对照**：

| | 结果 |
|---|---|
| 修复前 | `AssertionError: 成功任务的进度百分比必须是 100 / assert 86 == 100` —— **逐字复现生产现象** |
| 修复后 | **6 passed**（含 DBA-bug 55 的 4 项） |

### 7.2 生产侧核验

修复后重跑一次成功路径即可看到 `progress_pct=100` / `current_stage=done`。
当前生产 task #62 的存量值仍是 86% / copying（历史数据不回溯改写）——
存量修正脚本见 DBA-bug 55 的 changelog §7.3（同一个脚本一起改，两处字段同源）。

## 8. 遗留与注意

1. **存量 task 的旧值不回溯** —— 已经成功但快照停在 86% 的历史 task，
   页面仍显示旧值。影响面仅限展示，不影响功能。如需批量修正另立任务。
2. **失败 task 的进度保持原样** —— 刻意的，失败现场要能看出卡在哪一步。

## 9. 关联文件

- `sql/extensions/ddl_gh_ost/services/poller.py` —— `_finalize_task()` 终态收尾
- `sql/extensions/ddl_gh_ost/templates/ddl_gh_ost/progress.html` —— 进度面板
- `sql/extensions/ddl_gh_ost/templates/ddl_gh_ost/task_list.html` —— 任务列表（本来就对，作为对照）
- `sql/templates/detail.html` —— 工单详情页的 ghost task 表格
- `tests/test_ddl_ghost_retry_state_sync.py` —— 2 项单测
- 关联 changelog：`2026-11-10_dba-bug-55-retry-workflow-status-not-synced.md`（同一个验收暴露的两个 bug）
