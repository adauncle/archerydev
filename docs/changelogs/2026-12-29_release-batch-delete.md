# 上线批次 —— 删除批次功能

> **日期**：2026-12-29
> **功能**：上线批次列表页 / 批次看板增加「删除批次」入口
> **关联**：
> - `docs/designs/2026-12-18_workflow-exec-order-design.md` §5.6 / §6 / §7
> - `docs/changelogs/2026-12-29_workflow-exec-order-phase6.md`（成员资格放宽）
> - `docs/changelogs/2026-12-28_workflow-exec-order-phase2.md`（写操作与留痕）
> **影响范围**：主改 `sql/extensions/release_batch/`（本项目自有 app）；
> `sql/models.py` 增一个权限码、`sql/templates/sqlworkflow.html` **不动**。
> **生产环境**：**零改动** —— 本轮只在 134 dev 验收，生产发布未授权。

---

## 1. 症状 / 需求

批次是 DBA 排上线顺序的工具，但**只能建、不能删**：

| 场景 | 现状 |
|---|---|
| 批次名写错了 / 选错主组 | 只能留着，不能删 |
| 批次里的工单都移出去了，批次空了 | 空批次一直挂在列表里 |
| 一次上线结束后，批次历史堆在列表页 | 没法清理 |

现有能力只有「中止批次」—— 中止只是解除顺序约束，批次行仍在列表里。

## 2. 设计

### 2.1 删除语义

| 对象 | 删不删 |
|---|---|
| `ReleaseBatch`（批次行） | **删** |
| `ReleaseBatchItem`（批次成员） | **级联删**（FK `on_delete=CASCADE`） |
| `SqlWorkflow`（**工单本身**） | **不删** —— 删除批次只是取消「这几张单一起上线」的编排，工单及其执行历史原样保留 |
| `ReleaseBatchLog`（操作留痕） | **保留**（见 2.3） |

### 2.2 护栏

| 情况 | 处理 |
|---|---|
| 批次里有成员处于 `workflow_queuing` / `workflow_timingtask` / `workflow_executing`（正在排队 / 定时执行 / 执行中） | **拒绝删除** —— 这些工单正在跑，删掉批次会让它们失去上线顺序依据 |
| 成员是审批中 / 审批通过 / 已完成 / 已异常 / 已终止 | **允许删除**，但确认弹窗里写明成员数量，删除留痕里记下成员工单号 |
| 空批次 | 允许删除 |
| **删除原因** | **必填**（与「中止批次」「插队豁免」一致） |

### 2.3 留痕怎么活下来

`ReleaseBatchLog.batch` 原本是 `on_delete=CASCADE` ⇒ 批次一删，留痕跟着一起没了，
「谁在什么时候以什么原因删了这个批次」就查不到了。

改法（自有 app 内的模型变更，出 migration）：

| 字段 | 改动 |
|---|---|
| `ReleaseBatchLog.batch` | `CASCADE` → **`SET_NULL` + `null=True`** ⇒ 批次删了，留痕行还在，`batch_id` 置空 |
| `ReleaseBatchLog.batch_name`（**新增**） | 批次名**快照** —— 批次没了，留痕里仍能看出是哪个批次 |
| `ReleaseBatchLog.operation_type` | choices 增加 `("delete", "删除批次")` |

删除时先写一条 `delete` 留痕（带批次名、成员工单号、原因、操作人），再删批次 ⇒
留痕存活，且批次名靠快照字段保留。

留痕在 Django admin 的「上线批次操作留痕」里可查（`batch_name` 已加进列表与搜索）。

### 2.4 权限

新增独立权限码 **`sql.delete_releasebatch`**（删除上线批次）。

理由：删除不可逆（没有"撤销删除"），与「调整顺序」不是一回事 ——
能改顺序的人已经能改变上线计划，但删批次会**抹掉**批次的全部历史，
所以单列一个权限码，**只给 DBA / 管理员**。

