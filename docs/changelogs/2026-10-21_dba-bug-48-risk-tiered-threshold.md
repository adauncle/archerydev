# DBA-bug 48：风险分档替代统一阈值

- 日期：2026-10-21
- 拍板人：阿达叔叔（2026-10-21 19:14，四项决策）
- 性质：smart 模式分流精度优化
- 关联：[[2026-09-16_v0-gh-ost-smart-mode]]（smart 模式初版）、[[2026-10-21_dba-bug-47-instant-add-column-native]]（INSTANT 短路）

## 背景

现有 smart 模式只用**一组阈值**（10 万行 / 100MB）判断所有 ALTER：

```python
if size_info["rows"] >= row_threshold or size_info["size_mb"] >= size_threshold_mb:
    is_big = True   # → gh-ost
```

问题在于**不同 ALTER 操作的风险差 3 个数量级**，却共用同一个判据：

| 操作 | 8.0.12~8.0.28 原生算法 | 锁写? | 耗时 |
|---|---|---|---|
| `ADD COLUMN` | **INSTANT** | 否 | **秒级**（DBA-bug 47 已短路） |
| `ADD COLUMN..AFTER` | INPLACE 重写 | 否 | ∝ 字节数 |
| `ADD INDEX` | INPLACE rebuild | 否 | ∝ 字节数 |
| `MODIFY COLUMN` | **COPY** | **是** | ∝ 字节数，阻塞业务 |
| `CONVERT CHARSET` | **COPY** | **是** | ∝ 字节数，最危险 |

`MODIFY COLUMN`（锁写）和 `ADD COLUMN`（秒级）用同一个阈值，是当前最大的结构性问题。

## 生产实测诊断（2026-10-21 19:1x，110 prod 只读）

### 1. 版本分布：**零个 5.7**

| ID | 实例 | 版本 |
|---|---|---|
| 5, 11, 17, 27, 29, 33 | prod core / history / ETC | 8.0.22 |
| 8, 9 | 物流-供应链 | 8.0.23 |
| 19 | prod devops 慢日志 | 8.0.24 |
| 26 | prod for bigdata 回写 | 8.0.40 |
| 31, 32, 34 | 物流-好慧运 | 8.0.43 |

**15 个业务实例全部 8.0.22+，5.7 = 0。**
→ 为 5.7 单独设阈值**没有意义**，本轮不做。

同时：8.0.29 以下有 11 个实例，8.0.29+ 有 4 个。
→ DBA-bug 47 定"`AFTER` 一律不走原生"的保守规则是合理的
（若按 8.0.29 放行，11 个实例仍会中招）。

### 2. 行数 vs 字节数：每行字节数跨度 13 倍

`hly_platform` 库实测：

| 表 | 估算行数 | 字节 | 平均每行 |
|---|---|---|---|
| `waybill_updown_work` | 168426 | 19.5 MB | 122 B |
| `waybill_ext` | 951275 | 184.4 MB | 203 B |
| `wh_request_log` | 339943 | 522.5 MB | **1612 B** |

→ **锁表耗时 ∝ 字节数，不 ∝ 行数。**同样是 15 万行，19.5MB 的表走 gh-ost 纯属浪费。
→ 阈值主判据应改为**字节数**，行数降级为展示信息。

### 3. `TABLE_ROWS` 估算精度：偏差仅 11.1%

实测 12 张大表，最大偏差 11.1%（`wh_request_log` 339943 vs 382196）。
MySQL 8.0 持久化统计信息相当准。

→ **推翻"必须改精确 `COUNT(*)`"的假设**，收益不大成本高，本轮不做。

### 4. 当前阈值命中分布

```
总表数 333
当前阈值命中(行≥10万 或 字节≥100MB): 21 表 (6.3%)
  行数命中 20 / 字节命中 8 / 灰区(两判据打架) 0
```

字节阈值敏感性：

| 阈值 | 命中表数 |
|---|---|
| ≥10 MB | 31 |
| ≥30 MB | 14 |
| ≥50 MB | 10 |
| ≥100 MB | 8 |
| ≥200 MB | 2 |

## 四项拍板（2026-10-21 19:14）

1. **COPY 类（MODIFY/CHANGE COLUMN、CONVERT CHARSET、ENGINE=、ROW_FORMAT=）**
   字节 **≥ 30MB → gh-ost**
2. **INPLACE 类（ADD/DROP INDEX、ADD COLUMN..AFTER、DROP COLUMN）**
   字节 **≥ 50MB → gh-ost**
3. **查不到表信息 / 版本 → 一律 gh-ost**（保守，与 DBA-bug 47 一致）
4. **先 134 dev 验证，再上生产**

