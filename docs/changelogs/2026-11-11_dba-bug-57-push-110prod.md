# 110 prod 发布记录 —— 可写入库被误判成「只读副本」（DBA-bug 57）

- 日期：2026-11-11（00:13~00:14 发布）
- 模块：`sql`（gh-ost 扩展 `sql/extensions/ddl_gh_ost/`）
- 关联：`docs/changelogs/2026-11-10_dba-bug-57-writable-node-misjudged-as-replica.md`
- 授权：**产品负责人 2026-11-11 00:13 在当轮对话中明确点头**
- 状态：**已发布并验证生效**
- 发布脚本：`scripts/dev_verify/_b57_push_110.sh`（Phase A~K）
- 只读验证：`scripts/dev_verify/_b57_verify_110.py`（V1~V5）

---

## 1. 为什么会有这次发布

产品负责人问「**主库为什么提示是从库？**」—— wf#5081「24058_【ETC】产品配置V1.0」
提交到 instance 5（`172.20.2.9:6446`，InnoDB Cluster 的**写入端口**），
预检第 6 关却报「目标实例落点是只读副本」，写入节点的工单被自己拦死。

根因：第 6 关把「**配了复制关系**」当成了「**落点是副本**」。
生产 cluster1 明明 `@@read_only=0`，只是残留着一条 2025-03-30 就断了的复制通道
（`Slave_IO_Running=No`）。

修复后按实例配置和工单提交的实例执行 —— 详见关联 changelog。

## 2. 发布范围（2 个代码文件，全在扩展内，不动上游文件）

| 文件 | md5（发布前 → 发布后） | 改动 |
|---|---|---|
| `sql/extensions/ddl_gh_ost/services/db.py` | `3abdded8efebea299d2197a62ae4232b` → `5820b810875ac03c8c2c43cb23392a0e` | `_collect_replica_channels()`；全通道采集 + 复制线程状态 |
| `sql/extensions/ddl_gh_ost/services/precheck.py` | `2c5e521a3371faffb50a5743cf919f54` → `b2c67f362dad1d5664a3d302f5b108b1` | 第 6 关判据收紧为「落点不可写」 |

**本次未动的文件**（Phase 0/Phase D 复核确认未变）：

| 文件 | md5 | 说明 |
|---|---|---|
| `services/runner.py` | `ebeca788bf3b6acbcb49a0670453a16c` | DBA-bug 46 的 `--skip-port-validation` 保留（Phase 0 已核 `grep -c` = 3） |
| `views.py` / `services/poller.py` | DBA-bug 55/56 的修复 | 未动 |

> Phase D 新增了**现网基线 md5 核对**：现网必须等于 `e24feaf` 基线，不符直接中止
> —— 防覆盖别人在生产上做过的改动。

## 3. 阶段结果

| 阶段 | 结果 |
|---|---|
| 0 环境快照 | gunicorn/qcluster 均 active；runner.py md5 记录 ✅ |
| A 暂存区 md5 | 2 个文件全部匹配 ✅ |
| B Py3.9 `py_compile` | 2 个文件全部通过 ✅ |
| C 基线 `manage.py check` | `System check identified no issues` ✅ |
| D 现网基线 md5 核对 | 2 个文件均等于 `e24feaf` 基线 ✅ |
| E 备份 | `_bak_b57_pre_push_20261110/`，逐字节 `cmp` 校验通过 ✅ |
| F 原子替换 | 2 个文件落盘 md5 复校一致 ✅ |
| G 修复后 `manage.py check` | `System check identified no issues` ✅ |
| H Django 层只读验证 | **`VERIFY_ALL_PASS`** ✅（详见 §4） |
| I 重启 | gunicorn / qcluster 均 `active` ✅ |
| J HTTP | `/login/` 200；`/gh_ost/` 302 ✅ |
| K 日志 | 只有重启导致的 worker SIGTERM 行，**无 traceback / exception** ✅ |

## 4. 只读验证结果（V1~V5，真实生产实例，全程不写库）

### 4.1 V2 —— wf#5081 的落点（实例 5，`172.20.2.9:6446`）

