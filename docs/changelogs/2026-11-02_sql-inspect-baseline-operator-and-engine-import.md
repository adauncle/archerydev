# 巡检基线：放开运算符编辑 + 引擎内置基线纳管
- 日期：2026-11-02
- 模块：`sql`（扩展 `sql/extensions/sql_inspect/`）
- 关联调查：`docs/changelogs/` 同日「巡检基线覆盖度调查」（纯只读，无代码改动）
- 状态：**待 134 dev 真跑验证**
- 改动范围：**纯前端 + Archery 扩展层**（不改动 RaccoonX 上游任何文件）

---

## 1. 需求

产品负责人提问：「134dev 巡检基线中的参数是不是已经全部覆盖」。

调查结论（三条，见 §2）：

1. **判定层面 100% 覆盖** —— `inspection_baseline` 表里 mysql 的 13 条基线，每条都被 RaccoonX 的
   `_check_baselines()` 真正执行、判定、写入报告。
2. **Archery 侧只看到 FAIL/ERROR 是设计，不是漏** —— PASS 的 9 条只留在报告 docx 里。
3. **RaccoonX 存在【两套】基线，页面只管得着一套** —— 硬编码那 25 条完全读不到表，页面碰不着。

产品负责人拍板两件事：

- **决策 1**：修 `validate_password.policy` 的 ERROR 误报（当前值=期望值=MEDIUM 却报 ERROR）。
- **决策 2**：把引擎内置（硬编码）那套基线**纳管进表基线**，让页面能管。

---

## 2. 调查证据（本轮只读，代码未动）

### 2.1 覆盖度是真的

| 验证手段 | 结果 |
|---|---|
| `engine._check_baselines()` 调用点 | 渲染流程第 4 步，**无条件调用**；每条基线**自带 query_sql 独立执行**，与 `inspection_query`（巡检项配置）完全无关 |
| 报告 docx「基线配置检查结果」表 | 实测 **13 个数据行**，全在 |
| `dal._builtin_default_baselines()` vs `inspection_baseline` 表 | 逐 db_type 比对，**16 个有内置种子的 db_type 全部 100% 一致** |
| 状态分布 | PASS 9 / FAIL 2 / UNKNOWN 1 / ERROR 1 |

### 2.2 两条 FAIL 是真问题，ERROR 是 bug

| 参数 | 运算符 | 当前值 | 期望值 | 状态 | 性质 |
|---|---|---|---|---|---|
| `innodb_flush_log_at_trx_commit` | `>=` | 0 | 1 | FAIL | **真问题**（掉电丢事务） |
| `expire_logs_days` | `>=` | 0 | 7 | FAIL | **真问题**（binlog 不清理） |
| `query_cache_size` | `<=` | N/A | 0 | UNKNOWN | 正常（MySQL 8.0 已移除该变量） |
| `validate_password.policy` | `>=` | MEDIUM | MEDIUM | **ERROR** | **误报**，见 §3.2 |

### 2.3 两套基线并存（页面的盲区）

| | A. 表基线 `inspection_baseline` | B. 硬编码 `config_baseline.MYSQL_BASELINE_RULES` |
|---|---|---|
| mysql 条数 | **13** | **25** |
| 来源 | 数据库表，页面可编辑 | Python 源码里写死 |
| 读表吗 | — | **不读**（`grep inspection_baseline` 零命中） |
| 判定语义 | **达标判定**：符不符合期望值 | **差距提示**：离推荐值差多远（百分比） |
| 产出 | 基线章节 + FAIL/ERROR 进 Archery `InspectFinding` | **只渲染成报告「配置差距」章节**（docx 表 52） |
| 页面能改吗 | **能** | **完全碰不着** |
| 建议值来源 | 人工设定 | `calc_func` 动态算（按内存 / QPS / 表数量） |

两套**只重叠 8 条**：

