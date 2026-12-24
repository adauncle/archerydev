# 慢查 —— 110 prod 真跑一批暴露的两个缺陷（批次结束时间为空 / 导出耗时精度丢成 0）

> 发现时间：2026-12-24
> 发现场景：**110 prod 真跑一批**（授权范围内，batch_id=1，static 档）
> 关联上线记录: docs/changelogs/2026-12-24_slowquery-deploy-110prod.md
> 关联设计: docs/designs/2026-12-22_slowquery-analysis-export-design.md §5.4 / §7.2

## 1. 真跑记录（110 prod，batch_id=1）

触发路径 = **真实视图入口** `POST /slowquery/analysis/start_topn/`
（superuser + RequestFactory，不写 session）：

| 项 | 值 |
|---|---|
| 实例 | `prod core for etc慢日志`（172.20.2.205:3306） |
| 时间窗 | 2026-12-22 00:00:00 ~ 2026-12-24 23:59:59 |
| 档位 | **static**（只读慢日志表，不连任何业务实例） |
| N | 3（按执行总次数倒序） |
| 结果 | 批次 1 → **3 条目全 success**，派生状态 `success`，单条耗时 957 / 245 / 573 ms |
| django-q | 分片任务 `slowquery-analysis-1-0` **success=True**；`django_q_ormq` 队列剩余 0 |
| 真实导出 | `GET /slowquery/analysis/export/1/xlsx` → 200，10592 字节，`PK` 头，openpyxl 读回 3 行 / 3 个 sheet |
| 导出留痕 | 批次 `export_log` **0 → 1 条**（时间 / 格式 / 未脱敏 / 文件名 / 操作人 / 条数） |
| 上游表 | `mysql_slow_query_review` 8578、`_history` 22941 —— **行数未变** |

## 2. 缺陷一：批量链路的 `finish_time` 永远是空

**症状**：批次 1 跑完（3 条目全 success）后，`slowquery_analysis_batch.finish_time = NULL`。
`/slowquery/analysis/batch_status/1/` 与 `/slowquery/analysis/batch/1/` 返回的
`finish_time` 都是空串。

**根因**：`finish_time` 全仓库**只有 `views.py` 的单条入口写**
（`start_single` 的成功/异常两条路径，第 186 / 207 行）；
**批量链路（`shard.run_shard`）从头到尾没人写** ⇒ 批量跑完的批次永远没有结束时间。

**影响**：批次进度接口、批次详情接口对外承诺的 `finish_time` 字段，批量场景恒为空；
单条场景有值 ⇒ **同一个字段两种语义**，排查时容易误判成"还在跑"。

**修法**：`shard.run_shard` 处理完本片条目后，若该批次**已无 pending/running 条目**（终态），
回写一次 `finish_time`：

* 判据用**条目状态派生**（`batch.item_status_counts()`）—— 不引入第三个状态来源，
  与"批次终态只由条目派生"的设计（§5.4）保持一致；
* **幂等**：已有值不覆盖（多片并发时先到先写，后到的片不改动）；
* 写失败只记日志、不影响条目结果（worker 纪律 1：不 raise）。

## 3. 缺陷二：导出物「平均耗时(s)」把亚毫秒耗时压成 0

**症状**：批次 1 导出的 xlsx，三行的「平均耗时(s)」都是 **0**。

**根因**：`exporter._metric_row()` 里
`round(Query_time_sum / cnt, 3)`（秒，保留 3 位）。
批次 1 的三条是**按执行次数倒序**的高频查询，平均耗时分别是
**0.000491 / 0.000404 / 0.000367 秒**（约 0.4~0.5 毫秒）⇒ 3 位小数直接舍成 **0.0**。

* 同一个数在列表页是 `round(avg, 6)`（`sql/slowlog.py`）⇒ **导出与列表页口径不一致**；
* 整改单是发给开发看的，"平均耗时 0" 会让人以为**取数错了**，而不是"这条 SQL 很快"。

**修法**：秒级耗时改成**自适应精度**（新增 `exporter._round_time`）：

