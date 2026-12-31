# 慢查日志「立即采集慢日志」—— 采集任务卡死在 running 的兜底（僵尸回收）

> **日期**：2026-12-31
> **阶段**：上线批次 Phase 4 之后 —— 用户报「后台进程已停、前台仍显示 running」
> **变更文件**：`sql/extensions/slowquery_analyzer/services/collect.py`（新增 `stale_after` / `mark_stale_tasks`）、
> `sql/extensions/slowquery_analyzer/views.py`（两个读取入口接上兜底）
> **新增测试**：`tests/test_slowquery_collect_stale.py`（10 条）
> **关联设计**：`docs/designs/2026-12-30_slowquery-collect-now-design.md`
> **架构图**：本功能**没有**架构图文件（只有 .md 设计稿）⇒ 无需同步

---

## 1. 症状

110 prod 的「立即采集慢日志」弹窗里，最近采集记录有一条永远停在 **running**：

| 时间 | 触发人 | 状态 | 归档 | 指纹 | 事件 | 失败 |
|---|---|---|---|---|---|---|
| 2026-12-31 11:14:32 | mkq | **running** | 0 | 0 | 0 | 0 |
| 2026-12-30 13:50:22 | mkq | success | 1 | 1440 | 5007768 | 0 |

## 2. 根因

**不是「后台进程自己停了」，是后台进程被发布重启杀掉了。** 时间线（110 prod）：

```
11:13:04  qcluster 重启（发布：开功能总开关）
11:14:32  mkq 点「确认执行」→ 建行 id=2（status 默认 running）+ 异步入队
11:14:33  封口脚本在 205 上成功 → 生成 3.97GB 归档 slow-2026-12-31_111432.log
          ↓ 分析脚本在 205 上跑 pt-query-digest
11:25:09  qcluster 重启（★ 本次发布的「半部署修正」那一轮）⇒ worker 被杀
          ⇒ SSH 连接断 ⇒ 205 上的 pt-query-digest 也被杀
12:16:52  qcluster 又重启一次（两列权限化那一轮）
```

**为什么没人回收 —— 三重缺口**：

1. **django-q 侧**（`django_q/worker.py`）：worker 只把结果丢进 `result_queue`、由 monitor 落库
   ⇒ **worker 中途被杀 ⇒ 结果永远没进队列 ⇒ 连 `django_q_task` 行都不会有**
   （实测：`django_q_task` 里只有 12-30 那次 `slowquery-collect-1`，
   **`slowquery-collect-2` 一行都没有**；正常失败也会有行、带异常文本）。
   且 `Q_CLUSTER` **未配 `guard`**、该版本**没有 `guards.py`** ⇒ **没有孤儿任务回收**。
2. **业务侧**：`SlowQueryCollectTask` **没有心跳字段**；分析批次那边有兜底
   （`batch_service.mark_stale_items`：心跳过期 ⇒ 置 failed），**采集侧完全没有这一环**
   ⇒ 行永远停在 `running`。
3. **发布纪律**：重启 qcluster 前没有检查有没有在跑的采集任务。

**数据缺口**：那个 3.97GB 归档**没被分析入库**（不在 205 的 `.analyzed_slowlogs.list` 里）。
但 205 的 cron 完好（`01:00 cut` / `01:10 analyze`，脚本幂等）⇒ **明早 01:10 会自动补上**，
不必手工重跑。205 上现在无 pt-query-digest、无 flock 残留锁。

## 3. 修法：读时修的「僵尸回收」（不依赖后台定时任务）

照抄分析批次已有的 `mark_stale_items` 模式：

```python
# services/collect.py
def stale_after():
    """僵尸判定阈值 = 远端分析超时 + 10 分钟余量。"""
    # 采集一次最长 ≈ 封口(120s) + 分析(1800s) ⇒ 阈值 40 分钟 ⇒ 正常任务不会被误判

def mark_stale_tasks(seconds=None, task_id=None):
    """把「running 且心跳过期」的任务置 failed（读时修、幂等）。"""
```

- **判定基准**：用 `create_time`（任务创建时间）—— 本模型**没有心跳字段**（写单测时才发现，
  `update_time` 是分析条目 `SlowQueryAnalysisItem` 的字段，采集任务模型没有）。
  而采集一次的最长存活时间被远端超时**硬性兜住**（分析到点抛 `RemoteTimeout` ⇒ 任务自己转 failed）
  ⇒ 正常存活 ≤ 封口(120s) + 分析(1800s) ⇒ 阈值取 `timeout + 600`（默认 1800+600 = **40 分钟**）
  ⇒ **正常任务不会被误判**，也**不需要加字段、不需要迁移**。
  （若将来把远端超时调大，阈值要跟着调；或者再加一个真心跳字段。）
- **接线**：`collect_status`（轮询）与 `collect_tasks`（列表）两个**读取入口**都调一次
  ⇒ 用户下次打开页面/轮询时，僵尸行自动变成 failed，**不需要任何后台定时任务**。

## 4. 验证

| 检查 | 结果 |
|---|---|
| 单测 `tests/test_slowquery_collect_stale.py` | **11 条**：阈值口径 / 僵尸置 failed / 新鲜 running 不动 / 已终态不动 / 幂等 / 按 task_id 限定作用域 / 阈值可覆盖 / 两个端点自愈 |
| 既有采集测试 `tests/test_slowquery_collect.py` | 全部通过（无回归） |
| prod 置终态 | 任务 id=2 → `failed` + 失败原因 + `finish_time`（幂等脚本，只处理仍 running 的行） |
| prod 冒烟 | 采集列表页 200、采集记录列表里 id=2 显示 failed、任务状态接口返回 failed |

## 5. 附带纪律（写进发布清单）

> **重启 qcluster 前，先看一眼有没有在跑的慢查采集任务**
> （`SELECT * FROM slowquery_collect_task WHERE status='running'`）；
> 有的话要么等它跑完，要么先把它标成 failed —— 否则 worker 一死，行就永远 running。

## 6. 关联

- `docs/changelogs/2026-12-31_slowquery-collect-now.md` —— 本功能上线
- `docs/changelogs/2026-12-30_slowquery-collect-count-parse-fix.md` —— 计数解析修正
- `docs/designs/2026-12-30_slowquery-collect-now-design.md` —— 设计稿
