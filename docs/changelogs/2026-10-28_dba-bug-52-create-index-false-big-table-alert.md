# DBA-bug 52 —— 空表误报"大表 DDL"（CREATE INDEX 被当成未知类型）

- **日期**：2026-10-28
- **模块**：`sql/extensions/ddl_gh_ost`（DDL 风险分档 / 大表 DDL 防呆）
- **严重度**：中（误报噪音；更实质的问题是**真实执行分流也会被带偏** —— 小表 CREATE INDEX 被强制走 gh-ost）
- **触发实例**：生产 `hly_mid_monitor.t_party_api`（0 行 / 0.1 MB），SQL 为 `CREATE INDEX idx_channel_id ON t_party_api (channel_id);`

---

## 1. 症状

业务方在 SQL 提交页点「检测」，一条**只有 0 行 / 0.1 MB** 的空表 DDL 弹出了红色告警：

```
⚠️ 检测到 t_party_api 是大表 DDL
行数 0 / 数据大小 0.1 MB (阈值: 100000 行或 100 MB)
大表 DDL 走原路径"立即执行"会<锁表>（业务写入阻塞几秒到几分钟）。
已自动勾选"启用 gh-ost 无锁变更"（业务方可手动取消）—— 提交后自动走 6 道预检，gh-ost 走完无需锁表。
```

阈值明明是 10 万行 / 100 MB，实际 0 行 / 0.1 MB，**差了三个数量级还判成大表**。

同一条 SQL 的审核结果本身是 `error`（这两条是业务 SQL 的真实问题，平台报得对）：

```
列 `t_party_api.channel_id` 不存在。
表 `t_party_api` 指定了太多索引，最多允许 5 个。
```

---

## 2. 根因

### 2.1 风险分类器只认 `ALTER TABLE`

`sql/extensions/ddl_gh_ost/services/table_risk.py::classify_alter_operation()`：

```python
cleaned = alter_sql.strip().rstrip(";").strip()
m = _ALTER_HEAD_RE.match(cleaned)
if not m:
    return RISK_UNKNOWN, "不是 ALTER TABLE 语句"
```

`_ALTER_HEAD_RE` 的正则只匹配 `ALTER TABLE <tbl> ...`。`CREATE INDEX ... ON tbl (...)`
**不是 ALTER TABLE** → 直接返回 `(RISK_UNKNOWN, "不是 ALTER TABLE 语句")`。

### 2.2 未知类型 → 保守走 gh-ost → 误判大表

`evaluate_ddl_risk()` 第 5 步：

```python
if risk in (RISK_UNKNOWN,):
    result["degraded"] = True
    result["reason"] = "无法识别 ALTER 类型(%s)，走 gh-ost（保守）" % matched
    return result
```

`use_ghost=True` 恒成立 → `build_big_table_alert()` 返回 alert dict → 前端渲染红色"大表 DDL"告警。

**注意执行顺序**：`evaluate_ddl_risk` 是先查表大小（第 3 步）再判未知类型（第 5 步），
所以 alert 里能显示出真实值 `行数 0 / 数据大小 0.1 MB` —— 这正是"数字很小却报大表"的由来：
**数字是真实查出来的，判定却是未知类型兜底给的。**

### 2.3 这不是"一张表"的特例，而是所有 CREATE INDEX 都会中招

`CREATE INDEX` 在本项目里**早就被认定为"等价 ALTER TABLE ADD INDEX"**（DBA-bug-10，
`sql/extensions/ddl_sync/services/sync_trigger.py:79` 的 `_CREATE_INDEX_PATTERN`），
但**风险分类器没跟上** —— 两处实现漂移。

后果分两层：

| 影响面 | 说明 |
|---|---|
| 提示层 | 提交页 / 详情页红色"大表 DDL"告警误报 + **自动勾选 gh-ost**（业务方被引导走重流程）|
| 执行层 | `ddl_gh_ost/views.py::_enable_ghost_for_workflow` 的 smart 模式分流同走 `evaluate_ddl_risk` → **小表 CREATE INDEX 也被强制走 gh-ost**（跑 6 道预检、起 gh-ost 进程），本可以一条原生 SQL 秒级完成 |

---

## 3. 修法

在 `classify_alter_operation()` 里补齐**独立索引语句**的识别，判为 INPLACE 类
（与 `ALTER TABLE ... ADD INDEX` 同风险等级）：

- `CREATE INDEX` / `CREATE UNIQUE INDEX` / `CREATE FULLTEXT INDEX` / `CREATE SPATIAL INDEX`
  → INPLACE，label `create_index`
- `DROP INDEX idx ON tbl` → INPLACE，label `drop_index`

