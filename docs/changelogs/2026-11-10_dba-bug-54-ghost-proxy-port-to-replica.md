# gh-ost 连到只读副本报 `no such host` — 端口决策把 master 入口改成了 replica（DBA-bug 54）

**日期**: 2026-11-10
**作者**: mavis
**关联 commit**: 与本文件同 commit 提交 —— `fix(sql): gh-ost 连到只读副本 —— 端口决策改回配置端口 + 加只读副本预检拦截`（哈希以 `git log --oneline -1` 为准；发布记录另见 110 prod 发布 changelog）
**关联工单**: 110 prod wf#5059「联合承运运单表新增索引」（DdlGhostTask #62，`hly_platform`.`waybill_union_carrier`）
**优先级**: 高（业务 DDL 阻塞）
**根因类别**: 代码 bug（8/31 的端口探测修法在 MySQL 群场景下有害）

## 1. 现象

11/10 10:17 业务方反馈 110 prod `/gh_ost/progress/5059/?task_id=62` 失败：

```
预检报告:  binlog_format / disk_space / replication_privileges / alter_sql / table_type  全 PASS
错误信息:  dial tcp: lookup logisticsdbm on 114.114.114.114:53: no such host
状态:      task #62 failed, wf#5059 status=workflow_exception
```

## 2. 根因（两层叠加，与 DBA-bug 45 是**同一个坑的不同侧面**）

### 2.1 表面症状：DNS 解析不了 MySQL 群内部名

`logisticsdbm` / `logisticsdbs` 是 MySQL 群的内部 hostname，只在 DB 机器本地 `/etc/hosts` 里有，
Archery 机器（110 prod）用公共 DNS（114.114.114.114）解析不了。

gh-ost 1.1.10 连上实例后做复制拓扑探测，会去连它的 master 主机名 → 解析失败 → FATAL。

### 2.2 真正根因：端口决策把连接从 master 改到了只读 replica

`sql/extensions/ddl_gh_ost/services/db.py:_get_creds()` 里有一段 8/31 加的「探测 MySQL 真实 listen 端口」：

```python
actual_port = _detect_actual_mysql_port(host, port, user, password)
if actual_port is not None and actual_port != port:
    port = actual_port          # ← 把 gh-ost 的连接端口换掉
```

在 **MySQL 群（proxy / 端口转发）** 实例上，这个「修正」是**有害的**：

110 prod 实例 31「物流-好慧运-变更」配置 `172.20.2.20:6446`。
实测各入口端口背后的真实身份（11/10 生产只读探测）：

| 入口端口 | `@@hostname` | `@@read_only` | `@@super_read_only` | server_uuid | 真实角色 |
|---|---|---|---|---|---|
| **6446**（实例 31 配的） | **logisticsdbm** | **0** | 0 | bbeaf0ea-… | **master** ✅ |
| 3306 | logisticsdbs | **1** | **1** | 43402c5b-… | **只读 replica** ❌ |
| 6447（实例 32 配的） | logisticsdbs | 1 | 1 | 43402c5b-… | 只读副本（只读代理）|

完整因果链：

```
instance 31 配 172.20.2.20:6446 (proxy 读写端口 → master logisticsdbm)   ← 配置是对的
        │
        ▼  _get_creds() 探测 @@port
MySQL 应答 @@port = 3306 (MySQL 自身 listen 端口)                          ← 与配置端口不同
        │
        ▼  8/31 的逻辑: port = actual_port
gh-ost 实际连 172.20.2.20:3306                                         ← 从 master 掉到 replica!
        │
        ▼  gh-ost 发现落点是只读副本 (super_read_only=1)
gh-ost 执行 "Recursively searching for replication master"
        │
        ▼  解析 master 内部名 logisticsdbm
DNS 114.114.114.114 → no such host                                     ← 最终报错
```

### 2.3 为什么 `--skip-port-validation`（DBA-bug 46）治不了

