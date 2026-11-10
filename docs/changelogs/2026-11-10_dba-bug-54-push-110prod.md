# 110 prod 发布记录 —— gh-ost 连到只读副本修复（DBA-bug 54）

- 日期：2026-11-10
- 模块：`sql`（gh-ost 扩展 `sql/extensions/ddl_gh_ost/`）
- 关联：`docs/changelogs/2026-11-10_dba-bug-54-ghost-proxy-port-to-replica.md`（根因 / 方案 / 验证）
- 授权：**产品负责人 2026-11-10 12:23 在当轮对话中明确点头**
- 状态：**已发布并验证生效**；gh-ost 真跑验收（task #62）由业务方点「重试」触发
- 发布脚本：`scripts/dev_verify/_b54_push_110.sh`（阶段 A~J）+ `scripts/dev_verify/_b54_verify_110.py`（只读验证 V1~V6）

---

## 1. 发布范围（3 个文件，全部在扩展内，不动任何上游文件）

| 文件 | md5（发布后） | 改动 |
|---|---|---|
| `sql/extensions/ddl_gh_ost/services/db.py` | `3abdded8efebea299d2197a62ae4232b` | 端口决策改回配置端口 + 新增 `detect_target_identity()` |
| `sql/extensions/ddl_gh_ost/services/precheck.py` | `2c5e521a3371faffb50a5743cf919f54` | 预检第 6 关 `check_target_readonly()` + summary 动态化 |
| `sql/extensions/ddl_gh_ost/views.py` | `0ca0640c7f5544f92d6411a027551b87` | `retry()` 重跑预检 |

**`runner.py` 未发布**，md5 保持 `ebeca788bf3b6acbcb49a0670453a16c` ——
DBA-bug 46 的 `--skip-port-validation` 必须保留（发布脚本 Phase 0 已核 `grep -c` = 3，在）。

## 2. 环境

| 项 | 值 |
|---|---|
| 110 prod 根目录 | `/dbdata/archery_v114_c9236a0` |
| Python / Django | 3.9.10 / 4.2.30（Py3.9 语法预检已用**生产自己的解释器**跑过） |
| 服务 | `archery-v114-gunicorn` / `archery-v114-qcluster`（两个都重启） |
| 端口 | 9123 |

## 3. 阶段结果

| 阶段 | 结果 |
|---|---|
| 0 环境快照 | gunicorn/qcluster 均 active；runner.py md5 记录、`--skip-port-validation` 命中 3 处 ✅ |
| A 暂存区 md5 | 3 个文件全部匹配 ✅ |
| B Py3.9 `py_compile` | 3 个文件全部通过 ✅ |
| C 基线 `manage.py check` | `System check identified no issues` ✅ |
| D 备份 | `_bak_bug54_pre_push_20261110/`，逐字节 `cmp` 校验通过 ✅ |
| E 原子替换 | 3 个文件落盘 md5 复校一致 ✅ |
| F 修复后 `manage.py check` | `System check identified no issues` ✅ |
| G Django 层只读验证 | `VERIFY_ALL_PASS` ✅（详见 §4） |
| H 重启 | gunicorn / qcluster 均 `active` ✅ |
| I HTTP | `/login/` 200；`/gh_ost/` 302 ✅ |
| J 日志 | gunicorn / qcluster **无 error 级条目**（restart 时的 SIGTERM 属正常） ✅ |

## 4. 生产级只读验证（Phase G 的 V1~V6）

全程只读 server 级变量 + 跑预检，**不建表、不写库、不执行任何 DDL**。

### 4.1 端口决策（V2）—— 核心断言

```
_get_creds() 返回 = (172.20.2.20, 6446)   ← instance 配置端口，没被替换 ✅
@@port 探测值      = 3306                   ← 旧代码会把这个当成连接端口（bug 根因）
```

### 4.2 落点身份（V3 / V4）—— 在生产上直接证实「旧代码会连到只读副本」

| 入口 | `@@hostname` | `read_only` | `super_read_only` | `is_replica` | 复制源 | 角色 |
|---|---|---|---|---|---|---|
| **6446**（instance 31 配的） | **logisticsdbm** | 0 | 0 | false | — | **master** ✅ |
| **3306**（`@@port` 指向） | logisticsdbs | 1 | 1 | **true** | logisticsdbm | **只读副本** ❌ |