> **上线到 110 prod 时需要额外做一步**：在 admin 后台给 DBA 所在用户组勾上
> 「删除上线批次」（权限码 `delete_releasebatch`）。没勾 ⇒ 按钮不显示（不是 403）。

### 2.5 通知

批次删掉 ⇒ 里面的工单**不再受上线顺序约束**，可以自行执行 ⇒ 该让工单提交人知道。

新增事件「批次被删除」（复用 `sql/notify.py` 既有的批次事件通道，不新建通道）：

| 事件 | 通知内容 | 收件人 |
|---|---|---|
| 批次被删除 | 「上线批次「X」已被删除（含 N 个工单：wf#a、wf#b）。这些工单不再受上线顺序约束，可以自行执行。（原因：…）」 | 成员工单提交人 + 批次创建人 |

通知在批次删除**之前**组装（收件人、成员清单要在删之前取），发送失败只记日志、不影响删除。

### 2.6 页面

| 位置 | 改动 |
|---|---|
| 批次列表页 `/release_batch/list/` | 新增「操作」列，行内红色「删除」按钮 |
| 批次看板 `/release_batch/detail/<id>/` | 工具栏新增「删除批次」按钮（与「中止批次」并列） |
| 批次列表页 | 顶部渲染成功 / 失败提示条（原来只有看板有） |

两处都用 `window.prompt` 一次完成「提示 + 收删除原因」（平台既有的 `confirm()` 用法同源）：

```
删除上线批次「20261230 阿萨」（含 3 个工单）
删除后该批次的上线顺序记录会一并清除，工单本身不受影响。

请输入删除原因（必填）：
```

原因为空 ⇒ 前端拦下并提示；后端**再校验一次**（前端校验只是便利，不作为防线）。

## 3. 改动文件清单

| 文件 | 改动 |
|---|---|
| `sql/extensions/release_batch/models.py` | `OPERATION_TYPES` 加 `delete`；`ReleaseBatchLog.batch` 改 `SET_NULL`；新增 `batch_name` 字段 |
| `sql/extensions/release_batch/services/reorder.py` | 新增 `delete_batch()`（事务 + 锁批次行 + 护栏 + 留痕 + 级联删） |
| `sql/extensions/release_batch/services/notify.py` | 新增 `notify_deleted()` |
| `sql/extensions/release_batch/views.py` | 新增 `delete` 写端点；list / detail 上下文加 `can_delete` |
| `sql/extensions/release_batch/urls.py` | 新增 `<int:batch_id>/delete/` 路由 |
| `sql/extensions/release_batch/admin.py` | 留痕 admin 加 `batch_name`（列表 + 搜索） |
| `sql/extensions/release_batch/templates/release_batch/list.html` | 「操作」列 + 删除按钮 + 提示条 |
| `sql/extensions/release_batch/templates/release_batch/detail.html` | 工具栏「删除批次」按钮 |
| `sql/models.py` | `Permission.Meta.permissions` 加 `delete_releasebatch`（上游文件，加 `## CUSTOM-MODIFIED:` 注释） |
| `sql/extensions/release_batch/migrations/0003_releasebatchlog_delete_trace.py` | 留痕模型变更（`SET_NULL` + `batch_name` + choices） |
| `sql/extensions/release_batch/migrations/0004_releasebatch_delete_perm.py` | 幂等建 `sql.delete_releasebatch` 权限码 |
| `tests/test_release_batch_delete.py` | 新增单测 |

**迁移只落在 `release_batch` app** ⇒ 不碰 `sql` app 的迁移序列，
`sql` app 的既有迁移漂移（见 `0002_releasebatch_perm.py` 的说明）原样留给 Phase 4。

## 4. 影响面