### 为什么判 INPLACE 是安全的

| 事实 | 说明 |
|---|---|
| MySQL 5.7 / 8.0 的 `CREATE INDEX` 默认 `ALGORITHM=INPLACE, LOCK=NONE` | 只 rebuild 索引，不锁 DML |
| 与 `ALTER TABLE ... ADD INDEX` 风险等级一致 | 项目里本来就是这么等价处理的（DBA-bug-10）|
| INPLACE 阈值 50MB（DBA-bug-48 拍板）| 0.1MB 远低于阈值 → 走原生；真大表（如 500MB）仍命中 → 走 gh-ost，**防呆不失效** |

修完后：

- 0.1MB 空表 + CREATE INDEX → `use_ghost=False` → **不再报大表**，不再自动勾 gh-ost，
  直接走原生 SQL（秒级）
- 真大表 + CREATE INDEX → 50MB 阈值命中 → 仍走 gh-ost → **大表防呆依然有效**

**顺带**：`DROP INDEX` 独立语句之前也会落到"未知类型 → 保守"（虽然结果恰好是走 gh-ost，
但属于蒙对而不是判对），这次一并归位到 INPLACE。

---

## 4. 验证

### 4.1 134 dev 端到端真跑（唯一真跑场地）

造真表走**真实 HTTP 检测端点** `POST /gh_ost/column_diff/`（服务层 + HTTP 层双跑）：

| 场景 | 修复前 | 修复后 |
|---|---|---|
| A. 空表 (0 行 / 0.0 MB) + `CREATE INDEX` | 弹红色"大表 DDL" + 自动勾 gh-ost | **不弹**（`big_table_alert=None`）|
| B. 大表 (4083 行 / 256.5 MB) + `CREATE INDEX` | 弹大表 | **仍弹**（防呆没被修坏）|
| C. 空表 + `ALTER TABLE ADD COLUMN` | 不弹 | 不弹（回归）|

6 个断言（服务层 × 3 + HTTP 层 × 3）**全 PASS**，E2E 造的两张表已 drop，残留表数 = 0。

> 大表用 `LONGTEXT` + `INSERT ... SELECT` 自复制造到 234 MB 真实数据，
> 并 `ANALYZE TABLE` 刷新 InnoDB 统计（`information_schema.TABLES.DATA_LENGTH`
> 是估算值，刚建表不准 —— 这也是生产上"0.1MB"这类数字的来源）。

### 4.2 A/B 对照

把 `table_risk.py` 换回修复前版本（md5 `9dafc3b19b58296cd46cca26fc391950`，
`grep "DBA-bug 52"` = 0 确认是修复前代码）：

```
坏版本: 12 failed, 12 passed
  FAILED test_create_index_classified_as_inplace[6 个参数化用例]
  FAILED test_drop_index_classified_as_inplace
  FAILED test_production_sql_classified_as_inplace
  FAILED test_small_table_create_index_uses_native
  FAILED test_big_table_create_index_still_uses_ghost
  FAILED test_build_big_table_alert_none_for_small_table
  FAILED test_build_big_table_alert_present_for_big_table
修复版: 24 passed
```

### 4.3 回归

- 单测全量：**59 passed**（bug49 16 + bug50 9 + bug51 10 + bug52 24）
- `scripts/drill_sqlsubmit_big_table.py`（SQL 提交页大表防呆 drill，6 Case）：**全 PASS**
  - 大表 `accesscard_black_detail`（238310 行 / 134.3 MB）仍正确报大表
  - 小表 `accesscard_test_diff`（2 行）不报
  - HTTP 端点集成正常

### 4.4 过程中发现并修掉的一处 drill 期望过期

`drill_sqlsubmit_big_table.py` 的 Case F 一直报 `[MISS] 强烈建议勾选 gh-ost 提示`。
用**修复前**的 `table_risk.py` 跑同一个 drill 得到**完全相同**的 MISS —— 证明与本次改动
无关，是 drill 期望过期：模板文案在"提交页自动勾选 gh-ost"功能上线后已从
"强烈建议在上方勾选"改成"已自动勾选 '启用 gh-ost 无锁变更'"，drill 没跟着更新。

顺手把 drill 期望对齐当前模板（`已自动勾选`），恢复 6 Case 全绿 —— 留着它会让后续
每次验收都误以为大表防呆坏了。

---

## 5. 关联

- 上游代码：`sql/extensions/ddl_gh_ost/services/table_risk.py`
- 相关变更：[[2026-10-21_dba-bug-48-risk-tiered-threshold]]、
  [[2026-09-17_dba-bug-10-create-index-bypass-alter-check]]
- 决策人：产品负责人