- **表独有 5 条**：`local_infile`、`log_error`、`max_connect_errors`、`sql_mode`、`validate_password.policy`
- **硬编码独有 17 条**：`tmp_table_size`、`max_heap_table_size`、`innodb_log_buffer_size`、
  `binlog_expire_logs_seconds`、`table_open_cache`、`table_definition_cache`、`thread_cache_size`、
  `innodb_thread_concurrency`、`innodb_io_capacity`、`innodb_io_capacity_max`、`wait_timeout`、
  `interactive_timeout`、`sort_buffer_size`、`join_buffer_size`、`read_buffer_size`、
  `read_rnd_buffer_size`、`long_query_time`

**这就是「改了期望值却没反应」的根因**：页面改的是 A 套，B 套的建议值是代码算出来的，跟表无关。

---

## 3. 根因

### 3.1 根因 A：运算符在 Archery 侧被白名单挡住

RaccoonX 的 `PUT /api/inspection/baselines/<id>` **本来就接受 `operator` 字段**
（`modules/web/app.py::api_update_baseline` → `dal.update_baseline(operator=...)`），
但 Archery 侧：

- `services/baseline_client.py` 的 `MUTABLE_FIELDS` 白名单里**没有 `operator`**
- `templates/sql_inspect/baseline_list.html` 的「判定」列是**只读 `<span>`**，页面也没有运算符下拉

→ DBA 看到「运算符不对」也改不了。

### 3.2 根因 B：上游 `_compare_baseline` 对数值运算符只走数值

`modules/inspection/engine.py:2063`：

```python
elif operator in ['>', '>=', '<', '<=']:
    if current_num is None or expected_num is None:
        return 'ERROR'
```

而 `current_num = float("MEDIUM")` 抛 `ValueError` → `current_num = None` → **直接 ERROR**。

**运算符语义（上游 `_compare_baseline` 实测）**：
`=` / `!=` 走字符串全等；`>` `>=` `<` `<=` **只走数值**（比不了就是 ERROR）；
`BETWEEN` 走数值区间；`LIKE` 子串包含。

→ `validate_password.policy` 当前值 MEDIUM、期望值 MEDIUM，**值明明一样却报 ERROR**。

**后果**：每巡必报一条 HIGH，持续拖低健康分（实测 task 39 `health_score=64`，`risk_high=4` 里 2 条来自 baseline）。

### 3.3 根因 C：硬编码基线不读表

`modules/inspection/config_baseline.py` 的 `MYSQL_BASELINE_RULES` 是模块级常量，
`check_mysql_config_baseline()` 直接遍历它执行 SQL、算推荐值、算差距百分比，
**全程不碰 `inspection_baseline` 表** → 页面无从干预。

---

## 4. 方案与决策

### 4.1 决策 1：改运算符 —— Archery 侧放开，不改上游

- `MUTABLE_FIELDS` 增加 `"operator"`
- 页面「判定」列改成下拉，选项 = 上游支持的 8 个：
  `= != > >= < <= LIKE BETWEEN`
- **一并补上 `BETWEEN` 的 min/max 双输入框**：
  上游 `_compare_baseline` 支持 BETWEEN，`dal` 也有 `expected_value_min/max` 字段，
  但页面从来没暴露过 → 属既有功能缺口，本次顺带补齐。
  ⚠️ 若只放开 operator 而不给 min/max，用户把运算符改成 BETWEEN 会立刻产生一条 ERROR
  （`expected_value_min/max` 为空 → 上游 `return 'ERROR'`），所以两者必须同时做。
- 数据修正：把 `validate_password.policy` 的 operator 由 `>=` 改成 `=`
  → 当前值 MEDIUM == 期望值 MEDIUM → 字符串全等 → **PASS**，那条 HIGH 误报消失。

**验证过的上游语义安全性**：`dal.update_baseline()` 是「None = 不更新」语义，
只传 `operator` 不会把 `param_name` / `query_sql` / `expected_value` 写成 NULL。

### 4.2 决策 2：硬编码基线纳管 —— 种子 + 幂等导入，不改上游

**做法**：在 Archery 侧维护一份「引擎内置基线种子」，通过 RaccoonX 现成的
`POST /api/inspection/baselines` 写进 `inspection_baseline` 表。
- 数据真相仍在 RaccoonX 的 `inspection.db`（Archery 侧不建表，沿用 Phase 2 决策 4）
- **不改动 RaccoonX 上游任何文件**（红线）
- 导入**幂等**：已存在的 `param_name` 直接跳过 → 重复点按钮不会产生重复行
  （表上有 `UNIQUE(db_type, param_name)` 兜底）