## 已知缺陷修正：异常 fallback 方向反了

现有 `ddl_gh_ost/views.py` smart 分流：

```python
except Exception:  # noqa: BLE001
    logger.warning(...)
    # size_info 失败时 fallback 当小表处理
```

→ 查不到表信息 = `is_big=False` = **走原生 ALTER**。
如果失败原因是实例连不上或权限不足，生产大表上就是锁表事故。

这与 DBA-bug 47 定的"预判失败一律走 gh-ost"方向相反，本轮统一修正。

## 设计：统一风险评估服务

新增 `sql/extensions/ddl_gh_ost/services/table_risk.py`，三处调用点共用：

| 调用点 | 用途 |
|--------|------|
| `ddl_gh_ost/views.py` | smart 模式分流决策 |
| `sql/views.py` | 详情页大表红色 alert |
| `ddl_gh_ost/services/column_diff.py` | 字段 diff 检测告警 |

### 风险分档

```
ALTER 工单
    │
    ├─ 查 MySQL 版本 ─── 失败/解析异常 ──► gh-ost（保守）
    │
    ├─ 解析操作类型
    │    ├─ INSTANT 类（8.0.12+ 纯 ADD COLUMN）  → 原生，无视表大小
    │    ├─ COPY 类                               → 字节 ≥ 30MB ? gh-ost : 原生
    │    └─ INPLACE 类                            → 字节 ≥ 50MB ? gh-ost : 原生
    │
    └─ 查表字节数 ───── 失败 ──────────► gh-ost（保守）
```

### 字节阈值配置

| 配置项 | 默认 | 说明 |
|--------|------|------|
| `CUSTOM_DDL_RISK_COPY_THRESHOLD_MB` | 30 | COPY 类走 gh-ost 的字节门槛 |
| `CUSTOM_DDL_RISK_INPLACE_THRESHOLD_MB` | 50 | INPLACE 类走 gh-ost 的字节门槛 |
| `CUSTOM_DDL_RISK_BYTE_BASED` | `True` | 关闭后退回旧的行数+字节双阈值 |

保留 `CUSTOM_BIG_TABLE_ROW_THRESHOLD` / `CUSTOM_BIG_TABLE_SIZE_THRESHOLD_MB`
作为 `CUSTOM_DDL_RISK_BYTE_BASED=False` 时的旧行为回退，一键可退回。

## 兼容性

- 仅影响 `gh_ost_mode == "smart"`；
- `all_ghost` / `all_native` 语义不变；
- 详情页 alert 字段向后兼容（旧字段 `row_threshold` / `size_threshold_mb` 保留，
  新增 `risk_level` / `threshold_mb` / `threshold_source`）。

## 验证结果（134 dev 真跑，2026-10-21 19:1x ~ 19:4x）

演练环境：MySQL 8.0.22，三张不同字节数的表（阈值边界验证）：

| 表 | 行数 | 字节 |
|---|---|---|
| `bug48_tiny` | 2000 | 0.3 MB |
| `bug48_mid` | 57019 | 47.6 MB |
| `bug48_big` | 95019 | 78.6 MB |

`mid` 刻意落在 COPY(30MB) 与 INPLACE(50MB) 两个阈值之间，用于验证两级阈值独立生效。

### 单元测试：33/33 PASS

- INSTANT 类 5 例（末尾加列 / 带 COMMENT / 带库名 / 字面量默认值 / virtual generated）
- COPY 类 10 例（MODIFY / CHANGE / CONVERT / DEFAULT CHARSET / COLLATE / ENGINE= / ROW_FORMAT= / 混合子句）
- INPLACE 类 10 例（**AFTER** / FIRST / ADD INDEX / ADD UNIQUE KEY / ADD FULLTEXT KEY / DROP INDEX / DROP COLUMN / ADD CONSTRAINT / RENAME TO / ALGORITHM）
- UNKNOWN 类 5 例（空 SQL / CREATE INDEX / ALTER 无表名 / 非 ALTER）
- 配置项断言 + 一键回退开关

### E2E 路由矩阵：14/14 PASS

真实工单链路（test client → `POST /gh_ost/enable/`）：