| 值 | 旧（3 位） | 新（自适应） |
|---|---|---|
| 0.000491 s | **0.0** ✗ | **0.000491** ✓ |
| 1733.988159 s | 1733.988 | 1733.988 ✓（不引入微秒噪声） |

判据：`|v| < 1`（秒级以下，亚毫秒容易出现）保留 **6 位**；否则保留 **3 位**。
`p95_query_time` 同口径处理。

**同源缺陷（dev 端到端真跑时一并发现）**：**markdown 渲染器硬编码了 `%.3f`**
（`render_markdown` 的「- **指标**」行）—— 它绕过了已算好的 `avg_query_time`，
⇒ **同一个数在 xlsx / csv / html 与 md 里精度不同**（md 永远是 3 位）。
⇒ 一并改成直接用算好的值（`%s`），**四种格式共用同一口径**。

## 4. 改动范围

| 文件 | 改动 |
|---|---|
| `sql/extensions/slowquery_analyzer/services/shard.py` | 分片结束时回写批次 `finish_time`（幂等） |
| `sql/extensions/slowquery_analyzer/services/exporter.py` | 新增 `_round_time`，耗时类指标改自适应精度；**markdown 渲染器去掉硬编码 `%.3f`** |
| `tests/test_slowquery_batch.py` | 补「分片跑完写 finish_time」用例（写入 / 幂等 / 非终态不写 / 写失败不影响结果） |
| `tests/test_slowquery_exporter.py` | 补「亚毫秒耗时不被压成 0」用例 + 四种格式口径一致性 |

> 两个修复都**只改本功能自己的代码**，不碰上游文件。
> 导出精度修复是**纯函数**改动（`exporter.py` 不 import django）⇒ 可脱离 Django 单测。

## 5. 验证（134 dev —— 唯一真跑场地）

### 5.1 单测

`pytest tests/test_slowquery_{analyzer,l3,batch,rewrite_guard,index_advisor,exporter}.py`
⇒ **190 passed**（改前 181，新增 9 项：batch 4 + exporter 5）。

### 5.2 端到端真跑（真实视图入口 → django-q 分片 worker → 真实导出）

**PASS 13 / FAIL 0**：

| 断言 | 结果 |
|---|---|
| 触发 `POST /slowquery/analysis/start_topn/` | 批次 68，3 条目，1 分片，static 档 |
| 轮询到终态 | total=3 success=3 failed=0，派生状态 `success` |
| **A. `finish_time` 被写** | `2026-12-24 13:44:43.831635`（≥ create_time `13:44:43.528001`） |
| A. 幂等 | 重复读批次，`finish_time` 不变 |
| **B. 导出耗时 == 新口径真值** | 导出 `[0.666667, 0.079038, 0.0005]` == 期望 `[0.666667, 0.079038, 0.0005]` |
| B. A/B 对照 | 旧口径会得到 `[0.667, 0.079, 0.001]` ⇒ **三行都丢了精度** |
| B. 新口径保留了旧口径丢掉的精度 | 三行全部提升 |
| 四种格式口径一致 | csv / md / html 均含 `0.0005`（md 原硬编码 `%.3f`，已改） |

> ★ **这次真跑本身还暴露一个"验证方式"的坑**（不是代码坑）：
> 第一遍跑出来 `finish_time` 仍是 None —— 因为**只同步了代码文件、没重启 dev 的 qcluster worker**，
> worker 进程里跑的还是旧模块。
> ⇒ **改了 worker 侧代码（`shard.py` 这类被 django-q 加载的模块）必须 `systemctl restart` qcluster**，
> 否则"验证"验的是旧代码（同理适用于 gunicorn 不热加载 settings / 模板 / URLConf）。

## 6. 未在本次修（记录，避免下次踩）

* **L3 在线 EXPLAIN 在 110 prod 仍未验证 —— 2026-12-24 已拍板：暂不跑 online 档。**
  理由：L3 会连目标业务实例取执行计划，那条 EXPLAIN **可能被记进该实例自己的慢日志**
  ⇒ 等于往被分析的数据源里掺新数据，污染被分析对象。
  ⇒ 本次两次真跑（上线验收 + 修复复验）**都只跑 static 档**；
  ⇒ **若将来要开 online 档，需单独授权，并提前把"慢日志可能被自己污染"这件事考虑进去**
  （例如先把时间窗锚定在 EXPLAIN 之前，或接受污染后重跑一次取数）。
