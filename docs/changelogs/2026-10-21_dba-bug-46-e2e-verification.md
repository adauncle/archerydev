# DBA-bug 46 端到端验证（134 dev 真跑）

- 日期：2026-10-21
- 关联修复：[`2026-10-21_dba-bug-46-ghost-skip-port-validation.md`](./2026-10-21_dba-bug-46-ghost-skip-port-validation.md)
- 关联 commit：`e36548c fix(gh-ost): DBA-bug 46 跳过 port 校验解群实例 no such host`
- 验证环境：134 DEV（`172.20.2.134`，`/opt/archery/prod`）
- 结论：**PASS**（A/B 对照 + 完整工单链路真跑，两项均通过）

## 为什么还要在 134 dev 再跑一次

110 prod 只做了 dry-run（`--postpone-cut-over-flag-file`，不执行 DDL），
只能证明"启动期校验不再 FATAL"，不能证明**整条迁移链路**在带 flag 的情况下
真的能跑到 cut-over。

而且 134 dev 原有 2 个实例（id=1 / id=2）都是本机 3306，
**天然复现不了 DBA-bug 45/46 的"instance 配置端口 ≠ MySQL @@port"场景**，
所以本次验证要额外把这个场景造出来。

## 验证 1：A/B 对照（复现根因 + 证明 flag 有效）

### 怎么造场景

134 dev 没有 MySQL 群/端口转发实例，于是起了一个最小 TCP 转发器：

```
127.0.0.1:16446  -->  127.0.0.1:3306 (mysqld)
```

这样通过 16446 连接时，MySQL 侧 `@@port` 仍报 `3306`，
**连接端口 ≠ 报告端口**，正是 110 prod instance 31（`172.20.2.20:6446`）的同构场景。

### 结果（目标表 `archery_dev.ghost46_rehearsal`，全程 dry-run 不执行 DDL）

| 组 | flag | 结果 |
|----|------|------|
| A | 无 | `rc=1`，`FATAL unexpected database port reported: 3306` |
| B | `--skip-port-validation` | `rc=0`，无 FATAL / 无 ERROR / 无 DNS 报错，ghost 表正常清理 |

**A/B verdict = PASS**（期望 A 失败 / B 成功）

关键日志对照：

```
A) 2026-10-21 18:32:14 FATAL unexpected database port reported: 3306
   rc=1

B) 2026-10-21 18:32:15 INFO Done migrating `archery_dev`.`ghost46_rehearsal`
   2026-10-21 18:32:15 INFO Dropping table `archery_dev`.`_ghost46_rehearsal_gho`
   2026-10-21 18:32:15 INFO Table dropped
   rc=0
```

## 验证 2：完整工单链路真跑（无回归）

### 链路

```
Django test client (force_login superuser)
  → POST /gh_ost/enable/10004/     (真实视图 + 真实 precheck)
  → POST /gh_ost/start/10004/      (真实 start_ghost_process + 真实 gh-ost 子进程 --execute)
  → poller                          (真实状态机)
  → atomic cut-over                 (真实 DDL 落地)
```

走真实视图而不是直接调函数，是为了把 `_require_change_perm` 权限守卫、
`_enable_ghost_for_workflow` 的 parse + precheck、
`build_ghost_command` 的命令行拼装都纳入验证范围。

### 演练目标（可回滚）

- 实例：`id=1 archery`（`172.20.2.134:3306`，MySQL 8.0.22）
- 库表：`archery_dev.ghost46_rehearsal`（演练新建，5 行，验证后整表删除）
- 工单：`wf#10004`，`gh_ost_mode=all_ghost`（强制走 gh-ost，不被 smart 模式分流到原生 ALTER）
- DDL：`ADD COLUMN _ghost46_e2e INT NULL`

### 结果

`POST /gh_ost/enable/` → `200`

```json
{"ok": true, "passed": true, "summary": "全部 1 条 ALTER 走 gh-ost (含 0 条小表也走 gh-ost)",
 "gh_ost_mode": "all_ghost", "task_id": 109, "status": "queued"}
```