DBA-bug 46（10/21）给 gh-ost 加了 `--skip-port-validation`，当时的结论是
「DNS 报错是 port 校验失败的连带后果，跳过 port 校验就根本走不到解析 hostname 那一步」。

**这个结论是错的**。日志对比（同一实例、同一张表）：

| | ghost-56.log（10/21，修复前） | ghost-62.log（11/10，修复后） |
|---|---|---|
| `inspector connection validated on ...` | **有**（port 校验那步） | **没了** ← 校验确实跳过了 |
| `binary logs validated on` | 172.20.2.20:3306 | 172.20.2.20:3306 |
| `Inspector initiated on` | logisticsdbs:3306 | logisticsdbs:3306 |
| `Recursively searching for replication master` | 有 | 有 |
| 终点 | `no such host` FATAL | `no such host` FATAL |

`--skip-port-validation` 只放宽 gh-ost 启动期的「连接端口 == `@@port`」自检，
**不改变连接实际落到哪个后端**。落点仍是 replica → 递归找 master → DNS 失败。

### 2.4 顺带暴露的第二个问题：预检查的也是 replica

`instance_cursor()` → `_connect_instance()` → `_get_creds()`，**预检用的是同一套端口**。
所以预检 5 项全 PASS，查的其实是**只读副本**的状态（binlog_format / disk_space / 权限 / 表类型）。
这解释了「预检全过但 gh-ost 秒挂」的诡异现象 —— 预检根本没检查到真正要改的那台库。

## 3. 影响

- 110 prod 上 `host=172.20.2.20` 的实例 31（物流-好慧运-变更）**只要走 gh-ost 必挂**，
  报错信息（DNS 解析失败）完全指不到真因，业务方/DBA 排查成本极高
- 同类风险实例：任何「proxy/端口转发 + 群内部 hostname」的 MySQL 群实例
- 8/31 注释里点名「6 个 6446 instance 中 3 个（5/26/31 cluster1/bg-replica1/logisticsdbm）配错」，
  其中 instance 31 的「配错」其实是**配对了、被代码改错**

## 4. 决策（产品负责人 11/10 拍板）

| 项 | 决定 |
|---|---|
| 这单（wf#5059 / task #62） | **先修 gh-ost，修好后重跑** —— 不走原生 ALTER 急用 |
| 根治范围 | **修端口决策 + 加只读副本预检拦截**（不写 /etc/hosts） |

## 5. 方案

### 5.1 改端口决策（核心）

`db.py:_get_creds()`：**不再用探测到的 `@@port` 替换配置端口**。探测保留，但只做诊断日志。

- 配置端口 = proxy/端口转发入口 → 保持配置端口，gh-ost 走 proxy 落到 master ✅
- gh-ost 的端口自检由既有的 `--skip-port-validation`（DBA-bug 46）兜住 ✅
- 8/31 的场景（配置端口是真 SSH tunnel）：连 tunnel 与连直连端口是**同一个实例**，改不改等价，无退化 ✅
- 配置端口真连不上：探测本来就失败（探测用配置端口连），拿不到 `@@port`，旧逻辑也救不了 —— **无退化** ✅

### 5.2 加只读副本预检拦截（第 6 关）

新增 `check_target_readonly`：探测落点身份（`@@hostname` / `@@read_only` / `@@super_read_only` /
`SHOW REPLICA STATUS`），落点是只读副本或只读实例 → **FAIL**。

失败消息必须直指真因，不能再让用户去猜 DNS：

> 目标实例落点是只读副本（`@@hostname=logisticsdbs`、`@@super_read_only=1`），
> DDL 必须打在 master 上。请检查 Archery 实例配置的主机/端口是否指向 master 入口。

预检在 **task 创建之前**跑（`views.py:506`），预检不过 → task 状态 `precheck_failed`，
业务方在进度页看到明确原因，不会再看到 `no such host`。

