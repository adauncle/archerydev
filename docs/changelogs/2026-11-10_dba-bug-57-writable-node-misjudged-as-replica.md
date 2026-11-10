# 可写入库被误判成「只读副本」（DBA-bug 57）

**日期**: 2026-11-10
**作者**: mavis
**关联 commit**: 与本文件同 commit 提交 —— `fix(sql): 预检第 6 关只拦「落点不可写」—— 别把写入节点当副本`
**关联工单**: 110 prod wf#5081「24058_【ETC】产品配置V1.0」/ DdlGhostTask #63（instance 5）
**根因类别**: 代码 bug（判据把「配了复制关系」当成了「落点是副本」）

## 1. 现象

产品负责人提交 wf#5081 到实例「prod core for etc变更」（instance 5，`172.20.2.9:6446`），
预检第 6 关 `target_readonly` 直接 FAIL：

```
目标实例落点是只读副本（@@hostname=cluster1、该实例是复制副本、复制源=172.20.2.207:6446），
DDL 必须打在 master 上；gh-ost 无法在只读副本上建影子表。
```

DBA 的疑问：**「主库为什么提示是从库？」**

而这台 `172.20.2.9` 明明配的是**写入节点**：

- `172.20.2.9` = MySQL Router VIP，**6446 是写入端口**，6447 是只读端口
- 集群三节点：`172.20.2.205` / `172.20.2.206` / `172.20.2.207`

## 2. 根因

### 2.1 生产实测（110 prod，2026-11-10）

| 节点 | 入口 | `@@port` | `read_only` | `super_read_only` | 复制线程 | 角色 |
|---|---|---|---|---|---|---|
| cluster1 | .205:3306 ← **VIP .9:6446 写入端口** | 3306 | **0** | **0** | **No / No** | **写入节点**（残留复制配置） |
| cluster2 | .206:3306 | 3306 | 1 | 1 | No / No | 只读 |
| cluster3 | .207:6446 | 6446 | 1 | 1 | No / No（server_id 冲突） | 只读 |
| logisticsdbm | .20:6446 | 3306 | 0 | 0 | 无复制关系 | master |
| logisticsdbs | .20:6447 | 3306 | 1 | 1 | Yes / Yes | 真只读副本 |

**cluster1 就是可写的写入节点**（`read_only=0` / `super_read_only=0`）。

它之所以"看起来像副本"，是因为残留着一条异步复制通道：

- `Source=172.20.2.207:6446`，`Slave_IO_Running=No`、`Slave_SQL_Running=No`
- `Last_IO_Error: master and slave have equal MySQL server ids`
- **这条复制 2025-03-30 就断了**，一直没清理

### 2.2 代码把三件事混成一件

`sql/extensions/ddl_gh_ost/services/precheck.py:check_target_readonly()`（DBA-bug 54 引入）的判据是：

```python
if read_only or super_read_only or is_replica:
    return _fail(...)
```

而 `is_replica` 的判定（`db.py:detect_target_identity()`）是：

```python
cur.execute("SHOW REPLICA STATUS")
srow = cur.fetchone()
if srow:                      # ← 只要"配了通道"就是副本
    result["is_replica"] = True
```

⇒ **`is_replica` 实际含义是"配了复制关系"，代码却当"落点是副本"用。**

复制通道存在 ≠ 复制线程在跑 ≠ 落点不可写。cluster1 属于「配了通道但线程没跑」，
被一刀切判成只读副本 → 写入节点的工单被自己拦死。

### 2.3 顺带发现的第二个坑：只看第一个通道

`cur.fetchone()` 只取 `SHOW REPLICA STATUS` 的第一行。MySQL 8.0 一个实例可以有**多个通道**
（如 InnoDB Cluster 的 `group_replication_applier`），真正的 group replication 通道可能在第二行，
`fetchone()` 会漏掉 → 真副本反而探测不出来。

## 3. 影响

1. **写入节点上的 DDL 工单被自己拦死**（wf#5081 已因此 aborted，业务方要重提）。
2. **报错文案自相矛盾** —— 落点 `@@read_only=0` 却说"只读副本"，DBA 无法自查。
3. **真副本探测可能漏判**（8.0 多通道场景）。

## 4. 决策

**按实例配置和工单提交的实例执行**（产品负责人拍板）：实例配的是写入节点，就不该再被复制拓扑拦下。

⇒ 预检第 6 关的判据收紧为**只拦"落点确实不可写"**：

