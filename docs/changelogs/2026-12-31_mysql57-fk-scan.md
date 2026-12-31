# MySQL 5.7 外键体检（110 prod 只读扫描）—— 1215 的真正根因是「迁移状态与实表不一致」

> **日期**：2026-12-31
> **阶段**：上线批次 Phase 4 之后 —— 用户指定的**只读体检**（扫 prod 的 MySQL 5.7 外键）
> **性质**：**全程只读**（只查 `information_schema` / 跑 `makemigrations --check --dry-run`），**未改动 prod 任何状态**
> **关联变更**：`sql/migrations/0001_initial.py`（**本次未改**，见 §7 待决项）
> **关联文档**：`docs/changelogs/2026-12-31_workflow-exec-order-phase4-mysql57-fk.md`（本次**更正其 §2 的归因**）

---

## 1. 口径：判定外键兼容性必须按「迁移状态」，不是实时模型

Django 建外键列时，列类型取自**被参照模型在迁移状态里的主键**：

```
ForeignKey.db_type(connection) → self.target_field.rel_db_type(connection)
```

`target_field` 来自 **migration state**，不是 `apps.get_models()` 的实时模型。
两者不一致时，结论会**完全反过来**：

| 判定口径 | prod 上算出的 `release_batch_item.workflow_id` | 结论 |
|---|---|---|
| 实时模型（`apps.get_models()`） | `integer` | 与实表 `int(11)` 一致 ⇒ **0 风险**（假结论） |
| 迁移状态（`MigrationLoader.project_state()`） | `bigint` | 与实表 `int(11)` 不一致 ⇒ **1215**（真结论） |

⇒ 第一版扫描脚本（`scripts/_prod_mysql57_fk_scan2.sh`）用的是实时模型，
报出"37 条风险"（其中 `int` vs `integer` 被当成不同类型的假阳性占绝大多数）；
修正版 `scripts/_prod_mysql57_fk_state_scan.sh` 改用迁移状态，才拿到真结论。

## 2. prod 外键全景：现有 56 条约束**全部自洽**

| 项 | 结果 |
|---|---|
| 约束总数 | **56** |
| 两侧类型不一致的 | **0** |
| 类型分布 | `int(11) → int(11)` 47 条 ／ `bigint(20) → bigint(20)` 7 条 ／ `varchar(32) → varchar(32)` 2 条 |
| 存储引擎 | 全部 InnoDB；被参照列都有索引 |

⇒ **prod 现有的外键是健康的**，这次 1215 只发生在"新建表"这一刻。

## 3. 1215 的真正根因：prod 的 `sql` 迁移基线是**残缺 stub**，且主键写成了 `BigAutoField`

`sql/migrations/0001_initial.py`（2026-09-17 手写，用 `SeparateDatabaseAndState` +
空 `database_operations` 解决 lazy reference）里声明的主键：

| 模型 | 基线里声明 | prod 实际列 |
|---|---|---|
| `sql.sqlworkflow` | `models.BigAutoField` ⇒ **bigint** | `int(11)` |
| `sql.instance` | `models.BigAutoField` ⇒ **bigint** | `int(11)` |
| `sql.users` | `models.BigAutoField` ⇒ **bigint** | `int(11)` |
| `sql.workflowaudit` | `models.BigAutoField` ⇒ **bigint** | `int(11)` |

⇒ 状态说 bigint、实表是 int ⇒ 指向这 4 张表的新外键列被建成 `bigint(20)`
⇒ MySQL 5.7 要求外键两侧类型完全一致 ⇒ **1215**；
MySQL 8.0 容忍整数类型宽度不一致 ⇒ **dev 全绿、prod 炸**。

### 3.1 更正上一份 changelog 的归因

`docs/changelogs/2026-12-31_workflow-exec-order-phase4-mysql57-fk.md` §2 写的是
「Django 3.2+ 的 `AutoField.rel_db_type` 返回 bigint」—— **这个归因是错的**。
prod（Django 4.2.30）实测：

```
settings.DEFAULT_AUTO_FIELD = django.db.models.AutoField
connection.data_types['AutoField']    = integer AUTO_INCREMENT
connection.data_types['BigAutoField'] = bigint AUTO_INCREMENT
SqlWorkflow._meta.pk 的 rel_db_type   = integer      ← 不是 bigint
```

⇒ bigint 的来源是**迁移基线里显式写的 `BigAutoField`**，不是 `AutoField` 本身。
结论不变（仍要用 `db_constraint=False`），但**根因位置变了**：要改的是迁移基线，不是 Django 行为。

## 4. 风险清单（按迁移状态判定）

**危险被参照表 4 张**（状态 pk 类型 ≠ 实表列类型）：
`sql_users` / `sql_instance` / `sql_workflow` / `workflow_audit`。

指向它们的外键字段共 **14 条**：

| 外键字段 | 状态建的类型 | 被参照列实际 | prod 现状 |
|---|---|---|---|
| `release_batch_item.workflow_id → sql_workflow.id` | bigint | `int(11)` | **无库级约束**（`db_constraint=False` 已规避） |
| `django_admin_log.user_id → sql_users.id` | bigint | `int(11)` | 已有约束，列类型自洽 |
| `ext_ddl_ghost_task.workflow_id / instance_id / audit_id` | bigint | `int(11)` | 已有约束，列类型自洽 |
| `ext_ddl_sync_pair.source_instance_id / target_instance_id / created_by_id` | bigint | `int(11)` | 已有约束，列类型自洽 |
| `ext_ddl_sync_history.source_workflow_id / target_workflow_id` | bigint | `int(11)` | 已有约束，列类型自洽 |
| `ext_ddl_sync_audit_log.operator_id` | bigint | `int(11)` | 已有约束，列类型自洽 |
| `ext_workflow_audit_external.audit_id` | bigint | `int(11)` | 已有约束，列类型自洽 |
| `ext_core_business_table.instance_id` | bigint | `int(11)` | 已有约束，列类型自洽 |
| `ext_dingtalk_oa_event_log.audit_id` | bigint | `int(11)` | 已有约束，列类型自洽 |