- 入口：页面上的「从引擎内置基线导入」按钮（仅 DBA 可见可用）+ 可脚本调用的服务函数

### 4.3 决策 3：导入阈值用「合格线」，不用 B 套的「理想值」

**这是本方案最关键的一处判断。**

B 套的推荐值语义是「理想值」，且它的差距算法**只看绝对距离、不区分方向**
（`gap_pct = |current - recommended| / recommended * 100`）。

134 dev 实测（`/opt/raccoonx` 跑 `check_mysql_config_baseline()`，内存 62.65 GB）：

| 参数 | 当前值 | B 套推荐值 | B 套 gap_pct | B 套 severity |
|---|---|---|---|---|
| `max_allowed_packet` | 1.0G | 16.0M | 6300% | critical |
| `innodb_log_buffer_size` | 1.0G | 16.0M | 6300% | critical |
| `join_buffer_size` | 8.0M | 2.0M | 300% | critical |
| `max_connections` | 3000 | 46 | 6421% | critical |

→ **当前值比建议值「大得多」，B 套照样报 critical。**
如果照搬 B 套推荐值 + `>=` 运算符，导入后一次巡检会冒出一堆「配置得比建议还好」的误报。

**因此导入的阈值按「合格线」重新标定**：取各主流版本默认值中较小的一档，
保证**默认配置不报、明显偏离才报**；需要精细化的由 DBA 在页面上按业务调。

### 4.4 导入清单（上游 25 条 → 实际新增 16 条）

| 分类 | 数量 | 说明 |
|---|---|---|
| 上游 B 套总条数 | 25 | `config_baseline.MYSQL_BASELINE_RULES` 全量 |
| 明确不导入 | 1 | `innodb_thread_concurrency` —— MySQL 8.0 已废弃该变量；5.7 默认 0 表示自动计算，任何阈值都无法既不误报又有判定价值（见 §4.5） |
| **可纳管种子数** | **24** | = 25 − 1 |
| 其中：已存在 → 跳过 | 8 | 与表内已有基线同名（见 §2.3），**保留表内人工设定的值不动** |
| **实际新增** | **16** | 见下表 |

新增 16 条的合格线：

| 参数 | 运算符 | 期望值 | min | max | 风险 | 合格线依据 |
|---|---|---|---|---|---|---|
| `tmp_table_size` | `>=` | 16777216 | | | MEDIUM | MySQL 5.7/8.0 默认 16MB |
| `max_heap_table_size` | `>=` | 16777216 | | | MEDIUM | 同上 |
| `innodb_log_buffer_size` | `>=` | 16777216 | | | MEDIUM | 同上 |
| `binlog_expire_logs_seconds` | `>=` | 604800 | | | LOW | 7 天，与表内 `expire_logs_days >= 7` 对齐 |
| `table_open_cache` | `>=` | 2000 | | | MEDIUM | 8.0 默认 4000，取中间合格线 |
| `table_definition_cache` | `>=` | 2000 | | | MEDIUM | 8.0 默认 2000 |
| `thread_cache_size` | `>=` | 9 | | | LOW | 各版本默认 9 |
| `innodb_io_capacity` | `>=` | 400 | | | LOW | MySQL 5.7 默认 400 |
| `innodb_io_capacity_max` | `>=` | 800 | | | LOW | MySQL 5.7 默认 800 |
| `wait_timeout` | `BETWEEN` | | 300 | 600 | MEDIUM | B 套描述原文「建议 300-600 秒」 |
| `interactive_timeout` | `BETWEEN` | | 300 | 600 | MEDIUM | 同上 |
| `sort_buffer_size` | `>=` | 262144 | | | LOW | MySQL 8.0 默认 256KB |
| `join_buffer_size` | `>=` | 1048576 | | | MEDIUM | MySQL 5.7 默认 1MB |
| `read_buffer_size` | `>=` | 131072 | | | LOW | MySQL 5.7 默认 128KB |
| `read_rnd_buffer_size` | `>=` | 262144 | | | LOW | MySQL 5.7 默认 256KB |
| `long_query_time` | `BETWEEN` | | 1 | 10 | MEDIUM | 默认 10 秒；`0` 是「全量记录」的特殊值，属异常意图 |