| 落点状态 | 判定 | 理由 |
|---|---|---|
| `@@read_only=1` 或 `@@super_read_only=1` | **FAIL** | gh-ost 建不出影子表 —— 硬事实，与配置无关 |
| 落点可写 + 残留复制配置（线程没跑） | **PASS**（附提示） | 配置是写入节点，按配置执行；134 dev 实测 gh-ost 正常跑完 |
| 落点可写 + 复制线程在跑 | **PASS**（附提示） | 同上，按实例配置执行；复制状态如实提示给 DBA |

复制拓扑状态从**拦截依据**降级为**提示信息** —— 可见但不拦人。

## 5. 修法

### 5.1 `db.py` —— 把复制状态拆成三件事分别采集

新增 `_collect_replica_channels()`：

- 改 `fetchone()` 为 **`fetchall()`**，遍历**所有**通道（8.0 多通道不再漏）
- 8.0 列名 `Replica_IO_Running` / 5.7 列名 `Slave_IO_Running` 两套都认（`Source_Host` / `Master_Host` 同理）
- 两条 SHOW 都失败时记 `replica_probe_error`（一般是缺 `REPLICATION CLIENT` 权限），不崩、不误判

`detect_target_identity()` 返回值新增：

| 字段 | 含义 |
|---|---|
| `replica_channels` | 每个通道明细 |
| `replica_io_running` / `replica_sql_running` | 任一通道 IO / SQL 线程在跑 |
| `replicating` | **复制线程真的在跑**（真副本） |
| `stale_replica_config` | **配了通道但线程没跑**（残留配置） |

（`is_replica` 保留，语义明确为"配了复制关系"，向后兼容 DBA-bug 54 的验证脚本。）

### 5.2 `precheck.py` —— 第 6 关判据改成"落点不可写"

```python
if read_only or super_read_only:      # 原来还多一个 or is_replica
    return _fail(...)
```

文案也跟着改准：

- 落点不可写 + 有复制关系 → 「目标实例落点是**只读副本**（…），DDL 必须打在 master 上」
- 落点不可写 + 无复制关系 → 「目标实例落点是**只读实例**（…），DDL 必须在可写节点上执行」
- 落点可写 → 「目标实例是**可写节点**（@@hostname=xxx，@@read_only=0）✓ **按实例配置执行**」
  - 残留复制配置 → 附「检测到残留复制配置（复制线程未运行），不影响 DDL」
  - 复制线程在跑 → 附「检测到复制线程正在运行，落点可写」

## 6. 改动清单

| 文件 | 改动 |
|---|---|
| `sql/extensions/ddl_gh_ost/services/db.py` | `_collect_replica_channels()`；`detect_target_identity()` 全通道采集 + 复制线程状态 |
| `sql/extensions/ddl_gh_ost/services/precheck.py` | 第 6 关判据收紧为「落点不可写」；文案按"副本/实例"区分 |
| `tests/test_ddl_ghost_stale_replica.py` | **新增 9 项单测** |
| `tests/test_ddl_ghost_replica_guard.py` | `_FakeCursor` 补 `fetchall()`；身份 dict 补新字段 |
| `scripts/dev_verify/_b57_stale_replica_drill.sh` | 134 dev 决定性实验脚本 |
| `scripts/dev_verify/_b57_gen.py` | Django shell：生成落点 = X 的 gh-ost 命令 |
| `scripts/dev_verify/_b57_verify_precheck.py` | Django shell：用**新代码**在残留复制配置的落点上跑第 6 关 |

> 未改任何上游文件；改动落在 `sql/extensions/ddl_gh_ost/` 扩展内。

## 7. 验证

### 7.1 134 dev 决定性实验（真跑 gh-ost，不是 dry-run）

脚本：`scripts/dev_verify/_b57_stale_replica_drill.sh`

复现生产拓扑：给一台**可写**的实例 X 挂上指向只读 Y 的残留复制配置（线程全 No），
再让 gh-ost 落在 X 上：

| 观测项 | 结果 |
|---|---|
| 退出码 | **0** |
| 复制进度 | Copy 5000 / 5000 |
| cut-over | magic cut-over 成功 |
| 索引 | `idx_c2` **落地** |
| 日志 | 打过 `Recursively searching for replication master`，但**没被带跑** |

⇒ gh-ost 1.1.10 认不认副本看的是 `read_only` / `super_read_only`，**不看"配没配复制"**。
所以"残留复制配置"放行是安全的。

### 7.1.1 用新代码在同构拓扑上跑第 6 关（真连库）