```json
{"ok": true, "hostname": "cluster1",
 "read_only": false, "super_read_only": false,
 "is_replica": true, "master_host": "172.20.2.207",
 "replica_channels": [{"io_running": false, "sql_running": false, "source_host": "172.20.2.207"}],
 "replicating": false, "stale_replica_config": true}
```

⇒ 「配了通道」（`is_replica=true`）与「真在复制」（`replicating=false`）**分开了**，
落点被正确识别为**可写 + 残留复制配置**。

### 4.2 V3 —— 第 6 关放行（这就是 wf#5081 之前被拦的那一关）

```
passed  = True
message = 目标实例是可写节点（@@hostname=cluster1，@@read_only=0）✓ 按实例配置执行
          （检测到残留复制配置（复制线程未运行），不影响 DDL）
```

**不再出现「只读副本」四个字** —— DBA 看到的报错和实际状态一致了。

### 4.3 V4 —— 真只读副本仍然拦（实例 32，`172.20.2.20:6447` → logisticsdbs）

```json
{"hostname": "logisticsdbs", "read_only": true, "super_read_only": true,
 "replicating": true, "master_host": "logisticsdbm"}
```

```
passed  = False
message = 目标实例落点是只读副本（@@hostname=logisticsdbs、@@super_read_only=1、
          该实例是复制副本、复制源=logisticsdbm），DDL 必须打在 master 上；……
```

⇒ 只读防护**没有被削弱**（DBA-bug 54 的保护仍在）。

### 4.4 V5 —— 回归：master（实例 31，`172.20.2.20:6446`）预检 6/6

```
passed=True | 6/6 通过（表大小 134 MB）
    binlog_format / disk_space / replication_privileges /
    alter_sql / table_type / target_readonly  全 PASS
```

## 5. 备份与回滚

```
备份目录: /dbdata/archery_v114_c9236a0/_bak_b57_pre_push_20261110
回滚命令: cd /dbdata/archery_v114_c9236a0 && \
  for f in sql/extensions/ddl_gh_ost/services/db.py \
           sql/extensions/ddl_gh_ost/services/precheck.py; do \
    cp -p _bak_b57_pre_push_20261110/$f $f; done && \
  systemctl restart archery-v114-gunicorn && systemctl restart archery-v114-qcluster
```

备份内容 md5（= 发布前的旧代码）：

```
3abdded8efebea299d2197a62ae4232b  sql/extensions/ddl_gh_ost/services/db.py
2c5e521a3371faffb50a5743cf919f54  sql/extensions/ddl_gh_ost/services/precheck.py
```

前序备份仍在：`_bak_bug54_pre_push_20261110/`、`_bak_bug55_pre_push_20261110/`。

## 6. 发布后最终状态（只读复核）

```
FINAL db.py       md5 = 5820b810875ac03c8c2c43cb23392a0e
FINAL precheck.py md5 = b2c67f362dad1d5664a3d302f5b108b1
FINAL gunicorn = active / qcluster = active
```

110 prod 临时文件已清理（只留三个备份目录）。

## 7. 遗留与注意

1. **wf#5081 需要业务方重新提交** —— 那张单子已经 `workflow_abort`（产品负责人已批注「重提」），
   修复上线后重新提即可，第 6 关不会再拦。
2. **cluster1 上那条 2025-03-30 断了的复制通道还挂着** —— 不影响 DDL（已实测），
   但会继续误导排查。**清理属 DBA 操作**（`STOP REPLICA` / `RESET REPLICA ALL`），本次不动生产。
3. **存量数据不回溯** —— 历史上因这条误判被拦的工单不会自动恢复。

## 8. 关联文件

- `sql/extensions/ddl_gh_ost/services/db.py` —— 复制状态采集
- `sql/extensions/ddl_gh_ost/services/precheck.py` —— 第 6 关判据
- `scripts/dev_verify/_b57_push_110.sh` —— 本次发布脚本（自带自动回滚）
- `scripts/dev_verify/_b57_verify_110.py` —— 发布后只读验证（V1~V5）
- `tests/test_ddl_ghost_stale_replica.py` —— 9 项单测
- 前序：`2026-11-10_dba-bug-54-push-110prod.md`、`2026-11-10_dba-bug-55-56-push-110prod.md`