### 5.3 retry 时重跑预检（让拦截对存量 task 真正生效）

`views.py:retry()` 原来直接复用旧的 `precheck_passed`，不重跑预检。
这样「只读副本拦截」对 task #62 这类**存量 task** 完全无效（预检是旧代码下查 replica 得的）。
改为：retry 时用**当前**代码重跑预检，不通过 → task 转 `precheck_failed` + 明确原因。

### 5.4 summary 动态化

`run_all_prechecks()` 的 summary 写死了「5/5」「（N/5 失败）」，加到第 6 关后必须改成动态计算。

## 6. 改动清单

| 文件 | 改动 |
|---|---|
| `sql/extensions/ddl_gh_ost/services/db.py` | `_get_creds()` 不再替换端口；新增 `detect_target_identity()` |
| `sql/extensions/ddl_gh_ost/services/precheck.py` | 新增 `check_target_readonly()` 第 6 关；`run_all_prechecks()` 调用 + summary 动态化 |
| `sql/extensions/ddl_gh_ost/views.py` | `retry()` 重跑预检 |
| `tests/test_ddl_ghost_replica_guard.py` | 新增单测 |
| `docs/troubleshooting.md` | 补速查条目 |
| `scripts/dev_verify/_b54_setup2.sh` | 演练现场搭建（幂等，可从零反复跑） |
| `scripts/dev_verify/_b54_gen_cmd.py` | 生成 A/B 两条 gh-ost 命令 + 跑预检对照 |
| `scripts/dev_verify/_b54_final_ab.sh` | 跑 A/B + 结果核验 |
| `scripts/dev_verify/_b54_cleanup.sh` | 收场 |
| `scripts/dev_verify/_b54_push_110.sh` | 110 prod 发布脚本（暂存校验 → Py3.9 预检 → 备份 → 替换 → 只读验证 → 重启 → 日志） |
| `scripts/dev_verify/_b54_verify_110.py` | 110 prod 发布后**只读**验证（6 组断言，见 §7.10） |
| `scripts/dev_verify/README.md` | 补 `_b54_*` 章节（拓扑 / 用法 / 踩坑） |

> 未改任何上游文件；全部改动落在 `sql/extensions/ddl_gh_ost/` 扩展内。

## 7. 验证

### 7.1 生产只读探测（110 prod，11/10）

直连 172.20.2.20 各端口读 server 级变量（只读 SELECT/SHOW，未建表未写库）：

| 入口端口 | `@@hostname` | `@@port` | `@@read_only` | `@@super_read_only` | `server_uuid` | 角色 |
|---|---|---|---|---|---|---|
| **6446**（实例 31 配的） | **logisticsdbm** | 3306 | **0** | 0 | bbeaf0ea-… | **master** ✅ |
| 3306 | logisticsdbs | 3306 | **1** | **1** | 43402c5b-… | **只读 replica** ❌ |
| 6447（实例 32 配的） | logisticsdbs | 3306 | 1 | 1 | 43402c5b-… | 只读副本 |

同时确认 `172.20.2.20:6446` 的 `SHOW SLAVE HOSTS` 有一行（server_uuid=43402c5b-… = logisticsdbs），
即 logisticsdbs 确实注册为 logisticsdbm 的副本。

**这是全案的决定性证据**：实例 31 的配置（6446）指向 master，而 `@@port`（3306）指向只读副本。

### 7.2 134 dev 复刻拓扑（与生产同构）

生产用同一台机器的 3306 既能连 replica 又能报 `@@port`，134 dev 的主 MySQL 绑 `0.0.0.0:3306`
无法复刻，故起两个独立实例 + TCP 转发器：

```
127.0.0.9:16446 -> 127.0.0.2:3307   (X, master 角色: read_only=0, super_read_only=0, @@port=3307, 有测试表+5000行)
127.0.0.9:3307  -> 127.0.0.3:3308   (Y, 只读副本角色: read_only=1, super_read_only=1, Master_Host=b54ghostmaster)

instance 配置 = host 127.0.0.9, port 16446
b54ghostmaster —— 故意指向不可解析名（复刻 logisticsdbm），Archery 机器 getent 解析失败 ✅
```