* **prod 的 `sql/migrations/0001_initial.py` 仍是 stub**（与 134 dev 运行目录的上游完整版不一致），
  见上线记录 §3.1；今后给 `sql` app 加"动 state"的迁移必须先在 prod 上验 state。
* **权限授予（2026-12-24 产品负责人拍板：DBA + DBA组长 都授）** ——
  `sql.slowquery_analyze` 与 `sql.slowquery_export` 两个权限码
  **已授给 `DBA` 组（mkq，+ 超管 archery）与 `DBA组长` 组（gyf）**。

  验证 **PASS 11 / FAIL 0**（不止查表，**以真人身份走真实端点**）：

  | 断言 | 结果 |
  |---|---|
  | 两个权限码的两个组都拿到了 | ✓ `group_set = ['DBA', 'DBA组长']` |
  | mkq / gyf 的 `has_perm` | ✓ analyze + export 均 True |
  | **资源组那一关** | ✓ 两人的资源组都含 `prod core for etc 日常` ⇒ `user_instances` 能看到目标实例 |
  | **以 mkq / gyf 身份调真实导出端点** | ✓ 200 + 10612 字节（`PK` 头正常） |
  | 权限分权仍生效 | ✓ 未授权用户 `hc` ⇒ **403** |
  | 上游慢日志表行数 | ✓ 8578 / 22941（未变） |

  ★ 授权**不需要重启服务**（权限从库里读，每个请求现查）——
  授权后同一进程里导出立刻可用。

  ★ 导出留痕已验证能记到**真人操作人**：`operator=mkq / operator_display=马克群`、
  `operator=gyf / 高寅飞`（此前只有 `archery`）。


## 7. 修复上线 110 prod（授权后执行）

### 7.1 部署

| 步骤 | 结果 |
|---|---|
| 备份 | `_bak_slowquery_20261224/fix2/`（`shard.py` `faeff14a…` / `exporter.py` `a5a4bf2c…`） |
| 落位 | 两个文件 md5 与暂存包一致（`8bb1da76…` / `2930cbd2…`），属主 `archery:archery` 664 保持原样 |
| 清 pyc + 重启 | `archery-v114-gunicorn` + `archery-v114-qcluster` 均 active；**worker 必须重载新代码**（见 §5.2 的坑） |
| 日志 | 重启后无 error / traceback / ImportError |

### 7.2 prod 验证（**PASS 13 / FAIL 0**，走**真实 django-q worker 路径**）

做法：把批次 1 的分片**重新入队**（django-q ORM broker）⇒ 由 **worker 进程**执行新代码
（不是本地直接调函数 ⇒ 证明 worker 重启后确实加载了新模块）；
条目已是 success 会被跳过 ⇒ **不新建批次、不新增条目**，只回写批次结束时间。

| 断言 | A（修前） | B（修后） |
|---|---|---|
| **A. 批次 `finish_time`** | **None** | **2026-12-24 13:48:51.902866**（≥ create_time 13:35:56） |
| A. 分片任务 | — | `success=True`（3s 内跑完） |
| A. 条目状态 | success×3 | success×3（**未被回放改动**） |
| **B. 导出「平均耗时(s)」** | **0 / 0 / 0** | **0.000491 / 0.000405 / 0.000367** |
| B. 四种格式口径 | md 硬编码 `%.3f` | csv / md / html / xlsx **全部含真值** ✓ |
| 导出留痕 | 1 条 | **2 条**（每次导出都留痕，符合设计） |
| 上游表行数 | 8578 / 22941 | **8578 / 22941（未变）** |
| 本功能表 | 批次 1 / 条目 3 | 批次 1 / 条目 3（**没新建批次**） |

> 三个条目的耗时真值分别是 0.000491 / 0.000405 / 0.000367 秒（亚毫秒）——
> 这正是修前被压成 0 的那三行，现在整改单里能看出"快但高频"。