**预期效果**：134 dev 上 mysql 表内基线 13 → **29 条**；
按上表合格线，预计新增 FAIL **2 条**（`wait_timeout` 2400 / `interactive_timeout` 2400），
全部是真实可讨论的问题，不是噪音。

### 4.5 为什么不纳管 `innodb_thread_concurrency`

- **MySQL 8.0**：该变量已废弃 → `SHOW GLOBAL VARIABLES LIKE 'innodb_thread_concurrency'` 返回空集
  → 基线判 UNKNOWN，永远不产生 FAIL/ERROR，纳管了也没意义。
- **MySQL 5.7**：默认值 `0` 表示「自动按 CPU 核数计算」，是**合法且推荐**的取值。
  任何 `>= N`（N > 0）的阈值都会把默认配置判成 FAIL → 纯误报。

两头都造不出有判定价值的断言，所以明确排除，并在页面上把「另有 1 条废弃参数不纳入」显示出来。

---

## 5. 改动清单

| 文件 | 改动 |
|---|---|
| `sql/extensions/sql_inspect/services/baseline_client.py` | `MUTABLE_FIELDS` 加 `operator`；新增 `OPERATORS` / `NUMERIC_OPERATORS` 常量；新增 `create_baseline()`（POST） |
| `sql/extensions/sql_inspect/services/baseline_seed.py` | **新建**：24 条可纳管引擎内置基线种子 + `EXCLUDED_PARAMS` + `normalize_operator()` + `import_engine_baselines()` 幂等导入 |
| `sql/extensions/sql_inspect/views.py` | `baseline_list` 加 `operators` / 纳管进度上下文；`api_baseline_update` 透传 operator/min/max 并校验 BETWEEN；新增 `api_baseline_import` |
| `sql/extensions/sql_inspect/urls.py` | 新增 `api/baseline_import/` 路由 |
| `sql/extensions/sql_inspect/templates/sql_inspect/baseline_list.html` | 运算符下拉 + BETWEEN min/max 双输入（双向联动）+ 「从引擎内置基线导入」按钮 + 判定说明条 |
| `tests/test_sql_inspect_phase2.py` | 新增 19 项单测（白名单 / 非法运算符 / 归一 / 种子结构 / 幂等 / 导入跳过 / operator 透传 / BETWEEN 校验 / 视图） |

---

## 6. 验证

### 6.1 单测

- [x] `tests/test_sql_inspect_phase2.py` **57 passed**（新增 19 项）
- [x] 全仓回归 **441 passed / 7 failed**
      （上一轮基线 422 passed / 7 failed → 422 + 19 = 441，failed 数不变）
      7 个 failed 全部是钉钉 OA 线既有夹具 bug：`ext_group_dingtalk_auditor.resource_group_id=25`
      但测试没建对应 `ResourceGroup` → FK 1452，与本次改动无关。

### 6.2 134 dev 真跑（已全部完成）

**导入真跑**（走 Archery 自己的 `import_engine_baselines()`，即页面按钮走的那条路）：

| 项 | 结果 |
|---|---|
| 基线条数 | **13 → 29 → 29** |
| 第 1 次新增 | **16 条**（正是 §4.4 的清单） |
| 第 1 次跳过 | **8 条**（表内已有，值未被覆盖 —— 逐条核对过 `sync_binlog` 期望值仍是 `1`） |
| 第 1 次运算符归一 | **1 条**：`validate_password.policy` `>=` → `=`，`expected_value` 保持 `MEDIUM` 不变 |
| 失败 | **0 条** |
| 第 2 次导入 | **新增 0 条**（幂等），跳过 24 条 |

**真巡检**（task id=40，实例 `archery` @172.20.2.134，状态 `success`）：

报告 docx「基线配置检查结果」章节 —— **29 行全在**，状态分布 **PASS 24 / FAIL 4 / UNKNOWN 1 / ERROR 0**：

