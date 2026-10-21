# DBA-bug 47：8.0.12+ INSTANT ADD COLUMN 直走原生

- 日期：2026-10-21
- 拍板人：阿达叔叔（2026-10-21 18:51，四项决策全部取推荐项）
- 性质：smart 模式分流优化（不是 bug fix，是能力扩展）
- 关联：[[2026-09-16_v0-gh-ost-smart-mode]]（smart 模式初版）

## 背景

smart 模式目前**只按表大小**分流：

```
smart 模式:  ≥10万行 或 ≥100MB  → gh-ost
             否则                 → 原生 ALTER
```

问题：业务方最常见的 DDL 就是 `ALTER TABLE ... ADD COLUMN`。在 MySQL 8.0.12+ 上
这属于 INSTANT 算法（只改数据字典元数据，不动表数据），**耗时与表大小无关**。
让一个 5000 万行的表为了一次秒级加列去跑 gh-ost（建 ghost 表 + 全量拷贝 + binlog 追平 + 换表），
是纯粹的资源浪费。

## 技术依据

| 事实 | 来源 |
|------|------|
| INSTANT ADD COLUMN 自 **8.0.12** 起支持 | MySQL 官方 InnoDB Online DDL 文档 / 淘宝内核月报 |
| **8.0.12–8.0.28 仅支持末尾加列**，`AFTER col` 会**静默降级 INPLACE** | CSDN《MySQL8.0新特性解读》 |
| 根因是**存储格式硬约束**：instant column 只能追加到行尾，没有位置概念 | 淘宝内核月报《8.0 Instant Add Column功能解析》 |
| 8.0.29+ 才支持任意位置加列（AFTER/FIRST） | 同上 |
| 不满足 INSTANT 时若显式指定 `ALGORITHM=INSTANT`，MySQL **立即报 1845/1846** 而非静默降级 | MySQL 错误码文档 |

阿达叔叔原话：「如果预判实例是 8.0.12+，可以考虑直接走原生。前提是仅限
`ALTER TABLE xx ADD COLUMN xx`，`ALTER TABLE xx ADD COLUMN xx AFTER xx` 不允许走原生。」

——经核实与 MySQL 实现层约束完全一致。

## 四项拍板决策（2026-10-21 18:51）

1. **预判失败一律走 gh-ost**（保守）。查不到 MySQL 版本 / 表信息查不到 / 版本号解析异常
   → 全部视为"不确定能否秒级完成" → 走最安全的在线方案。
   **注意：这一条与现有 `_get_table_size_info` 的 fallback 方向相反**（现有代码在
   查不到表大小时当小表处理，见 `views.py` smart 分流段）。生产 DDL 上"查不到就当小表"
   是危险方向，本次新增的判断必须反过来。
2. **强制追加 `ALGORITHM=INSTANT`**。把最终判断权交给数据库本身：万一预判有偏差，
   MySQL 立刻报错终止，绝不静默降级成 INPLACE 重写全表。错误暴露在执行当场，
   而不是等业务报警。
3. **版本门槛严格 8.0.12+，AFTER/FIRST 一律不走原生**。不依赖 8.0.29 新特性，
   也规避 8.0.29–8.0.31 的 INSTANT 行版本 redo log 崩溃恢复损坏已知缺陷。
   AFTER 语句继续走 gh-ost。
4. **134 dev 真跑验证通过后再发布 110 prod**。

## 设计：三重门 + 一道兜底

一条 ALTER 想走原生，必须**同时**满足：

```
门 1  版本门   instance 的 MySQL >= 8.0.12
门 2  形态门   SQL 是纯 ADD COLUMN，且：
                 - 无 AFTER / FIRST
                 - 无 ALGORITHM / LOCK 子句
                 - 无分区子句
                 - 新列不是 AUTO_INCREMENT / PRIMARY KEY / STORED generated
                 - 默认值不是函数表达式（NOW() / UUID() 等）
门 3  表条件门 table:
                 - ENGINE = InnoDB
                 - ROW_FORMAT != Compressed
                 - 无全文索引 / 空间索引
                 - 非临时表 / 非分区表
                 - TOTAL_ROW_VERSIONS 未达上限（8.0.29+ 可查）
兜底          生成的 SQL 强制追加 ALGORITHM=INSTANT
```

任意一门不通过或判断不确定 → 走 gh-ost。

## 开关与环境变量

| 名称 | 默认 | 说明 |
|------|------|------|
| `CUSTOM_GH_OST_SMART_INSTANT_ADD_COLUMN` | `True` | 总开关，可关掉回到旧行为 |

## 影响面

- 仅影响 `gh_ost_mode == "smart"`。
- `all_ghost` 保持"全部走 gh-ost"语义不变（用户显式指定，不做自动降级）。
- `all_native` 不受影响（本来就全原生）。
- 预判发生在 `enable` 阶段（建 task 时分流），执行阶段只负责追加 ALGORITHM 子句。

## 验证结果（134 dev 真跑，2026-10-21 18:5x ~ 19:0x）

演练环境：MySQL **8.0.22**（正好落在 8.0.12~8.0.28 区间，`AFTER` 确实走不了 INSTANT），
两张 **12 万行**大表（远超 smart 模式 10 万行阈值，老逻辑必然判为大表走 gh-ost）。

### 单元测试：54/54 PASS