### 7.3 端到端 A/B 真跑（核心证据）

**两条命令只差 `--port` 一个参数**，其余完全相同（含 `--skip-port-validation`）：

| | A = 旧行为（`--port=3307`，落只读副本） | B = 新行为（`--port=16446`，落 master） |
|---|---|---|
| 落点 | `Inspector initiated on archery:3308` | `Inspector initiated on archery:3307` |
| 副本探测分支 | `Recursively searching for replication master` ← **与生产同一分支** | 同样出现（X 无复制关系，直接过） |
| exit code | **1** | **0** |
| 结果 | `FATAL Error 1290 (HY000): The MySQL server is running with the --super-read-only option` | Copy 5000/5000 → magic cut-over → **迁移成功** |
| `idx_c2` | — | **已落地**（`SHOW INDEX` 命中） |
| 行数 | — | 5000 → 5000 **无损** |
| 残留影子表 | — | **无**（`_t_b54_gho` / `_t_b54_del` / `_t_b54_ghc` 全清） |

⇒ **端口决策就是成败的唯一变量**，因果闭环。

### 7.4 预检第 6 关对照（真实库上跑）

| 落点 | 结果 |
|---|---|
| master（`--port=16446`） | `6/6 通过`（binlog_format / disk_space / replication_privileges / alter_sql / table_type / **target_readonly** 全 PASS） |
| 只读副本（`--port=3307`） | `未通过：target_readonly（1/6 失败）` —— **只有新增这关 FAIL**，其余 5 关全 PASS |

⇒ 拦截精准，不会误伤正常实例。

### 7.5 general log 实录（副本侧分两段抓）

副本 general_log 由 `my.cnf` 直接打开（`super_read_only` 实例上 `SET GLOBAL` 会被拒 1290），
演练脚本分两段抓取：

**第 1 段 —— 预检阶段（新代码在真实 MySQL 上的探测）**

```
SELECT @@port                                              ← _detect_actual_mysql_port（仅诊断，不再改端口）
SHOW VARIABLES LIKE 'binlog_format'                       ← 预检第 1 关
SHOW VARIABLES LIKE 'datadir'                              ← 预检 disk_space
SHOW GRANTS                                               ← 预检 replication_privileges
SELECT @@hostname AS hostname, @@server_uuid AS server_uuid, @@read_only AS read_only   ← 新代码 detect_target_identity
SELECT @@super_read_only AS super_read_only                                           ← 新代码
SHOW REPLICA STATUS                                                              ← 新代码
SHOW SLAVE STATUS                                                                 ← 预检 table_type
```

⇒ **证实新代码的落点身份探测在真实 MySQL 上正常执行**，且 `@@port` 探测仍在跑（只做诊断）。

**第 2 段 —— gh-ost 自己在副本上发的 SQL**

```
select @@global.version
select @@global.hostname, @@global.port
select /* gh-ost */@@global.log_bin, @@global.binlog_format
show /* gh-ost */ table status from `b54_test` like 't_b54'
show columns from `b54_test`.`t_b54`
show slave status                                        ← gh-ost 查复制关系 (master 发现)
show /* gh-ost readCurrentBinlogCoordinates */ master status
select /* gh-ost */ get_lock('gh-ost::b54_test.t_b54', 0)   ← 第一个写操作 → 1290
```

⇒ 证实 gh-ost 1.1.10 用 `show slave status` 拿 master 身份；
`get_lock` 是副本上第一个写操作，**在这里撞上 super_read_only 自检 FATAL**。

### 7.6 单测

`tests/test_ddl_ghost_replica_guard.py` —— **14 项全绿**（134 dev, Django 5.2.16）：