`POST /gh_ost/start/` → `200` → `{"ok": true, "status": "running", "task_id": 109, "pid": 38391}`

Archery 实际下发的命令行（`build_ghost_command()` 真实输出）：

```
--host=127.0.0.1  --port=3306
--alter=ADD COLUMN `_ghost46_e2e` INT NULL COMMENT 'gh-ost e2e rehearsal';
--execute present             : True
--skip-port-validation present: True
```

### task #109 终态

| 字段 | 值 |
|------|-----|
| status | `success` |
| type | `ghost` |
| precheck_passed | `True` |
| started_at | 2026-10-21 18:36:09.176339 |
| finished_at | 2026-10-21 18:36:12.187602 |
| ghost_pid | 38391 |
| error_message | (none) |

### 数据库落地验证

| 检查项 | 期望 | 实际 | 结果 |
|--------|------|------|------|
| 新列 `_ghost46_e2e` 存在 | 是 | 是 | PASS |
| 行数 | 5 | 5 | PASS |
| 原有 5 行数据逐行一致 | 一致 | `(1,alpha,100) (2,beta,200) (3,gamma,300) (4,delta,400) (5,epsilon,500)` | PASS |
| 新列非空行数 | 0 | 0 | PASS |
| 残留 ghost 表 | 无 | 无 | PASS |
| `information_schema.TABLES.CREATE_TIME` | = 启动时刻（证明 atomic 换表） | 18:36:09 | PASS |

**E2E VERDICT = PASS**

### gh-ost 日志关键行（`/var/log/archery/gh_ost/ghost-109.log`）

```
18:36:09 INFO User has SUPER, REPLICATION SLAVE privileges, and has ALL privileges on `archery_dev`.*
18:36:09 INFO binary logs validated on 127.0.0.1:3306
18:36:09 INFO Inspector initiated on archery:3306, version 8.0.22
18:36:11 INFO Lock & rename duration: 1.097945643s
18:36:11 INFO Writing changelog state: Migrated
18:36:11 INFO Dropping table `archery_dev`.`_ghost46_rehearsal_ghc` / _del / _ghk
18:36:11 INFO Done migrating `archery_dev`.`ghost46_rehearsal`
```

- 启动期没有任何 `port` 相关校验行 → 校验被跳过，未报 FATAL；
- 行拷贝 → atomic cut-over → ghost 表清理 → 正常收尾，全程约 3 秒；
- `CREATE_TIME` 从 18:29（原始建表）变为 18:36:09（cut-over 时刻），
  证实表是**原子换名**上去的，不是原地 ALTER。

## 结论

1. `--skip-port-validation` 在真实 port mismatch 场景下**确实解掉** `unexpected database port reported`，
   且不影响后续 ghost 表创建/清理。
2. 带 flag 的完整工单链路（enable → precheck → start → poller → cut-over → 收尾）**无回归**，
   task 正常落到 `success`，DDL 落地、数据无损、无残留。
3. 演练目标已全部清理（见下）。

## 清理清单

- `DROP TABLE archery_dev.ghost46_rehearsal`（演练表整表删除）
- 删除 `wf#10004` + `SqlWorkflowContent` + `DdlGhostTask#109`（保留审计记录的话可跳过，属演练数据）
- 停掉 TCP 转发器 `127.0.0.1:16446`
- 删除 `/tmp/_ghost46_proxy.py`、`/tmp/_ghost46_ab.flag`、`/var/log/archery/gh_ost/ghost-109.log`

## 遗留

- **5.7 与 8.0.12+ 的 smart 阈值优化尚未处理**：`CUSTOM_BIG_TABLE_ROW_THRESHOLD`（默认 10w 行）
  与 `CUSTOM_BIG_TABLE_SIZE_THRESHOLD_MB`（默认 100MB）在不同 MySQL 版本上的表现需要单独评估，
  不在 DBA-bug 46 范围内。