| 参数 | 当前值 | 期望值 | 运算符 | 状态 |
|---|---|---|---|---|
| `validate_password.policy` | MEDIUM | MEDIUM | `=` | **PASS**（原 ERROR） |
| `innodb_flush_log_at_trx_commit` | 0 | 1 | `>=` | FAIL（真问题） |
| `expire_logs_days` | 0 | 7 | `>=` | FAIL（真问题） |
| `wait_timeout` | 2400 | 300.0 - 600.0 | BETWEEN | FAIL（纳管后新暴露） |
| `interactive_timeout` | 2400 | 300.0 - 600.0 | BETWEEN | FAIL（纳管后新暴露） |
| `query_cache_size` | N/A | 0 | `<=` | UNKNOWN（8.0 已移除，正常） |

运算符分布：`>=` 21 / BETWEEN 3 / `=` 2 / `!=` 1 / `<=` 1 / LIKE 1 —— 8 种里用了 6 种。

**Archery 侧 findings**（DBA 实际看到的）：7 条，分类 `{'baseline': 4, 'other': 1, 'transaction': 1, 'lock': 1}`。
- `[baseline] 基线: validate_password.policy` **已消失**（ERROR 修好）
- `[baseline] 基线: innodb_flush_log_at_trx_commit`（high）
- `[baseline] 基线: expire_logs_days`（low）
- `[baseline] 基线: wait_timeout` / `基线: interactive_timeout`（medium）
- **health_score 64 → 66**（少了一条 HIGH 误报）

**浏览器验收**（134 dev 真实页面）：

- [x] 「判定」列渲染成下拉，8 个运算符选项齐全
- [x] BETWEEN 行自动展开「最小值 ~ 最大值」，值正确带出（300.0 / 600.0）
- [x] 联动双向生效：`>=` → BETWEEN（区间框出现、期望值框隐藏）；BETWEEN → `>=`（期望值框带回 2000）
- [x] 真实保存链路：把 `table_open_cache` 的运算符改成 `>` 并保存 → 查 `inspection.db` 确认
      `operator` 真的变成 `>`；再改回 `>=` 保存 → 确认复原（**不留痕**）
- [x] 「从引擎内置基线导入」按钮显示「引擎内置基线可纳管 24 条（另有 1 条废弃参数不纳入），已全部纳管」
- [x] console **0 error / 0 warning**

### 6.3 生产发布

- [ ] **等产品负责人明确点头后再发 110 prod**（红线：未点头不得对 110 做任何状态变更）

---

## 7. 已知限制

1. **基线是全局的（按 db_type），不区分实例** —— 这是 `inspection_baseline` 表结构本身的限制
   （`UNIQUE(db_type, param_name)`，无 instance 维度）。不同规格的实例共用一套期望值，
   必然存在「这台太松、那台太紧」。要精细化只能按实例分组，或由 DBA 在页面上取折中值。
   本次导入的合格线按「各版本默认值中较小的一档」标定，正是为了让这个折中尽量不误报。
2. **B 套（硬编码那 25 条）本身仍会独立渲染成报告「配置差距」章节** —— 纳管后表基线里有了同名的，
   报告里会出现「同一个参数在两个章节各出现一次」。这是上游行为，本次不改上游，只在页面上标注来源。
3. **`innodb_thread_concurrency` 未纳入** —— 理由见 §4.5。
4. **运算符下拉给出 BETWEEN 后，若用户只改运算符不填 min/max，上游会判 ERROR** ——
   页面已做「选 BETWEEN 才显示 min/max」的联动，且保存前校验，
   但绕过页面直接调 API 仍可能产生 ERROR 状态。
5. **上游 `expected_value_min/max` 为 0 时 BETWEEN 会判 ERROR** ——
   `_compare_baseline` 写的是 `if expected_value_min and expected_value_max:`，
   数值 0 是 falsy → 直接 `return 'ERROR'`。本次 3 条 BETWEEN 基线的下界分别是 1 / 300 / 300，
   都不为 0，暂不触发；但 DBA 若把下界改成 0 就会踩到。属上游缺陷，本次未改上游。