⇒ **只有"新建的表 + 新的外键"会踩雷**；已存在的 13 条不受影响（它们的列早已按 `int(11)` 建好且约束自洽）。
⇒ 今后凡是给这 4 张表**新增**外键字段，必须 `db_constraint=False`，
否则在 5.7 上建表即报 1215。

**字符串类差异 1 条（非风险）**：`mysql_slow_query_review_history.checksum`（状态 varchar(32)）
→ `mysql_slow_query_review.checksum`（实表 `char(32)`）。
两边字符集/排序规则都是 `utf8` / `utf8_general_ci` ⇒ MySQL 5.7 允许（长度不同、CHAR↔VARCHAR 均可）。

## 5. 第二颗雷：prod 跑 `makemigrations` 会生成"巨兽"迁移

同一份残缺基线让 prod 的状态缺了 26 个已存在的模型（`sql` app 的绝大多数表），
`manage.py makemigrations --check --dry-run` 在 prod 上要生成：

| 项 | 数量 | 后果 |
|---|---|---|
| 迁移文件 | 1 个（`sql/migrations/0010_...`） | — |
| 操作总数 | **132** | — |
| `Add field` | **87** | 列**早已存在** ⇒ migrate 报 Duplicate column |
| `Create model` | **28**（其中 **26 张表已存在**） | ⇒ migrate 报 Table already exists |
| `Alter field` | 8 | 含 `Alter field id on sqlworkflow` 等，会重建大表 |

精确口径（按模型真实 `db_table` 比对）：prod 实时模型 **61** 个，
其中 **33** 个在迁移状态里；**26** 个"表已存在但不在状态里" ⇒ 会被判成"要新建"；
只有 `redis_slow_query_review` / `redis_slow_query_review_history` 两张表是真要新建的。

⇒ **prod 上跑 `migrate` 必炸**，且是在第一个操作就炸。
⇒ 纪律：**prod 禁止跑 `makemigrations` / `migrate`**（除非专项并逐条核对操作）。

## 6. dev / prod 的迁移基线漂移（三方 md5）

| 位置 | `sql/migrations/0001_initial.py` md5 | 内容 | 主键声明 |
|---|---|---|---|
| 仓库（本地） | `05021222612b81bea7776da6422807dd` | 残缺 stub（5 个模型） | `BigAutoField` |
| 110 prod | `05021222612b81bea7776da6422807dd` | 同仓库 | `BigAutoField` |
| 134 dev | `fcda4a26d0174d5580b268a619cac148` | **完整基线**（全部 sql 模型） | `AutoField` |

⇒ dev 上那份**完整基线从未进仓库**，只在 dev 盒子上 ⇒
**dev 的迁移状态与 prod 不一致** ⇒ dev 算出来的 FK 列类型是 `int`、prod 是 `bigint`
⇒ **dev 永远复现不了 prod 的 1215**。

dev 上自己的待生成迁移只有 6 个操作（真实漂移）：
`permission` 的 Meta options、`sqlexportworkflow.group_id/group_name`、
`Alter field id on sqlexportworkflow`、`workflowaudit.workflow_type`、`workflowauditsetting.workflow_type`。

## 7. 结论与待决（**未实施**）

**已完成**：prod 外键全景、1215 根因定位、风险清单、makemigrations 地雷量化、dev/prod 基线漂移确认。

**未完成 / 待决**（都需要改 prod 或仓库，**本轮只扫不动**）：

| 选项 | 做法 | 收益 | 代价 |
|---|---|---|---|
| A | 把 prod / 仓库的 `sql/migrations/0001_initial.py` 换成**完整基线**（主键 `AutoField`，与 dev 一致） | ① 新外键类型与实表对齐 ⇒ 5.7 上可带真约束；② 巨兽迁移消失；③ dev/prod 可复现 | 改的是"已应用的历史迁移文件"（只改 state、不动库）；换完要复核 prod 的 `makemigrations --check` 只剩少量真实漂移 |
| B | 只把 stub 的 5 个 `BigAutoField` 改成 `AutoField` | 解决 1215 类型问题 | 巨兽迁移问题仍在（状态仍缺 26 个模型） |
| C | 不动基线，靠纪律规避：新外键一律 `db_constraint=False`；prod 禁止跑 `makemigrations`/`migrate` | 零改动、零风险 | 永久失去这 4 张表上的库级引用完整性；巨兽雷继续埋着 |

⇒ **倾向 A**，但它是 prod 变更，需单独授权。

## 8. 本次用到的脚本（均为只读，未落远端文件）

| 脚本 | 用途 |
|---|---|
| `scripts/_prod_mysql57_fk_scan2.sh` | 现有约束 + 按实时模型的 FK 兼容性（口径有盲区，见 §1） |
| `scripts/_prod_mysql57_fk_probe3.sh` | 主键类型溯源（模型字段类 / `rel_db_type` / 实表列类型） |
| `scripts/_prod_mysql57_fk_state_scan.sh` | **按迁移状态**的 1215 风险扫描（权威口径），参数：`<部署目录> <标签>` |
| `scripts/_prod_state_vs_db_tables.sh` | 迁移状态 vs 实表（真实 `db_table`）的精确差集 |
| `scripts/_env_mk_check.sh` | 基线 md5 + `makemigrations --check --dry-run` |
| `scripts/_prod_mk_drift_scale.sh` | 待生成迁移的规模统计 |
