# 上线批次 Phase 4 —— MySQL 5.7 的外键类型不兼容（110 prod 建表报 1215）

> **日期**：2026-12-31
> **阶段**：Phase 4（110 prod 发布）—— 发布过程中的**第二次拦截**
> **关联变更**：`sql/extensions/release_batch/models.py` / `migrations/0001_initial.py` / `migrations/0005_releasebatch_workflow_fk_no_constraint.py`
> **关联文档**：`docs/changelogs/2026-12-31_workflow-exec-order-phase4-precheck.md` §2.1

> **⚠ 归因更正（2026-12-31 晚些时候补）**：本文 §2 把 bigint 的来源写成
> 「Django 3.2+ 的 `AutoField.rel_db_type` 返回 bigint」—— **这个归因不准确**。
> prod（Django 4.2.30）实测 `AutoField.rel_db_type` 返回的是 **integer**；
> bigint 的真正来源是 `sql/migrations/0001_initial.py` 这个残缺迁移基线里
> 显式写的 `models.BigAutoField`。详见
> `docs/changelogs/2026-12-31_mysql57-fk-scan.md` §3.1。
> **修法不变**（仍用 `db_constraint=False`），但**要改的是迁移基线，不是 Django 行为**。

---

## 1. 症状

110 prod 段 1 发布，落位 29 个文件全部成功、`.env` 检查通过，**卡在 migrate**：

```
Applying release_batch.0001_initial...
MySQLdb.IntegrityError: (1215, 'Cannot add foreign key constraint')
```

现场取证：

| 项 | 结果 |
|---|---|
| `release_batch` / `release_batch_item` / `release_batch_log` | **三张表已建**（MySQL DDL 不在事务里 ⇒ 半截状态） |
| 其中已建成的外键 | 2 条：`release_batch_item.batch_id → release_batch.id`、`release_batch_log.batch_id → release_batch.id` |
| **没建成**的那条 | `release_batch_item.workflow_id → sql_workflow.id` |
| `django_migrations` 里 `release_batch` 记录 | **空**（迁移没记成功） |

## 2. 根因

**MySQL 版本不同**：

| 主机 | MySQL |
|---|---|
| 134 dev | **8.0.22** |
| 110 prod | **5.7.44** |

MySQL **8.0 放宽了外键的类型要求**（整数类型之间可以互指），**5.7 不允许** ——
外键列与被参照列的类型必须完全一致。

而这一条恰好对不上：

| | 类型 |
|---|---|
| Django 给外键列建列 | `bigint(20)`（**更正**：不是 `AutoField` 的行为，而是 `sql/migrations/0001_initial.py` 里显式写的 `models.BigAutoField`，见 `2026-12-31_mysql57-fk-scan.md` §3.1） |
| prod 的 `sql_workflow.id` | **`int(11)`**（这张表是历史遗留，早于 Django 3.2） |
| dev 的 `sql_workflow.id` | `int` —— 但 dev 是 MySQL 8.0，**bigint → int 的外键被允许** ⇒ dev 上建得出来 |

⇒ 同一份迁移，dev 通过、prod 报 1215。**这是"dev 全绿、prod 真跑炸"的又一种形态**：
根因不是代码写错，而是**运行环境的老版本 + 历史遗留表结构**。

## 3. 修法（只去掉数据库级约束，ORM 关系完全不变）

### 3.1 模型

`sql/extensions/release_batch/models.py` 的 `ReleaseBatchItem.workflow` 加 `db_constraint=False`：

```python
workflow = models.OneToOneField(
    "sql.SqlWorkflow",
    on_delete=models.CASCADE,
    related_name="release_batch_item",
    verbose_name="工单",
    db_constraint=False,   # MySQL 5.7 不允许 bigint 外键指向 int 列
)
```

⇒ 只去掉**数据库级**约束：`item.workflow` 的 ORM 访问、级联删除、唯一性（OneToOne 的
UNIQUE 索引）**全部照旧**，只是 MySQL 不再替我们强制这条引用完整性。

### 3.2 迁移

| 文件 | 动作 | 原因 |
|---|---|---|
| `migrations/0001_initial.py` | 该字段加 `db_constraint=False` | prod 上 0001 是**全新应用** ⇒ 改这里，它建表时就不建约束 |
| `migrations/0005_releasebatch_workflow_fk_no_constraint.py`（新增） | `RunPython` **幂等**删除 `release_batch_item` 上指向 `sql_workflow` 的外键（存在才删） | dev 上 0001 是**改动前**应用的 ⇒ 库里还留着那条约束 ⇒ 靠 0005 删掉，使 **dev 与 prod 表结构一致** |

⇒ 0005 不用 `AlterField`：0001 改过之后，**迁移状态**里该字段已经是 `db_constraint=False`，
`AlterField` 反而会在 prod 上尝试删一条并不存在的约束而报错。

> 反向迁移**不重建**这条约束 —— 重建在 MySQL 5.7 上本来就会失败。

## 4. 验证

| 检查 | 结果 |
|---|---|
| `makemigrations release_batch --check`（dev） | **No changes detected**（模型与迁移状态一致） |
| dev `migrate release_batch` | 0005 应用成功 ⇒ 打印「已删除外键约束 release_batch_item_workflow_id_…_fk_sql_workflow_id」 |
| dev 外键现状 | 只剩 `release_batch_item.batch_id → release_batch`（内部引用，类型一致） |
| dev 单测 | release_batch 子集 **222 passed**（新增 1 条模型单测：`workflow` 的 `db_constraint is False`，且 ORM 关系仍在） |
| 110 prod | 重新 migrate 成功（0001~0005 全 applied）、三张表建成、**无**指向 `sql_workflow` 的外键 |

### 4.1 顺手更正一条预检事实

预检文档原先按「项目基线是 MySQL 8.0」记的，**110 prod 实际是 MySQL 5.7.44**（dev 是 8.0.22）。
已在预检文档 §2.1 补上这一行 —— 这类"环境比预期老"的事实，**只读预检阶段就要查**
（`SELECT VERSION()` 一条 SQL 的事），否则会在发布当天才炸。

## 5. 处置过程中的两处"自己踩的坑"

| 坑 | 现象 | 修法 |
|---|---|---|
| `dumpdata` 的参数写成**模型名** | `CommandError: No installed app with label 'auth_permission'` | 写成 `auth.Permission contenttypes.ContentType` |
| `showmigrations release_batch` 在 app **还没落位**时查 | `CommandError` ⇒ 脚本 exit 2 | 落位前只查 `sql`；落位后再查 `release_batch` |
| `information_schema.TABLE_CONSTRAINTS` 里查 `REFERENCED_TABLE_NAME` | `1054 Unknown column` | 该列在 `information_schema.KEY_COLUMN_USAGE` 里 |

⇒ 三处都是**脚本自身的错**，不是产品缺陷；但它们让 prod 发布脚本连跑三次才过，
已在 `scripts/_prod_rb_stage1.sh` / `_prod_rb_stage1_fix.sh` 里修正。

## 6. 遗留

| 项 | 说明 |
|---|---|
| 失败迁移留下的 3 张空表 | 已删（删前验过行数全为 0，且 `django_migrations` 无记录 ⇒ 是本次失败迁移自己建的，Django 不认识，不删就没法重跑迁移） |
| prod 的 MySQL 5.7 | 老版本，其它模块若有同类"bigint 外键指向 int 列"的问题，同样会在 prod 炸、dev 不炸 ⇒ 值得单开一轮扫一遍 prod 现有表的外键类型 |
