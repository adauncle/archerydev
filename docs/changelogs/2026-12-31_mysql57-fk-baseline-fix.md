# MySQL 5.7 外键：把 `sql` app 的迁移基线从「残缺 stub」换成「完整 state」

> **日期**：2026-12-31
> **阶段**：上线批次 Phase 4 之后的**追查与治本**（用户选定方案 A）
> **变更文件**：`sql/migrations/0001_initial.py`
> **落位范围**：仓库 + 134 dev + 110 prod（**只改迁移文件，不动数据库**）
> **关联文档**：`docs/changelogs/2026-12-31_mysql57-fk-scan.md`（扫描与根因）、`docs/changelogs/2026-12-31_workflow-exec-order-phase4-mysql57-fk.md`（发布时那次 1215）

---

## 1. 为什么要改（根因，详见扫描报告 §3）

`sql/migrations/0001_initial.py` 是 2026-09-17 手写的**残缺 stub**：

- `state_operations` 只声明 **5 个模型**、每个只列 1~2 个字段；
- 主键写的是 `models.BigAutoField` ⇒ 迁移状态算出的 FK 列是 **bigint**；
- 而 prod 实表 `sql_workflow.id` / `sql_instance.id` / `sql_users.id` / `workflow_audit.audit_id`
  都是 **`int(11)`** ⇒ MySQL 5.7 拒绝建库级外键（**1215**），MySQL 8.0 容忍 ⇒ **dev 全绿、prod 炸**。

同一份 stub 还让 prod 的 `makemigrations` 想生成 **1 个迁移、132 个操作**
（26 个 `Create model` 打已存在的表、87 个 `Add field` 打已存在的列）⇒ **prod 上跑 migrate 必炸**。

## 2. 做法与关键取舍

### 2.1 换成完整 state，但**保留 `database_operations=[]`**

新基线的 state 取自 **134 dev 上 2026-09-17 09:56 生成的完整基线**
（md5 `fcda4a26d0174d5580b268a619cac148`，32 个 `CreateModel`，主键全部 `AutoField`），
整体塞进 `SeparateDatabaseAndState(database_operations=[], state_operations=[...])`。

**为什么不直接照抄 dev 那份（带真实 `CreateModel` 的建表操作）**：

- 完整基线里**已经包含** `sql/migrations/0002_v0_gh_ost_smart.py` 要加的
  `gh_ost_mode` / `native_alter_results` 字段 ⇒ 全新安装时跑到 0002 会撞 **Duplicate column**；
- 原 stub 的 `database_operations` 为空，语义是「**本迁移不碰数据库**」——
  保留这个语义 ⇒ 任何环境下这个迁移都只补状态、不建表、不改列，**零副作用**。

### 2.2 兼容性核对

- 基线由 Django **5.2.16** 生成、prod 跑 Django **4.2.30** ⇒ 逐项扫过 5.x 专有 API：
  `GeneratedField` / `db_default` / `condition=` / `CheckConstraint` / `db_comment` / `BigAutoField`
  **全部 0 命中**；`JSONField`（3.1+）、`Index` 两处均兼容。
- 基线里 `import mirage.fields` ⇒ 核对 **prod 的 venv（python3.9）里确实装了 mirage**（`site-packages/mirage`），
  且 prod 的 `PASSWORD_MIXIN_PATH` 默认值是 `sql.plugins.password:DummyMixin`，
  实时模型的 `password` 字段用的就是 `mirage.fields.EncryptedCharField`
  ⇒ **基线里的字段类与实时模型一致**（否则会出现一批 password 的 AlterField）。

### 2.3 改的是"已应用的历史迁移文件"

`sql/0001_initial` 在 110 prod / 134 dev 的 `django_migrations` 里**都已记录为 applied**
⇒ 本文件**不会重跑**、不改库，只影响**将来**的迁移状态。

## 3. 落位与验证

| 位置 | 落位前 md5 | 落位后 md5 | 备份 |
|---|---|---|---|
| 仓库 | `05021222612b81bea7776da6422807dd`（stub） | **`158e6069325ff57d15ca75b06791affc`** | git 历史 |
| 134 dev | `fcda4a26d0174d5580b268a619cac148`（完整基线） | **`158e6069325ff57d15ca75b06791affc`** | `/opt/archery/_bak_sqlbaseline_20261231_124357/` |
| 110 prod | `05021222612b81bea7776da6422807dd`（stub） | **`158e6069325ff57d15ca75b06791affc`** | `/dbdata/_bak_sqlbaseline_20261231_124415/` |