脚本：`scripts/dev_verify/_b57_verify_precheck.py`
（落点 = 134 dev 的 X：**可写 + 残留复制配置**，与生产 cluster1 同构）

采集结果：

```json
{"ok": true, "hostname": "archery", "read_only": false, "super_read_only": false,
 "is_replica": true, "master_host": "127.0.0.3",
 "replica_channels": [{"io_running": false, "sql_running": false, "source_host": "127.0.0.3"}],
 "replica_io_running": false, "replica_sql_running": false,
 "replicating": false, "stale_replica_config": true}
```

⇒ 「配了通道」`is_replica=true` 与「真在复制」`replicating=false` **分开了**。

第 6 关判定：

```
passed = true
message = 目标实例是可写节点（@@hostname=archery，@@read_only=0）✓ 按实例配置执行
          （检测到残留复制配置（复制线程未运行），不影响 DDL）
```

⇒ **与生产 cluster1 同构的落点，现在放行**（修复前会报「目标实例落点是只读副本」）。

### 7.2 单测 A/B（134 dev，Django 5.2.16）

新增 `tests/test_ddl_ghost_stale_replica.py` 9 项：

| 测试 | 断言 |
|---|---|
| `test_detect_stale_replica_config` | 通道在、线程 No/No → `replicating=False`、`stale_replica_config=True` |
| `test_detect_live_replication` | 线程 Yes/Yes → `replicating=True`（5.7 的 `Master_Host` 列名要认） |
| `test_detect_multi_channel_any_running` | 8.0 多通道 → **全部遍历**，第 2 个通道在跑也算在跑（旧 `fetchone` 会漏） |
| `test_detect_no_replica_config` | 普通独立主库 → 什么都没配，`is_replica=False` |
| `test_detect_probe_without_privilege` | 探测无权限 → 不崩、不误判成副本 |
| `test_check_passes_on_writable_node_with_stale_replica` | ★ **写入节点 + 残留复制配置 → 放行** |
| `test_check_passes_on_writable_node_with_live_replication` | 落点可写 + 复制在跑 → 放行 + 提示 |
| `test_check_fails_on_readonly_node` | 落点不可写 → 仍然拦 |
| `test_check_fails_on_readonly_replica` | 真只读副本 → 拦，消息指向 master 入口 |

**A/B 对照**：

| | 结果 |
|---|---|
| 修复前 | `AssertionError: 写入节点不能被判成只读副本` —— **逐字复现生产现象** |
| 修复后 | **29 passed**（bug 57 新增 9 + bug 54 的 14 + bug 55/56 的 6） |

### 7.3 全仓回归

见 §7.4。

### 7.4 全仓回归结果

134 dev 全量 `pytest tests/`：**496 passed / 7 failed**

7 个 failed 是**钉钉 OA 线的既有夹具 bug**（`tests/test_ddl_ghost_*` 之外，与本次改动无关，
DBA-bug 55/56 那一轮就已存在，详见 `2026-11-10_dba-bug-55-56-push-110prod.md`）。

## 8. 遗留与注意

1. **残留复制配置本身没清** —— cluster1 上那条 2025-03-30 断掉的复制通道还挂着。
   它不影响 DDL（已实测），但会继续误导排查。**清理属 DBA 操作**（`RESET REPLICA ALL` /
   `STOP REPLICA`），本次不动生产。
2. **存量数据不回溯** —— 已经因这条误判被 aborted 的工单（wf#5081）需要重新提交。
3. **8.0 InnoDB Cluster 的 `group_replication_applier` 通道**现在会被正确识别为"在复制"，
   落点可写时只是提示、不拦。若集群主节点需要拦，另立需求。

## 9. 关联文件

- `sql/extensions/ddl_gh_ost/services/db.py` —— `_collect_replica_channels()` / `detect_target_identity()`
- `sql/extensions/ddl_gh_ost/services/precheck.py` —— `check_target_readonly()` 第 6 关
- `tests/test_ddl_ghost_stale_replica.py` —— 新增 9 项单测
- `scripts/dev_verify/_b57_stale_replica_drill.sh` —— 134 dev 决定性实验脚本
- 关联 changelog：
  - `2026-11-10_dba-bug-54-ghost-proxy-port-to-replica.md`（第 6 关的来源）
  - `2026-11-10_dba-bug-55-retry-workflow-status-not-synced.md`
  - `2026-11-10_dba-bug-56-ghost-success-progress-snapshot-stale.md`
