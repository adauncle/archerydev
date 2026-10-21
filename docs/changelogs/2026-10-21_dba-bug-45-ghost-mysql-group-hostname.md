# gh-ost 在 MySQL 群实例上失败 (no such host) — wf4996 处置记录 (DBA-bug 45)

**日期**: 2026-10-21
**作者**: mavis
**关联 commit**: (待 commit)
**关联工单**: 110 prod wf#4996 (task #56 failed / #57 queued)
**优先级**: 高 (业务方 DDL 上线阻塞)
**根因类别**: 环境适配问题（非代码 bug）

## 业务

10/21 17:33 阿达叔叔截图 110 prod `/gh_ost/progress/4996/?task_id=56`：
- **0% 失败**，当前阶段 `connecting`
- 错误信息：`dial tcp: lookup logisticsdb on 114.114.114.114:53: no such host`
- 预检 5 项全 PASS（binlog_format / disk_space / replication_privileges / alter_sql / table_type）
- 详情页 `/detail/4996/` 显示 2 个 gh-ost task 排队中，6 条小表已走原生 ALTER

## 根因

instance 31（物流-用户中心-变更，172.20.2.20:6446）是 **MySQL 主从群**：

| 端口 | `@@hostname` | 角色 | server_uuid |
|---|---|---|---|
| 6446 | `logisticsdbm` | master | bbeaf0ea-947d-11f0-911e-... |
| 3306 | `logisticsdbs` | replica | 43402c5b-947e-11f0-8104-... |

`db.py:16-22` 的 CUSTOM-MODIFIED 注释里已预警过这个坑（8/31 记录 cluster1/bg-replica1/logisticsdbm 三个 6446 instance 配错），但当时只修了 **port**，没修 **hostname**。

gh-ost 连上 master（6446）后，要做复制拓扑探测：读 `@@hostname` → 派生出 replica 的 hostname（`logisticsdb` 去掉 `m` 后缀）→ DNS 解析。

但 Archery 机器（110 prod）上：
```
$ getent hosts logisticsdb   → rc=2 (解析失败)
$ getent hosts logisticsdbm  → rc=2
$ grep logistics /etc/hosts  → 无记录
$ cat /etc/resolv.conf       → nameserver 114.114.114.114 / 202.102.192.68
```

MySQL 群内部 hostname 只在 DB 机器本地 `/etc/hosts` 里有，Archery 机器上完全没有 → **`no such host`**。

## 处置（阿达叔叔 17:52 拍板：本单改原生 ALTER 急用，不改 gh-ost 代码）

### 为什么原生 ALTER 安全

| 项 | 值 |
|---|---|
| MySQL 版本 | **8.0.43**（>= 8.0.12）|
| ALTER 类型 | `ADD COLUMN ... NULL`，**无默认值** |
| DDL 算法 | **INSTANT** — 只改数据字典，不重写表、不锁表 |
| 实际耗时 | 毫秒级 ×2 |
| 触发器 | 两表均 0 个 |
| 外键/全文索引 | 无影响（只 ADD COLUMN）|

> 关键区分：**MySQL 5.7 的 ADD COLUMN 是 COPY 算法（锁表重建）**，8.0.12+ 才是 INSTANT。
> 本项目 110 prod 是 5.7.44，但**物流-用户中心-变更这个业务库是 8.0.43**，所以能走 INSTANT。
> 若同工单以后落到 5.7 实例，必须走 gh-ost（但要先修 hostname）。

### 执行步骤

```python
# 1. 备份当前状态
# 2. wf.gh_ost_mode = "all_native"
# 3. task #56/#57 → status="skipped" (保留审计痕迹, 附完整根因说明, 不删)
# 4. 把 2 条 ALTER 从 task.alter_statement 转成 native_alter_results 项 (status="pending")
# 5. 调 _trigger_native_alters(workflow)  # 已在生产验证过的原生通道 (5 条小表走的同一条路)
```

### 执行结果