| 组 | 覆盖 |
|---|---|
| 端口决策 | 探测到 `@@port` ≠ 配置端口时**保持配置端口**（★ 核心断言）/ 探测失败仍用配置端口 / 探测值相同不变 |
| 身份探测 | master / 只读副本 / 连接失败 三种返回 |
| 第 6 关 | 只读副本 → FAIL 且消息含「只读副本」「logisticsdbs」「master」；被设 read_only 的主库 → FAIL；正常主库 → PASS；探测失败 → FAIL |
| 编排 | 6 关 + summary 动态化（`6/6 通过` / `1/6 失败`） |
| 命令行 | `--port` 取配置端口、**不含** `@@port`、`--skip-port-validation` 仍在（DBA-bug 46 不能被修坏） |
| retry | 预检不通过 → 409 + **不启动 gh-ost** + task 转 `precheck_failed` |

### 7.7 全仓回归

**481 passed / 7 failed**（134 dev, Django 5.2.16, 2m08s）。
上一轮基线 467 passed / 7 failed → **新增 14 项全绿，失败数不变**；
7 个失败全是钉钉 OA 线既有夹具 bug（`test_dingtalk_person_notifier.py` 5 个 FK 1452 +
`test_dingtalk_oa_integration.py` 2 个），与本次改动无关，另立任务。

### 7.8 现场清理

134 dev 演练现场全部回收：X/Y 两个 mysqld 实例已停、转发器进程已 kill、`/tmp/b54` 已删、
主 dev MySQL 上误建的 `b54_test` 库已 DROP、端口占用复核只剩主库 3306。

### 7.9 演练脚本「从零重跑」自洽化（11/10 第二轮）

第一轮演练跑通后，把脚本集改成**可从零反复跑**（幂等），并在改动过程中又抓到两个会让人误判的坑：

| # | 坑 | 症状 | 修法 |
|---|---|---|---|
| 1 | `super_read_only=ON` **连账号管理都挡** | `CREATE USER 'root'@'%'` → `ERROR 1290` → 账号没建出来 → 走 TCP 报 `1130 Host '127.0.0.1' is not allowed` | Y 启动时 `super_read_only=OFF` → 建账号/复制关系/库表 → 再 `SET GLOBAL read_only=ON; SET GLOBAL super_read_only=ON` 锁死 |
| 2 | 副本上**没有同构数据** | gh-ost 落在 Y 上时早退在 `FATAL Error 1049 Unknown database 'b54_test'`，**走不到生产的失败点**（递归找 master），general log 也是空的 | 在锁只读之前给 Y 也建一份同名同结构的 `b54_test.t_b54` + 5000 行（副本本该有和 master 一样的数据） |

另修掉两个「报错被吞」的脚本问题：

- `setup2.sh` 加**幂等重置**（停旧实例 → kill 转发器 → `rm -rf /tmp/b54` → 从零建），
  并把 TCP 转发器源码**内联生成**（外置文件会被 `rm -rf` 一起删掉）
- 身份复核段原来用 `grep` 过滤输出，**把 `ERROR 1130` 一起吞了**，还因为 bash 双引号里
  `\t` 不展开导致判定永远不成立 → 改成 `awk` 按列判断 + 断言失败就 `exit 1` 中止演练

**修正后的完整重跑结果**（11/10 11:23，脚本集已自洽）：

```
setup2   → SETUP3_OK       （X master 角色 / Y 只读副本角色，身份复核全过）
final_ab → FINAL_AB_DONE
             A(旧行为 落只读副本): 失败 (rc=1) ✅ 且日志证实 Inspector 落在副本 3308
             B(新行为 落 master): 迁移成功, idx_c2 已落地 ✅
             数据无损: 5000 行 ✅
             无残留影子表 ✅
             预检对照: 落副本 target_readonly FAIL(1/6) / 落 master 6/6 通过
cleanup  → CLEANUP_OK      （134 dev 只剩主库 3306）
```