| 项 | 影响 |
|---|---|
| 已有批次 | 零影响 —— 不追溯改任何已有数据 |
| 已有工单 | 零影响 —— 删除批次不动 `SqlWorkflow` |
| 卡点 | 零影响 —— 批次没了 ⇒ 该批次内的工单不再有卡点约束（本来就只在批次内生效） |
| 留痕表 | `batch` 字段变成可空；**已有留痕行不丢** |
| 生产环境 | **零改动** —— 本轮只在 134 dev 验收 |

## 5. 验证（134 dev 真跑）

> 环境：134 dev（`172.20.2.134`，`/opt/archery/prod`，gunicorn 9003）—— 唯一真跑场地。
> 全部证据来自**真实 HTTP 打运行中的 gunicorn:9003**，不是 in-process 模拟。

### 5.1 单元测试

| 范围 | 结果 |
|---|---|
| 新增 `tests/test_release_batch_delete.py` | **27 passed** |
| `tests/test_release_batch_models.py` 新增留痕可空性守卫 | 1 项 |
| release_batch 全量（8 个测试文件） | **162 passed** |

### 5.2 全仓回归（`pytest tests/`）

**8 failed / 2 skipped** —— 与 Phase 6 的基线**逐条一致**（7 条钉钉 OA 既有夹具 bug +
1 条 `test_probe_403_upstream.py` 既有缺陷），**本轮无新增回归**。

### 5.3 迁移

| 项 | 结果 |
|---|---|
| `makemigrations --check --dry-run` | `No changes detected in app 'release_batch'`（手写迁移与模型完全一致） |
| `migrate release_batch` | 0003 / 0004 应用成功，`sql.delete_releasebatch` 权限码已建 |
| 留痕表列定义 | `batch_id` 可空；`batch_name` = `NOT NULL DEFAULT ''`（**必须有 DB 默认值**，见 §8.1） |

### 5.4 文件级 A/B 对照（9 个真文件换上去跑）

| 侧 | 断言 | 结果 |
|---|---|---|
| **改前**（HEAD 版 9 个文件换上真文件 → 重启 → 真 HTTP） | B1 列表页没有删除按钮、B2 没有 `rbDeleteBatch` 脚本、B3 看板没有「删除批次」按钮、B4 删除端点不存在（**HTTP 404**）、B5 批次还在 | **PASS=7 FAIL=0** |
| **改后**（换回本轮版本 → 重启 → 真 HTTP） | C3~C5 列表页有删除按钮 / 脚本 / 原因输入框；C6 看板有「删除批次」按钮；C7~C9 **无权限的普通用户**：列表页与看板都**没有**按钮、连 JS 都不渲染；C10~C11 空原因被拒且批次还在；C12~C14 在跑的批次删不掉（成员也还在）；C15~C16 删除后 302 跳列表页带成功提示；C17~C18 批次与成员都没了；**C19 工单本身还在**；C20~C25 留痕存活（`batch_id` 置空 / 批次名快照 / 原因 / 工单号 / 操作人）；C26 其它批次的留痕不受影响 | **PASS=26 FAIL=0** |

**还原核对**：A/B 结束后 dev 上 9 个文件的 md5 **全部与本地工作区一致**。

### 5.5 残留清零

| 断言 | 结果 |
|---|---|
| Z1 演练批次残留 = 0 | PASS |
| Z2 演练工单残留 = 0 | PASS |
| Z3 演练留痕残留 = 0 | PASS |
| Z4 用户的 3 个批次仍在（id=42 / 26 `20261229`、id=13 `阿萨大大`） | PASS |
| Z5 用户的 `wf#10306` 仍在 | PASS |

## 6. 踩坑记录

### 6.1 Django 的 `AddField` 会**顺手把 DB 默认值删掉** ⇒ 迁移必须显式补回

**现象**：迁移 0003 应用后，代码回滚到旧版本，旧代码每写一条留痕就炸：

```
MySQLdb.IntegrityError: (1364, "Field 'batch_name' doesn't have a default value")
```

**根因**：Django 生成的 `AddField` SQL 是两步：

