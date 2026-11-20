# DdlSyncPair 唯一键改到「配对名」—— 同一个业务库可挂多条同步路线

> **日期**：2026-11-20
> **关联**：`docs/changelogs/2026-11-20_doris-sync-doris-target.md`（Doris 同步功能实现）
> **设计稿**：`docs/designs/2026-11-20_doris-sync-design.md`
> **决策**：产品负责人 2026-11-20 —— 「现有的和 doris 本身就是两条路线，不要动现有配置，
> 注意边界」「可以约束配对名，但是不能约束业务库实例 和 业务库名」
> **影响范围**：只改 `DdlSyncPair` 的唯一键 + 一个模型级校验。**现有库对一行不动。**

## 1. 现象

在生产准备建 Doris 路线库对时，表单报错：

> 含 业务库实例 和 业务库名 的 DDL 跨库同步库对 已经存在。

生产 19 个库对全是 `业务库(inst=5) → 历史库(inst=27)`，其中 **id=1 就是 `hly_accesscard`**
（白名单 439 张 / 黑名单 168 张 / history 23 条）—— 试点要用的正是这个槽位。

## 2. 根因

不是配置问题，是**模型表达能力的边界**。

`DdlSyncPair.Meta.unique_together = [("source_instance", "source_db")]` 表达的是
「**一个业务库只能同步到一个目标库**」。而 Doris 需求恰恰是
「同一个业务库**同时**同步到 MySQL 历史库 **和** Doris ODS 库」—— 两条路线是两条独立配置。

⇒ 唯一约束本身挡住了正确用法。Django 的 ModelForm 会自动把 `unique_together` 渲染成
字段级报错，所以现象就是表单保存时那句「含 业务库实例 和 业务库名 的…已经存在」。

> 同一条约束在 134 dev 演练时就撞过一次（当时是「临时把库对 id=1 切到 Doris 目标、
> 演练后恢复」绕过去的）—— 生产撞上是同一个根因，不是偶发。

## 3. 修法

### 3.1 唯一键改到「配对名」

| | 改前 | 改后 |
|---|---|---|
| 唯一键 | `(source_instance, source_db)` | **`name`（配对名，字段级 `unique=True`）** |
| 语义 | 一个业务库 → 一个目标库 | 一个业务库 → **多个**目标库（多路线） |

配对名是 DBA 自己起的可读名字，两条路线天然可区分：

| 路线 | 配对名 | 源 | 目标 |
|---|---|---|---|
| MySQL 历史库 | `hly_accesscard` | inst=5 / `hly_accesscard` | inst=27 / `hly_accesscard` |
| Doris ODS | `doris_ods_hly_accesscard` | inst=5 / `hly_accesscard` | inst=39 / `ods` |

migration `0006_ddlsyncpair_name_unique_multi_target`：
`AlterUniqueTogether(unique_together=set())` + `AlterField(name, unique=True)`。

### 3.2 保留的防护：完全重复的一对（源+目标全同）→ 模型 `clean()` 拦截

唯一键放开后，DBA 可能把「同一对源+目标」建两遍（配对名不同）——
**一个源工单会产出两个指向同一个目标库的镜像工单 → 同一条 DDL 执行两遍**
（ADD COLUMN 报列已存在；DELETE 会删两遍）。

按「唯一键只约束配对名」的口径，这一条**不放进 schema**，改在 `DdlSyncPair.clean()` 里挡：

- 放 `clean()` 而不是 `unique_together`：同时覆盖库对配置页表单与 Django admin
  （两者都会调 `full_clean()`）
- 报错带已有那条的配对名，DBA 一眼知道该编辑哪一条
- 编辑自己时按 `pk` 排除，不会误报

### 3.3 现有库对零改动

| 项 | 结果 |
|---|---|
| 19 个现有库对的行数据 | **一行不动**（migration 只改索引，不改任何行） |
| 现有库对的 `name` | 本来就互不相同（生产实测）→ 加唯一约束不冲突 |
| 现有 MySQL→MySQL 路线行为 | **完全不变**（本来就唯一，放宽约束对它们零影响） |
| 现有库对的同步表清单 / history | 不动（Doris 路线是独立一条，独立白名单、独立 history） |

## 4. 验证（134 dev 真跑）

### 4.1 单测

新增 `tests/test_ddl_sync_multi_target_pair.py`（9 项）：

| 用例 | 覆盖 |
|---|---|
| `test_same_source_can_have_two_different_targets` | 同一源库 + 两个不同目标 → 两条库对并存 |
| `test_pair_name_is_globally_unique` | 配对名唯一 |
| `test_exact_duplicate_pair_rejected_by_clean` | 源+目标全同 → `clean()` 拒绝，且报错带已有配对名 |
| `test_clean_allows_same_source_different_target` | 同源不同目标 → 放行 |
| `test_clean_does_not_false_positive_when_editing_itself` | 编辑自己不误报 |
| `test_one_source_workflow_produces_two_mirror_workflows` | 一个源工单 → 两个镜像工单，SQL 各自正确 |
| `test_two_routes_statement_scope_does_not_leak` | 两条路线语句范围不串味 |
| `test_mysql_route_only_still_produces_one_mirror` | 只开一条路线时行为与老代码一致 |
| `test_doris_route_only_delete_does_not_reach_mysql_route` | DELETE 只进 Doris 路线 |