⇒ 与第一轮**结论完全一致**，且这次的 A 已经走到了**与生产相同的分支**
（`Recursively searching for replication master` + general log 实录 `show slave status`）。

### 7.10 110 prod 发布计划（脚本已就绪，待产品负责人点头）

**本次只发 3 个文件**，全在 `sql/extensions/ddl_gh_ost/` 扩展内：

| 文件 | 改动 |
|---|---|
| `sql/extensions/ddl_gh_ost/services/db.py` | 端口决策 + `detect_target_identity()` |
| `sql/extensions/ddl_gh_ost/services/precheck.py` | 第 6 关 + summary 动态化 |
| `sql/extensions/ddl_gh_ost/views.py` | `retry()` 重跑预检 |

**`runner.py` 不动** —— DBA-bug 46 的 `--skip-port-validation` 必须保留；
发布脚本 Phase 0 会先检查这个 flag 还在（`grep -c 'skip-port-validation'`），不在直接中止。

发布脚本 `scripts/dev_verify/_b54_push_110.sh` 的 10 个阶段：

| 阶段 | 内容 | 失败处理 |
|---|---|---|
| 0 | 环境快照（Python 版本 / 服务状态 / runner.py 的 md5 与 flag） | — |
| A | 暂存区 3 个文件 md5 双向校验 | 中止（未改动现网） |
| B | **110 prod 自己的 Py3.9 解释器** `py_compile` 预检 | 中止 |
| C | 基线 `manage.py check`（旧代码，确认环境本身干净） | 中止 |
| D | 备份到 `_bak_bug54_pre_push_20261110/`（逐字节 `cmp` 校验） | 中止 |
| E | 原子替换（`.b54new` + `mv`）+ 落盘后 md5 复校 | **自动回滚** |
| F | 修复后 `manage.py check` | **自动回滚** |
| G | Django 层**只读**验证（见下） | **自动回滚** |
| H | 重启 gunicorn + qcluster（两个都要，异步任务在 qcluster 里） | — |
| I | HTTP 层只读验证 | — |
| J | gunicorn / qcluster 日志异常行核查 | — |

**Phase G 的生产级只读验证**（`scripts/dev_verify/_b54_verify_110.py`，全程不建表不写库）：

| 组 | 断言 | 作用 |
|---|---|---|
| V1 | `detect_target_identity` / `check_target_readonly` 已加载 | 新代码确实在跑 |
| V2 | `_get_creds()` 返回的端口 == instance 配置端口（6446） | **核心断言：端口不再被 `@@port` 替换** |
| V3 | 配置端口(6446)落点 `read_only=0`、非副本 | 修复后的落点确实是 master |
| V4 | `@@port`(3306)落点 `read_only=1`、是副本、server_uuid 与 master 不同 | **生产级复现「旧代码会连到副本」** |
| V5 | 预检第 6 关：master 落点 PASS / replica 落点 FAIL，消息含「只读副本」「master」「落点 hostname」 | 拦截精准且直指真因 |
| V6 | summary 动态化（`6/6`、`1/6 失败`） | 不会再写死 5/5 |

⇒ V4 是最关键的一条：**它不需要跑 DDL，就在生产上证明「旧代码会落到只读副本」这个前提成立**，
与 §7.1 的端口身份实测互为印证。

**回滚**：备份目录 + 逐字节还原 + 重启两个服务；脚本内置自动回滚，
边界遵循既有纪律 —— 只在「新代码尚未对外服务过 + 可逐字节还原」时自动回滚。

**发布后**：由业务方重跑 wf#5059 / task #62 做 gh-ost 真跑验收（生产不代跑 DDL）。

## 8. 已知限制

