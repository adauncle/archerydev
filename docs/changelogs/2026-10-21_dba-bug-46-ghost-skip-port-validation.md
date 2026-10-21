# DBA-bug 46 gh-ost 在 MySQL 群实例上 DNS 解析失败修复 (skip-port-validation)

**日期**: 2026-10-21
**作者**: mavis
**关联 commit**: (待 commit)
**关联 issue**: DBA-bug 45 遗留项（本 changelog 是其长期修法）
**优先级**: 高 (群实例 / 端口转发实例上 gh-ost 完全不可用)
**用户授权**: 2026-10-21 18:17 阿达叔叔 "可以修复 gh-ost 识别 dns 域名问题了"

## 业务

DBA-bug 45 处置时只救了 wf#4996 一个工单（改 all_native 走原生），但**根因没修** —— gh-ost 跑在任何 MySQL 群实例 / 端口转发实例上都会失败。

10/21 18:17 阿达叔叔授权修复 DNS 识别问题。

## 根因（比 DBA-bug 45 更深）

instance 31（物流-用户中心-变更 `172.20.2.20`）拓扑（用户 18:20 补充）：

| 端口 | `@@hostname` | `@@port` | `read_only` | `super_read_only` | 角色 |
|---|---|---|---|---|---|
| **6446** | `logisticsdbm` | 3306 | 0 | 0 | **读写端口 → 路由到主库** |
| **6447** | `logisticsdbs` | 3306 | 1 | 1 | 只读端口 → 只路由到从库 |

失败链条：

1. Archery instance 配的是 `172.20.2.20:6446`（读写端口，路由主库）
2. gh-ost 连上去，MySQL 报 `@@port=3306`（真实端口）
3. gh-ost 1.1.10 严格校验 `@@port == 连接 port`，不匹配 → `FATAL unexpected database port reported: 3306`
4. **port 校验失败后，gh-ost 去"递归搜索复制主库"** → 读 `@@hostname` = `logisticsdbm` → DNS 解析
5. `logisticsdbm` / `logisticsdbs` 是 MySQL 群内部名，只在 DB 机器本地 `/etc/hosts` 有，Archery 机器上完全没有
6. → `FATAL dial tcp: lookup logisticsdbm on 114.114.114.114:53: no such host`

**关键洞察**：DNS 报错不是独立问题，而是 **port 校验失败的连带后果**。之前的分析（db.py:16-22 注释）以为是两个独立问题（port + hostname），实际只要跳过 port 校验，就根本走不到解析 hostname 那一步。

## 修法

`runner.py` `_build_ghost_command()` 加 `--skip-port-validation`。

### 生产实测（110 prod，全部 dry-run 不带 `--execute`）

| 方案 | rc | no_such_host | port_err | FATAL |
|---|---|---|---|---|
| 默认 flag | 1 | ❌ True | — | Yes |
| `--throttle-control-replicas=` | 1 | ❌ True | — | Yes |
| `--assume-master-host=:3306` | 1 | False | — | super-read-only |
| `--assume-master-host=:6446` | 1 | False | ❌ True | port err |
| **`--skip-port-validation`（最小方案）** | **0** | **False** | **False** | **No** |

日志确认（最小方案 rc=0）：
```
# Migrating `hly_platform`.`import_data`; Ghost table is `hly_platform`.`_import_data_gho`
# Migrating logisticsdbm:3306; inspecting logisticsdbm:3306; executing on archery
[FATAL] 0 处   [ERROR] 0 处
```

### 为什么不用 --assume-master-host

`--assume-master-host` 也能解 DNS，但：
- 指 6446（主库端口）会撞上 port 校验，必须再配 `--skip-port-validation`，两个 flag 叠加没必要
- 指 3306（真实端口）虽然能过 DNS，但 3306 是**只读端口** → `Error 1290: The MySQL server is running with the --super-read-only option`
- 用户确认 6446 才是读写端口，3306 直连是只读从库，架构上不该走

所以 `--skip-port-validation` 是**唯一最小且正确**的解。

### 为什么不用 /etc/hosts 静态记录

零代码，但要逐个维护（每个群实例一组 hostname），换机器/扩容要重加。`--skip-port-validation` 一行代码对所有端口转发 / 群实例统一生效。

### 附带收益

`db.py:71-79` 的「探测 MySQL 真实端口」逻辑（8/31 加的）本来是为了绕开这个 port 校验。`--skip-port-validation` 生效后这个探测不再必要 —— 但**先不动**，保守起见保留（它还兼有日志价值，且 `--skip-port-validation` 只是让 port 不匹配不再致命，两者不冲突）。

## 安全性评估

`--skip-port-validation` 只影响 gh-ost 的一个**启动期自检**，不影响迁移逻辑本身：

| 检查项 | skip 后行为 | 风险 |
|---|---|---|
| port 校验 | 跳过 | 无（6446 是用户确认的读写端口，路由到主库）|
| 复制拓扑探测 | 不触发（rc=0 日志无相关报错）| 无（`--allow-on-master` 已显式声明单机/允许主库）|
| 行数统计 / throttle / cut-over | 不变 | 无 |
| ghost 表创建 / binlog 同步 / 原子切换 | 不变 | 无 |

属于「放宽一项非致命自检」，不改变实际迁移行为。

## 变更内容

```python
# sql/extensions/ddl_gh_ost/services/runner.py  _build_ghost_command()
cmd = [
    ...
    "--assume-rbr",
    "--allow-on-master",
    ...
    "--verbose",
    "--default-retries=120",
    # CUSTOM-MODIFIED: DBA-bug 46 跳过 port 校验 @ 2026-10-21 @ mavis
    # 解群实例 / 端口转发实例的 no such host (详见 changelog)
    "--skip-port-validation",
]
```

## 验证清单

- [x] 根因定位（port 校验失败 → 连带触发 DNS 解析 → 内部 hostname 解析不了）
- [x] 生产 dry-run 实测 5 组 flag 组合（默认 / throttle / assume-master×2 / skip-port）
- [x] 确认最小方案 `--skip-port-validation` rc=0 无 FATAL
- [x] 确认无 ghost 表残留
- [x] changelog 落档（本文件）
- [ ] commit 落档本地 git
- [ ] 134 dev 部署 + drill
- [ ] 110 prod 部署 + drill（真跑一个 ghost task 验证端到端）

## 关联

- `sql/extensions/ddl_gh_ost/services/db.py:16-22` — 8/31 的注释预警了此坑但只修 port
- `sql/extensions/ddl_gh_ost/services/runner.py:84-116` — `_build_ghost_command` 本次改动点
- `docs/changelogs/2026-10-21_dba-bug-45-ghost-mysql-group-hostname.md` — wf#4996 单工单处置（长期修法即本 changelog）
- `docs/changelogs/2026-10-08-dba-bug-pure-non-alter-block-gh-ost.md` — api_workflow.py 的 gh-ost 相关兜底