形态门 30 例 + 版本解析 12 例 + ALGORITHM 追加 4 例，
覆盖 `AFTER` / `FIRST` / 多子句 / AUTO_INCREMENT / PRIMARY KEY / STORED generated /
默认值函数 / ADD INDEX / 分区子句 / LOCK / ALGORITHM / 各类非 ALTER 等边界。

### E2E 四场景（真实工单链路）

| 场景 | SQL | 期望路由 | 实际 | 结果 |
|------|-----|---------|------|------|
| S1 | 12万行表 `ADD COLUMN _b47_ok INT NULL COMMENT '...'` | 原生 instant | `route_reason=instant` | PASS |
| S2 | 12万行表 `ADD COLUMN _b47_after INT NULL AFTER id` | gh-ost | ghost task #115 | PASS |
| S3 | `gh_ost_mode=all_ghost` + `ADD COLUMN` | gh-ost（不自动降级） | ghost task #116 | PASS |
| S4 | `MODIFY COLUMN name VARCHAR(200), ALGORITHM=INSTANT` | 立即报错 | `ERROR 1845`，**0.001 秒** | PASS |

S1 工单页 summary 正确输出：

```
smart 模式分流: 0 条大表 gh-ost + 1 条 INSTANT 快速加列 (8.0.12+ 秒级原生) + 0 条小表原生 (共 1 条 ALTER)
```

S1 落地验证：新列存在 / 12 万行不变 / `SUM(amt)` 完全一致 / 新列非空 0 行 / ghost 表零残留。

S4 安全网实测输出：

```
ERROR code=1845 in 0.001s
msg: ALGORITHM=INSTANT is not supported for this operation. Try ALGORITHM=COPY/INPLACE.
name type now: varchar(64)  (未变成 varchar(200))
```

——预判万一有偏差，MySQL 会在 1 毫秒内拦下，不会偷偷重写全表。

### A/B 对照（开关注入 vs 关闭）

| 组 | `CUSTOM_GH_OST_SMART_INSTANT_ADD_COLUMN` | 路由 | 执行耗时 |
|----|------|------|---------|
| A | `True` | instant 原生 | **39 ms** |
| B | `False` | 退回 gh-ost（老行为） | — |

A 组数据校验：行数 120000 不变、`SUM(amt)=21600180000` 前后完全一致、ghost task 数 = 0。
B 组证明**开关能安全回退**，注入 settings 出问题也不会把生产带进沟里。

## E2E 期间发现并修掉的两个问题

### 问题 1（我自己的 bug）：列级 COMMENT 被误拦 → 首轮 S1 全部走 gh-ost

首轮实测 S1 未命中 instant，`native_alter_results` 为空，反而建了 ghost task #110。
定位到 `check_alter_shape()` 的 `_NON_PURE_ADD_PATTERNS` 里有一条 `comment` 规则，
把 `ADD COLUMN c INT NULL COMMENT 'xxx'` 也拦了。

**列级 COMMENT 是列定义的一部分，不影响 ALTER 走哪种算法，加了照样能 INSTANT。**
业务方写新字段几乎必带 COMMENT，拦掉它等于让整个特性形同虚设。

更糟的是我那个单元测试用例把这条标成了"应 False"，等于**把 bug 一起测成了 PASS**。
已删除该规则，并把用例改成正向断言（列级 COMMENT 应放行）+ 新增表级 COMMENT 反向用例。

修完单元测试 54/54，S1 正常命中 instant。

### 问题 2（既有代码缺陷）：全原生工单无法启动 → 特性形同虚设

S1 路由修好后，`POST /gh_ost/start/` 返回 **404**：

```
{"ok": false, "error": "工单没有关联 ghost task，请先启用 gh-ost"}
```

根因：`start()` 视图原来第一件事就是查 ghost task，查不到直接 404 返回。
8.0.12+ 大表 ADD COLUMN 走原生后，一个工单里可能**一条 ghost task 都没有**，
`_trigger_native_alters()` 永远调不到 → 特性等于没做。

大表加字段恰恰是最常见业务场景，这不是边缘 case，是特性上线即触发的阻塞。

修法：`start()` 视图在"没有 ghost task 但有 pending 原生 ALTER"时，
跳过 ghost 启动流程直接跑原生，并返回汇总：

```json
{"ok": true, "status": "success", "native_only": true,
 "native_total": 1, "native_success": 1, "native_failed": 0,
 "message": "全部 1 条 ALTER 走原生 INSTANT，已完成"}
```

只有"既没有 ghost task 也没有待执行原生 ALTER"才返回 404。

## 清理清单

- `DROP TABLE archery_dev.bug47_instant` / `bug47_after`（两张 12 万行演练表）
- 删除全部 `bug47*` 演练工单 + `SqlWorkflowContent` + `DdlGhostTask`
- 扫描全实例 `_` 前缀 ghost 表：零残留
- 删除 134 dev `/tmp/_bug47*.py`、`/var/log/archery/gh_ost/ghost-11x.log`

## 遗留

- **5.7 与 8.0.12+ 的 smart 阈值优化仍未处理**（`CUSTOM_BIG_TABLE_ROW_THRESHOLD` /
  `CUSTOM_BIG_TABLE_SIZE_THRESHOLD_MB`）。本改动是在 smart 分流**之前**加了一道
  INSTANT 短路，不改变原有阈值语义，但阈值本身在不同 MySQL 版本上的表现仍需单独评估。