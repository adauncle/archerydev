# 110 prod 迁移纪律：维持「禁止跑 `makemigrations` / `migrate`」

> **日期**：2026-12-31
> **性质**：**决策记录 + 只读复核** —— 本轮全程未对 prod 做任何状态变更
> **决策**：用户 2026-12-31 明确选择「**维持禁止，纪律不变**」
> **适用范围**：110 prod（`172.20.2.110`，部署目录 `/dbdata/archery_v114_c9236a0`，MySQL 5.7.44 / Django 4.2.30）
> **不适用范围**：134 dev（`172.20.2.134`，MySQL 8.0.22 / Django 5.2.16）—— dev 是唯一真跑场地，迁移照跑
> **关联文档**：`2026-12-31_mysql57-fk-scan.md`（根因扫描）、`2026-12-31_mysql57-fk-baseline-fix.md`（换基线 + 回灌 3 处迁移）

---

## 1. 决策（写给以后接手的人）

**在 110 prod 上，禁止执行以下命令**（除单次、单独授权）：

| 命令 | 禁的原因 |
|---|---|
| `manage.py makemigrations`（不带 `--dry-run`） | 会把当前 6 条漂移固化成新的迁移文件，污染 prod 的迁移状态 |
| `manage.py migrate` | 见 §2 —— 至少 2 条操作会**直接失败**，1 条会 **ALTER 有业务数据的表的主键** |
| `manage.py migrate --fake` | 会伪造 applied 记录，让状态与实表继续背离（历史上正是这个操作掩盖了 `sql_export_workflow` 的缺失） |
| `manage.py migrate <app>` / `migrate <app> <name>` | 同上（按 app 收敛范围不改变结论） |

**允许**：任何**只读**诊断 —— `manage.py check`、`makemigrations --check --dry-run`、
`information_schema` 查询、`showmigrations`。

**改代码 / 改数据 / 重启服务等其它 prod 状态变更**，一律按既有红线执行：先获当轮授权。

## 2. 为什么禁（6 条漂移逐条判定，2026-12-31 只读复核）

prod 当前 `makemigrations --check --dry-run` 输出**恰好 6 个操作**，
待生成迁移文件名 `sql/migrations/0010_alter_permission_options_sqlexportworkflow_group_id_and_more.py`：

| # | 操作 | prod 物理现状 | 直接跑会怎样 |
|---|---|---|---|
| 1 | `Change Meta options on permission` | `sql.Permission.Meta.permissions` 是自定义菜单权限元组 | **无 DDL**（仅状态差异） |
| 2 | `Add field group_id to sqlexportworkflow` | 列**已存在**：`int(11) NOT NULL DEFAULT 0` | ❌ **Duplicate column** |
| 3 | `Add field group_name to sqlexportworkflow` | 列**已存在**：`varchar(100) NOT NULL DEFAULT ''` | ❌ **Duplicate column** |
| 4 | `Alter field id on sqlexportworkflow` | 实际 `bigint(20)`，迁移状态是 `int`（`AutoField`） | ⚠️ **真 DDL**：把**业务表主键**从 bigint 改成 int（该表 90 行业务数据） |
| 5 | `Alter field workflow_type on workflowaudit` | 实际 `int(11)`；差异只在 `choices`（状态里 3 项，模型已加 `SQL_EXPORT=4`） | 无 DDL（列类型未变），但仍是漂移 |
| 6 | `Alter field workflow_type on workflowauditsetting` | 同上 | 无 DDL，同上 |

另有两条**结构性遗留**（不在上面 6 条里，但同样让 prod 不能跑迁移）：

- `sql_export_workflow.instance_id` 物理类型仍是 **`bigint(20)`**（2026-10-09 用 ORM 版迁移建的，
  当时基线主键写的是 `BigAutoField`），与现在的迁移状态（`int`）不一致
  ⇒ 任何会 ALTER 这张表的迁移都必须先解决它。
- prod 的 `sql_export_workflow` / `workflow_audit` / `workflow_audit_setting` 都是**有业务数据的表**，
  不是空壳扩展表 ⇒ 迁移失败不会「回滚干净」，会留下半截状态。

## 3. 今天的只读复核结果（2026-12-31 14:40）

| 检查项 | 结果 |
|---|---|
| `makemigrations --check --dry-run -v 2` | **恰好 6 个操作**（与 §2 一致） |
| `sql_export_workflow` 列类型 | `id bigint(20)` / `instance_id bigint(20)` / `group_id int(11)` / `group_name varchar(100)` |
| `workflow_audit.workflow_type` / `workflow_audit_setting.workflow_type` | 均为 `int(11) NOT NULL` |
| `django_migrations` 已记录 | `sql`: 0001_initial、0001_dingtalk_oa_audit_driver、0002~0009；`ddl_gh_ost`: 0001~0007（0007 为 `--fake` 记录） |
| 迁移基线 md5（仓库 / dev / prod） | `158e6069…`（0001）、`c15df164…`（0003）、`a641bd83…`（0005）、`b7e13b46…`（ddl_gh_ost/0007）**四方一致** |
| prod 状态变更 | **无**（本轮只跑了只读诊断） |

复核脚本：`scripts/_prod_migration_drift_probe.sh`（经 `scripts/_ssh_stdin.py` 投喂到 prod 执行，**不落盘**）。

## 4. 解除条件（将来什么时候可以谈解封）

必须先在 **134 dev** 上把 6 条漂移消解成「`makemigrations --check --dry-run` 输出为空」，再同步到 prod：

| 操作 | 建议处置 |
|---|---|
| 2 / 3 `Add field group_id/group_name` | 改成 `SeparateDatabaseAndState`（**只补 state、不建列**） |
| 4 `Alter field id` | 二选一：把迁移状态改成 `bigint` 与实表对齐，或评估「ALTER 业务表主键」的代价后再定 |
| 5 / 6 `workflow_type` 的 choices | 把基线里的 choices 补上 `SQL_EXPORT=4`（与实时模型一致） |
| 1 `permission` Meta | 把基线的 `Meta.permissions` 补齐 |
| `instance_id` 的 bigint/int 差异 | 纳入同一批消解，避免后续再冒 |

⇒ 三条硬性前置：
① dev 上 0 操作；② prod 的 `--dry-run` 输出为空；③ **解封本身要用户单独授权**（红线：prod 状态变更须当轮同意）。

在满足这三条之前，**任何人不得在 prod 上跑 `makemigrations` / `migrate`**。

## 5. 与本纪律配套的发布纪律

- **两段式发布**：段 1 只上代码（总开关默认 off ⇒ 现网行为不变）；段 2 才开开关并做页面级冒烟。
- **重启 qcluster 前先查有没有在跑的后台任务**
  （`SELECT * FROM slowquery_collect_task WHERE status='running'`；有就等它跑完或先标终态）。
- **改完代码必须 `systemctl restart`**：gunicorn / django-q worker 不热加载；Django 模板走 cached loader。
- **改权限不需要重启**（每请求查库）⇒ 刷新页面即可。

## 6. 关联

- `docs/changelogs/2026-12-31_mysql57-fk-scan.md` —— 只读体检全景、1215 真正根因、巨兽迁移
- `docs/changelogs/2026-12-31_mysql57-fk-baseline-fix.md` —— 换完整迁移基线（硬风险 14 → 0）+ 回灌 dev 领先的 3 处迁移
- `docs/changelogs/2026-12-31_slowquery-collect-stale-reaper.md` —— 采集任务卡 running 的根因与兜底
- `docs/troubleshooting.md` §「数据库迁移纪律（110 prod）」—— 按现象反查入口