1. **134 dev 复刻里旧行为的报错文本与生产不同**（复刻是 `Error 1290 super-read-only`，
   生产是 `dial tcp: lookup logisticsdbm ... no such host`）。
   原因：复刻的 Y 是**假副本**（复制线程连不上不可解析名），
   gh-ost 在副本上第一个写操作（`get_lock`）处就撞上 super-read-only 自检 FATAL，
   没走到「拿 Master_Host 后发起 DNS 连接」那一步；
   生产的副本复制是**连着的**（从 DB 机器可达 logisticsdbm），所以能走到 DNS 解析并失败。
   ⇒ **不影响结论**：两侧 A 都走到了**同一条分支**（`Recursively searching for replication master`
   + general log 实录 `show slave status`）；生产侧 §7.1 的端口身份实测 + 生产日志已 100% 锁定因果；
   复刻侧证明了「落点错 → 必挂；落点对 → 真跑成功」。
2. **gh-ost 1.1.10 的 master 发现逻辑未完全逆向** —— general log 证实它执行 `show slave status`，
   但「拿到 Master_Host 后在哪一步发起 DNS 连接」未完全定位（不影响本次修复方案）。
3. **未在 110 prod 真跑** —— 生产只做只读探测（§7.1）；真跑需发版后由业务方重跑 task #62。
4. **retry 现在会重跑预检** —— 预检不通过时 task 会从 `failed` 转成 `precheck_failed`，
   需重新 enable 才能再启。这是刻意的：否则新的「只读副本拦截」对存量 task 完全无效。
5. **`@@super_read_only` 探测失败时按 `None` 处理**（老版本 MySQL 无此变量），
   此时只靠 `@@read_only` + `SHOW REPLICA STATUS` 判定。

## 9. 顺带发现

1. **预检原来查的也是副本** —— `instance_cursor()` → `_get_creds()` 走的是同一套端口决策，
   所以「预检 5 项全 PASS」查的是**只读副本**的状态。这解释了「预检全过但 gh-ost 秒挂」。
   本次一并修掉（端口决策改了，预检自动连 master）。
2. **DBA-bug 46 的结论有误** —— 「跳过 port 校验就根本走不到解析 hostname 那一步」不成立，
   已在本文件 §2.3 用日志对比纠正。DBA-bug 46 的 `--skip-port-validation` 本身**仍然需要**
   （配置端口是 proxy 端口时 `@@port` 必然不等），只是它不治落点问题。
3. **演练脚本里的报错很容易被吞** —— 本轮两次「看起来跑通了其实没跑到关键分支」都是
   脚本问题：`grep` 过滤掉了 `ERROR 1130`、bash 双引号里 `\t` 不展开导致判定恒假。
   已改成 `awk` 按列判断 + 断言失败即 `exit 1`，**演练脚本自己失败要响**。
   ⇒ 这条也是本轮踩坑清单里最值得推广的一条（见 `scripts/dev_verify/README.md`）。

## 10. 关联文件

- `sql/extensions/ddl_gh_ost/services/db.py` —— 端口决策 + `detect_target_identity()`
- `sql/extensions/ddl_gh_ost/services/precheck.py` —— `check_target_readonly()` 第 6 关 + summary 动态化
- `sql/extensions/ddl_gh_ost/views.py` —— `retry()` 重跑预检
- `sql/extensions/ddl_gh_ost/services/runner.py` —— `--skip-port-validation`（DBA-bug 46，本次依赖它）
- `tests/test_ddl_ghost_replica_guard.py` —— 14 项单测
- 演练脚本（134 dev，幂等可从零重跑）：`scripts/dev_verify/_b54_setup2.sh`、`_b54_gen_cmd.py`、
  `_b54_final_ab.sh`、`_b54_cleanup.sh`；用法与踩坑见 `scripts/dev_verify/README.md`
- 前序 changelog：`2026-10-21_dba-bug-45-ghost-mysql-group-hostname.md`（同一 MySQL 群坑的第一次记录）、
  `2026-10-21_dba-bug-46-ghost-skip-port-validation.md`（当时结论有误，本文件 §2.3 纠正）