| 表（字节） | 操作 | 风险档 | 期望 | 实测 |
|---|---|---|---|---|
| 0.3MB | ADD COLUMN | INSTANT | native | native ✓ |
| 47.6MB | ADD COLUMN | INSTANT | native | native ✓ |
| **78.6MB** | ADD COLUMN | INSTANT | native | **native ✓**（不看大小） |
| 0.3MB | MODIFY COLUMN | COPY | native | native ✓ |
| **47.6MB** | MODIFY COLUMN | COPY | **ghost** | **ghost ✓** |
| **78.6MB** | MODIFY COLUMN | COPY | **ghost** | **ghost ✓** |
| 0.3MB | CONVERT CHARSET | COPY | native | native ✓ |
| **47.6MB** | CONVERT CHARSET | COPY | **ghost** | **ghost ✓** |
| 0.3MB | ADD COLUMN..AFTER | INPLACE | native | native ✓ |
| 47.6MB | ADD COLUMN..AFTER | INPLACE | native | native ✓ |
| **78.6MB** | ADD COLUMN..AFTER | INPLACE | **ghost** | **ghost ✓** |
| 0.3MB | ADD INDEX | INPLACE | native | native ✓ |
| 47.6MB | ADD INDEX | INPLACE | native | native ✓ |
| **78.6MB** | ADD INDEX | INPLACE | **ghost** | **ghost ✓** |

关键：`47.6MB` 的表对 COPY 类走 gh-ost、对 INPLACE 类走原生 —— **证明两级阈值独立生效**，
不是共用一个数字。

### 模式兼容性：2/2 PASS

| 模式 | 期望 | 实测 |
|---|---|---|
| `all_ghost` | ghost | ghost ✓ |
| `all_native` | native | native ✓ |

## E2E 期间发现并修掉的两个问题

### 问题 1：部署遗漏（流程问题，非代码问题）

首次 E2E 14 项里 5 项 FAIL，且 summary 仍显示旧文案
（`smart 模式分流: 0 条大表 gh-ost + 1 条小表原生`）。

排查发现：远端 `views.py` 的 `DBA-bug-48` 标记数为 **0** —— 上一轮 scp + 重启的
复合命令因 PowerShell 内联引号解析失败**中断在 scp 之后、restart 之前**，
`views.py` 根本没传上去（只有 `table_risk.py` 到了）。

**教训**：scp 后必须显式验证标记数，不能假定"命令跑完=文件到位"。
后续改用「scp 每个文件后逐个 echo PUSHED/FAILED + 远端 grep 计数」的方式。

### 问题 2：INSTANT 短路顺序错 —— 表不存在时也被放行原生

修正部署后跑第三轮，发现：

```
表不存在  risk=instant  use_ghost=False degraded=False
```

根因：`evaluate_ddl_risk` 原本把 INSTANT 短路放在**查表之前**。
纯 ADD COLUMN 不需要查表就能判定 INSTANT，于是**表根本不存在时也直接放行原生**。

危害：表不存在时，走 gh-ost / precheck 会给出明确的"表不存在"错误，
走原生只会拿到一个含糊的 SQL 错误，DBA 排查方向被带偏。

与拍板"查不到表信息 → 一律 gh-ost（保守）"直接冲突。

修法：**把查表提到 INSTANT 短路之前**。先确认表存在，再谈算法。

```
修正后：
表不存在  risk=instant  use_ghost=True  degraded=True
         reason=查不到表 archery_dev.no_such_tbl_xyz，走 gh-ost（保守）
正常表(对照) risk=copy  use_ghost=False degraded=False
         reason=COPY 类操作，0.3MB < 30MB → 走原生
```

## 清理清单

- `DROP TABLE archery_dev.bug48_tiny` / `bug48_mid` / `bug48_big`
- 删除 51 个 `bug48*` 演练工单 + `SqlWorkflowContent` + 13 个 `DdlGhostTask`
- 全实例 `_` 前缀 ghost 表扫描：零残留
- 删除 134 dev `/tmp/_bug48*.py`、gh-ost 日志

## 遗留

- **8.0.29+ 的 `AFTER` / `DROP COLUMN` 其实也能走 INSTANT**（可省一次 INPLACE 重写）。
  本轮按拍板维持保守（走 gh-ost）。若未来放行，需注意 8.0.29–8.0.31 的
  INSTANT 行版本 redo log 崩溃恢复损坏缺陷（Percona XtraBackup 会拒绝备份）。
- `innodb_stats` 采样精度调优（`innodb_stats_transient_sample_pages`）未处理
  —— 实测偏差 11%，优先级低。
- 字节阈值目前是**静态配置**，未按实例实测吞吐自适应。

## 遗留

- 8.0.29+ 的 `AFTER` / `DROP COLUMN` 其实也能走 INSTANT（可省一次 INPLACE 重写）。
  本轮按拍板维持保守（走 gh-ost）。若未来想放行，需注意8.0.29–8.0.31 的
  INSTANT 行版本 redo log 崩溃恢复损坏缺陷（Percona XtraBackup 会拒绝备份）。
- `innodb_stats` 采样精度调优（`innodb_stats_transient_sample_pages`）未处理。