```sql
ALTER TABLE `release_batch_log` ADD COLUMN `batch_name` varchar(100) DEFAULT '' NOT NULL;
ALTER TABLE `release_batch_log` ALTER COLUMN `batch_name` DROP DEFAULT;   ← 顺手删了默认值
```

第二步是为了"临时默认值只用于回填存量行"。但列最终**没有 DB 默认值** ⇒
**迁移已应用 + 代码回滚** 这个组合下，旧代码不认识新列、INSERT 不带它 ⇒ MySQL 直接报 1364。

**修法**：迁移里补一条 `RunSQL`，把 DB 层默认值**留在**列上：

```python
migrations.RunSQL(
    sql="ALTER TABLE `release_batch_log` ALTER COLUMN `batch_name` SET DEFAULT ''",
    reverse_sql="ALTER TABLE `release_batch_log` ALTER COLUMN `batch_name` DROP DEFAULT",
)
```

⇒ 旧代码 INSERT 时 MySQL 用 `DEFAULT ''` 兜底，新代码仍显式写值。
**迁移可回滚、代码可回退** —— 这条对 110 prod 发布尤其重要（发布要回退时不会整片炸）。

### 6.2 迁移回滚**半途失败**会留下"迁移记录说已应用、列却没了"的半截状态

**现象**：`migrate release_batch 0002` 在 `MODIFY batch_id bigint NOT NULL` 这一步失败
（表里还有 `batch_id IS NULL` 的行 ⇒ 1138）。此时：

- `django_migrations` 里 0003 仍记着"已应用"；
- 但 `batch_name` 列**已经被 RemoveField 删掉了**；
- ⇒ 模型与表结构不一致，任何 ORM 查询都报 `Unknown column 'batch_name'`。

**修法**（不用手工改表结构）：删掉 `django_migrations` 里那两行记录，
再让 Django **重新前向执行**修好的迁移：

```sql
DELETE FROM django_migrations WHERE app='release_batch' AND name IN ('0003_...','0004_...');
-- 然后
python manage.py migrate release_batch
```

⇒ 0003 的 `AddField` 会重新建列，`RunSQL` 把默认值补回去，0004 幂等跳过已存在的权限码。

> MySQL 的 DDL 不在事务里 ⇒ 迁移失败**不会**自动回滚已执行的 DDL ⇒ 回滚前必须先清干净
> `batch_id IS NULL` 的行，否则 `MODIFY ... NOT NULL` 必炸。

### 6.3 端到端清理漏了"批次名快照为空串"的留痕

**现象**：清理脚本断言"演练留痕残留 = 0"通过，但库里实际还躺着 4 行。

**根因**：清理只按 `batch_name__startswith` / `batch__name__startswith` 找，
而 E2E 自己用 ORM 建的留痕**没传 `batch_name`**（空串）⇒ 两种条件都匹配不上；
批次删掉后它们的 `batch_id` 已是 NULL ⇒ `batch__name` 也匹配不上。

**修法**：清理条件补一条 `operation_info__startswith="E2E"`，且 E2E 建留痕时显式传
`batch_name`（旧模型没有这个字段 ⇒ 条件带上，保证同一套脚本能跑改前 / 改后两侧）。

## 7. 关联文件

- `sql/extensions/release_batch/{models,views,urls,admin}.py`
- `sql/extensions/release_batch/services/{reorder,notify}.py`
- `sql/extensions/release_batch/templates/release_batch/{list,detail}.html`
- `sql/extensions/release_batch/migrations/000{3,4}_*.py`
- `tests/test_release_batch_delete.py`、`tests/test_release_batch_models.py`
- `docs/designs/2026-12-18_workflow-exec-order-{design.md,design.html,diagram.html,dev-plan.md}`
- `docs/manuals/2026-12-28_release-batch-usage.html`
- `scripts/_e2e_rb_p7.py`、`scripts/_ab_rb_p7.py`、`scripts/_rb_p7_head_gen.py`（不入库）