两台 server_uuid 也不同（master `bbeaf0ea-…` / replica `43402c5b-…`），确认不是同一台。

### 4.3 预检第 6 关（V5）

| 落点 | 结果 |
|---|---|
| master（6446） | `6/6 通过（表大小 134 MB）` —— binlog_format / disk_space / replication_privileges / alter_sql / table_type / target_readonly 全 PASS |
| 只读副本（3306） | `未通过：target_readonly（1/6 失败）` —— **只有新增这关 FAIL**，其余 5 关全 PASS |

拦截消息（实跑原文）：

> 目标实例落点是只读副本（`@@hostname=logisticsdbs`、`@@super_read_only=1`、该实例是复制副本、复制源=logisticsdbm），
> DDL 必须打在 master 上；gh-ost 无法在只读副本上建影子表。请检查 Archery 实例配置的主机/端口是否指向 master 入口
> （MySQL 群场景下，同一 IP 的不同端口可能指向不同后端）。

⇒ 以后再有人把实例配到副本入口，**预检会在建工单前就拦下来**，报的是人话，不再是 `no such host`。

## 5. 备份与回滚

```
备份目录: /dbdata/archery_v114_c9236a0/_bak_bug54_pre_push_20261110
回滚命令: cd /dbdata/archery_v114_c9236a0 && \
  for f in sql/extensions/ddl_gh_ost/services/db.py \
           sql/extensions/ddl_gh_ost/services/precheck.py \
           sql/extensions/ddl_gh_ost/views.py; do \
    cp -p _bak_bug54_pre_push_20261110/$f $f; done && \
  systemctl restart archery-v114-gunicorn && systemctl restart archery-v114-qcluster
```

备份内容 md5（= 发布前的旧代码）：

```
321a1af6d6c86340465d68f244c60b34  sql/extensions/ddl_gh_ost/services/db.py
fc1e1f18f1be9c01e9f1be341fb12331  sql/extensions/ddl_gh_ost/services/precheck.py
11ebd98010b119295fa125177bb2508f  sql/extensions/ddl_gh_ost/views.py
```

## 6. 发布后的存量任务状态

| task | 状态 | 说明 |
|---|---|---|
| `DdlGhostTask #62`（wf#5059「联合承运运单表新增索引」） | `failed`，`error_message` = `dial tcp: lookup logisticsdbm on 114.114.114.114:53: no such host` | 原始故障信息保留；`precheck_passed=True`（旧代码下查副本得来） |

**重试路径已复核可用**（`views.py:retry()`）：

1. 入口条件：`status in (failed, cancelled)` ✅（当前 `failed`）+ `precheck_passed` 为真 ✅
2. 实例从 `task.workflow.instance` 取（ghost 任务的 `task.instance` 字段本身是 NULL，**不能**从 task 取）
3. **本次新增**：用当前代码重跑预检 —— 生产实测会过（6/6）→ 刷新 `precheck_report`
4. 通过 → task 重置为 `queued` → `start_ghost_process` → `running` + poller

⇒ 业务方在进度页点「重试」即可，gh-ost 会打在 master 上。
**生产不代跑 DDL**，真跑验收由业务方触发。

## 7. 遗留与注意

1. **业务方需通知**：wf#5059 / task #62 需要业务方点一次「重试」（通知由产品负责人负责，agent 不直接联系业务方）。
2. **gh-ost 1.1.10 的 master 发现逻辑未完全逆向** —— general log 证实它执行 `show slave status`，
   但「拿到 Master_Host 后在哪一步发起 DNS 连接」未完全定位（不影响本次修复）。
3. **生产副本的复制是连着的**（从 DB 机器可达 `logisticsdbm`），
   所以生产上的失败点是 DNS 解析，而 134 dev 复刻的失败点是 super-read-only 自检（详见根因 changelog §8.1）。
4. **同类风险实例待自查**：任何「proxy/端口转发 + 群内部 hostname」的 MySQL 群实例，
   现在都会在预检阶段被第 6 关拦下；已配置好的 master 入口实例不受影响。