改写既有测试 `tests/test_ddl_sync_bug51.py::test_source_workflow_matches_at_most_one_pair`
→ `test_source_workflow_matches_multiple_pairs_with_independent_idempotency`：
老测试断言的正是被本次设计变更取代的旧约束。

> **bug-51 要防的「重复镜像工单」没有被削弱**：幂等键仍然是 `(源工单, 库对)`，
> 每条路线内部仍然只产出一个镜像工单 —— 只是粒度从「源工单」变成「源工单 × 路线」。
> 改写后的测试同时断言了「两条路线各一个镜像工单」和「重复触发不会变成 4 个」。

ddl_sync 相关回归：**87 passed**（43 Doris + 9 新增 + 16 bug49 + 9 bug50 + 10 bug51）。

**全仓回归**（134 dev，`pytest tests/`）：**548 passed / 7 failed in 162.97s**
—— 7 个 failed 全是钉钉 OA 线的既有测试夹具 bug（`ext_group_dingtalk_auditor` 外键 1452），
与本次改动无关；基线 539 passed / 7 failed，本次 +9 正是新增的 9 项单测。

### 4.2 双路线端到端演练（134 dev）

靶场：134 dev 本地 MySQL（inst=2）+ 本地 Doris（inst=13）；
源工单走真实 `post_save` signal，镜像工单用**平台自己的** `execute_check` + `execute_workflow` 真跑。

| 断言 | 结果 |
|---|---|
| 一个源工单产出 **2 个** 镜像工单 | ✅ |
| MySQL 路线镜像 SQL = `ALTER TABLE accesscard_groupuser ADD COLUMN mt_probe_col INT NULL;` | ✅ |
| Doris 路线镜像 SQL = `ALTER TABLE \`ods_accard_accesscard_groupuser_df\` ADD COLUMN mt_probe_col INT NULL;` + `DELETE FROM \`ods_accard_accesscard_groupuser_df\` WHERE id = 3;` | ✅ |
| MySQL 路线**不含** DELETE（老路径只认 ALTER） | ✅ |
| Doris 路线**不含** DROP COLUMN → skipped，原因写明「只同步 ADD COLUMN 与 DELETE」 | ✅ |
| MySQL 路线**照收** DROP COLUMN（老行为不变） | ✅ |
| 两个镜像工单审核层 0 错 + 执行成功 | ✅ |
| 落地：MySQL history 表 +1 列；Doris 表 +1 列、行数 5 → 4 | ✅ |
| **现有库对 id=1 的配置字段全部未变** | ✅ |
| 现有库对 id=1 的同步表清单条数未变（11） | ✅ |
| 残留：Doris 路线库对 0 条、演练工单 0 条、演练 history 0 条 | ✅ |

**24/24 断言全部通过**（连跑两轮结果一致）。

### 4.3 边界确认（这次改动的核心诉求）

- 现有 19 个库对：**配置一行不动**（演练里逐字段比对通过）
- Doris 路线是**新增的独立一条**：独立白名单、独立 history、独立镜像工单
- 两条路线的语句范围天然分离，**互不串味**：
  - MySQL 历史库路线：收全部 ALTER，**不收 DELETE**（老路径行为）
  - Doris ODS 路线：只收 `ADD COLUMN` / `DELETE`，`DROP COLUMN` 等 skipped 并写明原因

## 5. 尚未执行的部分

110 prod 的 migration 0006 + 试点库对**尚未发布** —— 属生产 schema 变更，需单独授权。

试点库对拟配（待授权后执行）：

| 字段 | 值 |
|---|---|
| name | `doris_ods_hly_accesscard` |
| source_instance / source_db | inst=5 / `hly_accesscard`（与现有 id=1 同源） |
| target_instance / target_db | inst=39（prod for doris） / `ods` |
| target_table_prefix | `accard` |
| target_table_suffixes | `df,di`（候选集，算法挑真实存在的那张） |
| 同步表清单 | **144 张**（生产 ods 库 `ods_accard_*` 反查源表，严格 1:1，与现有 439 张互不相干） |

## 6. 关联文件

- `sql/extensions/ddl_sync/models.py` —— `name` 加 `unique=True` + 去掉 `unique_together` + `clean()`
- `sql/extensions/ddl_sync/migrations/0006_ddlsyncpair_name_unique_multi_target.py` —— 新建
- `sql/extensions/ddl_sync/forms.py` —— 配对名 help_text 更新
- `tests/test_ddl_sync_multi_target_pair.py` —— 新增 9 项
- `tests/test_ddl_sync_bug51.py` —— 改写 1 项（旧约束已随设计变更取代）
- `scripts/_doris_p2_route_drill.py` —— 双路线演练脚本