落位方式：`scp` 到 `.new` → `cat .new > 目标`（**截断写，保留 inode / 属主 / 权限**）→ 删 `.new`。
**不需要重启 gunicorn / qcluster**（迁移文件不进运行时），但仍跑了功能冒烟确认无回归。

### 3.1 dev（134）

| 检查 | 结果 |
|---|---|
| `manage.py check` | `System check identified no issues` |
| `makemigrations --check --dry-run` | **与替换前逐条相同**（仍是那 6 条真实漂移）⇒ state 等价、行为未变 |

### 3.2 prod（110）

| 检查 | 结果 |
|---|---|
| `manage.py check` | `System check identified no issues`（Django 4.2.30 成功加载新基线） |
| `makemigrations --check --dry-run` | **待生成操作从 132 个降到 6 个**（见 §4） |
| 状态口径外键扫描 | **1215 硬风险 14 条 → 0 条**；危险被参照表 4 张 → 1 张（仅剩 varchar/char 字符串差异，非整数问题） |
| 现有外键约束复核 | 56 条，仍 **0 条类型不一致** |
| 页面级冒烟 | **8/8 PASS**：工单列表页 200（含 `release_batch_id` / `rb-target-batch` / `rb-add-batch` 三个 DOM id）、上线批次列表页 200、实例页 200、在线查询页 200；会话行已清理 |
| 单元状态 | gunicorn / qcluster 均 active；journal 无 ERROR |

## 4. 效果量化

| 指标 | 换基线前 | 换基线后 |
|---|---|---|
| prod 状态口径的 1215 硬风险 | **14 条** | **0 条** |
| 危险被参照表（状态 pk ≠ 实表列） | 4 张 | 1 张（仅字符串差异） |
| prod `makemigrations` 待生成操作 | **132 个**（87 Add field + 28 Create model + 8 Alter field + …） | **6 个** |
| 仓库 / dev / prod 基线 md5 | 不一致（两种内容） | **三方一致** |

## 5. 副作用与遗留（**prod 仍禁止盲跑 migrate**）

换基线后 prod 剩余 6 条漂移：

| app | 操作 | 风险 |
|---|---|---|
| `ddl_gh_ost` | `Change Meta options on ddlghosttask` | 仅 Meta，**无 DDL** |
| `sql` | `Change Meta options on permission` | 仅 Meta，**无 DDL** |
| `sql` | `Alter field workflow_type on workflowaudit` | 会 ALTER 业务表 `workflow_audit` |
| `sql` | `Alter field workflow_type on workflowauditsetting` | 会 ALTER 业务表 `workflow_audit_setting` |
| `sql` | **`Create model SqlExportWorkflow`** | ⚠ **`sql_export_workflow` 表在 prod 早已存在** ⇒ 跑 migrate 会 **Table already exists** |

⇒ 结论不变但更精确：**prod 禁止跑 `makemigrations` / `migrate`**；
若将来必须跑，**逐条核对上面 5 条**，且 `Create model SqlExportWorkflow` 必须改成
`SeparateDatabaseAndState`（只补 state、不建表）。

### 5.1 新发现：dev 的迁移文件**领先于仓库**（未回灌）

三方 md5 比对（排除 site-packages 与备份目录）：

| 文件 | 仓库 / prod | dev |
|---|---|---|
| `sql/migrations/0003_v0_sql_export_workflow.py` | `851f9ddb…`（**缺 SqlExportWorkflow 的 state**） | `14d7bd87…`（补上了） |
| `sql/migrations/0005_v0_sql_export_max_rows.py` | `3bfbb056…` | `75849a4b…` |
| `sql/extensions/ddl_gh_ost/migrations/0007_alter_ddlghosttask_options.py` | **不存在** | 有（`1fd18ac4…`） |

⇒ prod 上那条 `Create model SqlExportWorkflow` 正是 **0003 旧版缺 state** 导致的；
`ddl_gh_ost` 那条 Meta 差异是 **dev 有 0007、prod 没有** 导致的。

⇒ **这三处需要单独回灌仓库并同步 prod**（本轮**未动**，属独立变更，需单独授权）。
在此之前：**dev 与 prod 的迁移文件仍不完全一致**，两边 `makemigrations` 的漂移清单也仍不同。

## 6. 关联

- `docs/changelogs/2026-12-31_mysql57-fk-scan.md` —— 只读扫描全景、根因、风险清单、巨兽迁移
- `docs/changelogs/2026-12-31_workflow-exec-order-phase4-mysql57-fk.md` —— 发布时那次 1215（归因已在其中更正）
- `docs/designs/2026-12-18_workflow-exec-order-dev-plan.md` §6 —— Phase 4 进度（已同步更新）