```
native[0] back_money_record      success   (原有)
native[1] downstream_payment     success   (原有)
native[2] import_data            success   (原有)
native[3] oil_invoice_apply      success   (原有)
native[4] oil_ticket_info        success   (原有)
native[5] waybill_info           success   ← 新增
native[6] waybill_pay            success   ← 新增
task #56 waybill_info           skipped
task #57 waybill_pay            skipped
```

独立验证（直连 slave 3306 读 information_schema）：

| 表 | 字段 | 类型 | 可空 | 状态 |
|---|---|---|---|---|
| waybill_info | etc_protocol_sign_type | int | YES | OK |
| waybill_pay | oil_money_status | int | YES | OK |
| waybill_pay | oil_money_total | decimal(15,2) | YES | OK |

数据完整性：
- waybill_info：108,557 行，`etc_protocol_sign_type` 非空 = 0（老数据不受影响）
- waybill_pay：108,557 行，`oil_money_status` 非空 = 0（老数据不受影响）
- 表大小：96.11MB → 102.19MB / 38.13MB → 40.11MB（仅数据字典增长，无重写膨胀）

## 未修的遗留问题（本单绕过，长期要修）

gh-ost 跑在 MySQL 群实例上会一直失败。三个修法（都需要用户拍板）：

| 方案 | 做法 | 优劣 |
|---|---|---|
| A. 自动注入 `--assume-master-host` | runner.py 加 `--assume-master-host={instance.host}:{port}`，告诉 gh-ost "这个就是 master" | 一行代码，对所有群实例生效；但 gh-ost 仍可能去连 replica，需要验证 |
| B. 写 `/etc/hosts` | 加 `172.20.2.20 logisticsdb logisticsdbm logisticsdbs` | 零代码；但换机器/换库要重维护 |
| C. 预检拦截 | 预检查 `@@hostname` 是否可解析，不可解析就警告"建议 all_native" | 最保守；只是提醒，不自动处理 |

## 实战教训 (跨项目)

- **MySQL 群实例（主从 + proxy/端口转发）的 `@@hostname` 通常是内部名，外部机器解析不了**。凡是用 `@@hostname` 做复制拓扑探测的工具（gh-ost / orchestrator / pt-online-schema-change）都会踩。
- **DDL 算法判断必须看 MySQL 大版本**：5.7 ADD COLUMN = COPY（锁表），8.0.12+ ADD COLUMN NULL = INSTANT（不锁表）。同样一条 SQL 在 5.7 和 8.0 上风险完全不同。
- **`smart` 模式的大表阈值（rows>=10w）在 8.0 + INSTANT DDL 场景下过于保守**：本单 2 张 10.8 万行的表判成大表走 gh-ost，结果 gh-ost 挂了反而更慢。若能预判实例是 8.0.12+，可以考虑直接走原生。
- **处置线上阻塞工单时，"改数据 + 走已验证通道"优于"改代码"**：`_trigger_native_alters` 已在生产跑通 5 条，风险已知。

## 验证清单

- [x] 根因定位（instance 31 是 MySQL 群，hostname 解析不了）
- [x] 安全评估（MySQL 8.0.43 + INSTANT DDL + 无触发器）
- [x] 阿达叔叔拍板走 all_native 急用
- [x] 生产 DDL 执行（2 条 ADD COLUMN）
- [x] 独立验证字段落地（3/3 OK）
- [x] 数据完整性验证（老数据未受影响）
- [x] changelog 落档（本文件）
- [ ] commit 落档本地 git
- [ ] gh-ost 群实例 hostname 长期修法（方案 A/B/C 待拍板）

## 关联

- `sql/extensions/ddl_gh_ost/services/db.py:16-22` — 8/31 的 CUSTOM-MODIFIED 注释已预警此坑（只修 port 没修 hostname）
- `sql/extensions/ddl_gh_ost/views.py:557` `_trigger_native_alters` — 本单走的原生通道
- `sql/extensions/ddl_gh_ost/views.py:418-455` smart/all_native/all_ghost 分流逻辑