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
> **附**：浏览器实拍环节发生过一次**误删真实批次**的事故，已按 binlog 原始行镜像精确还原 ——
> 过程、根因与验证见 **§6**。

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

> ⚠️ Z4 / Z5 这两条断言的**时间点**是自动化 E2E 结束的那一刻。
> 之后的浏览器实拍环节又点掉了其中 2 个批次 —— 详见 **§6**；已按 binlog 原始行镜像精确还原，
> 还原后的最终状态见 **§6.5**。

## 6. 浏览器实拍事故与精确还原

### 6.1 事故经过

时间线（134 dev，2026-12-29）：

| 时刻 | 事件 |
|---|---|
| 13:43:54 | 实拍批次「rb_p7_browser 批次 A」（id=63，含 1 个成员 `wf#10367`）被删除 —— **本次是预期的**（留痕 id=105，原因「测试哦」） |
| 13:44:04 | **误删**真实批次 id=13「阿萨大大」（留痕 id=106，原因「测试」） |
| 13:44:08 | **误删**真实批次 id=42「20261229」（留痕 id=107，原因「测试」） |

过程：Phase 7 需要"人点一次按钮"的实拍证据。内置浏览器与用户自己的 Chrome 不互通，
于是请用户在**自己已登录 dev 的 Chrome** 里点行内「删除」。

问题在于：**实拍是在用户的真实批次列表页上进行的**，页面上同时陈列着用户自己的 3 个真实批次。
用户连续点了三次同一列的「删除」按钮 —— 第一次点中实拍批次（正确），后两次点中了真实批次。

### 6.2 根因（三层）

| 层级 | 问题 |
|---|---|
| **执行环节** | 真跑验证**不该在用户真实数据所在的位置上做破坏性操作**。正确做法是先用独立筛选条件 / 专用测试账号把列表收敛到只有测试数据，再点按钮。 |
| **产品缺口** | 删除**不可逆，且没有任何恢复路径**。留痕活下来了（这是 §2.3 的设计价值），但**批次本身真没了** —— 唯一的救法是手工从 binlog 还原（本次即如此）。 |
| **交互缺口** | ① 确认弹窗（`window.prompt`）只说了"会清除顺序记录、工单不受影响"，**没有明说"不可撤销"**；② 删除成功后列表按创建时间倒序重排、其余行上移，而删除按钮在每行同一列同一位置 —— 连续点击时"第几次点击"与"第几行批次"很容易对不上。 |

### 6.3 还原方法：从 binlog 取原始行镜像，逐列写回

数据源：dev 的 MySQL binlog（`log_bin=ON`，`binlog_format=ROW`）⇒ DELETE 事件里带**被删前的完整行镜像**。

```bash
# binlog 文件在 /dbdata/mysql/binlog/（不是 datadir）
mysqlbinlog --base64-output=DECODE-ROWS --verbose \
  --start-datetime="2026-12-29 13:40:00" \
  --stop-datetime="2026-12-29 13:46:00" \
  /dbdata/mysql/binlog/mysql-bin.000017 > /tmp/_rb_p7_bl.txt
```

解码结果里，`### DELETE FROM \`archery_prod\`.\`release_batch\`` 之后的 `###   @N=value`
就是该行的逐列值；`@1` 是主键。本次命中 3 条 DELETE（id=63 / 13 / 42），
取回 id=13、id=42 的完整镜像。

还原时**走原生 SQL 而不是 ORM**：

> `ReleaseBatch.create_time` 是 `auto_now_add=True` ⇒ ORM 一律把时间戳覆盖成"现在"，
> 原始微秒精度会丢 ⇒ 用 `INSERT INTO release_batch (...) VALUES (...)` 原样写回。

还原前先落一份可回滚快照（三张表全量 JSON）⇒ **还原这个动作本身也可回滚**。

还原内容：

| 动作 | 说明 |
|---|---|
| `INSERT release_batch` × 2 | 按 binlog 镜像逐列写回 id=13 / id=42 |
| `UPDATE release_batch_log` × 3 | 留痕 id=35 / 36 挂回批次 13、id=74 挂回批次 42，并把 `batch_name` 补上 |

> 留痕的 `batch_id` 之所以是 NULL，是 §2.3 的 `SET_NULL` 在批次被删时把 FK 置空了 ——
> 批次回来后，把这 3 条孤儿留痕**挂回原批次**，历史才是连着的。

### 6.4 还原后的验证（真实 HTTP 打运行中的 gunicorn:9003）

| 断言 | 结果 |
|---|---|
| 列表页 `/release_batch/list/` 里的批次 id 集合 | `[13, 26, 42]` —— **PASS** |
| id=13 行：名字「阿萨大大」/ 需求链接「阿三大苏打」/ 创建时间 2026-12-28 10:59 / 状态「已中止」 | **PASS** |
| id=26 行：需求链接「智能风控系统逾期报表二期需求…」/ 创建时间 2026-12-28 13:48 / 状态「待执行」 | **PASS** |
| id=42 行：创建时间 2026-12-29 10:32 / 状态「待执行」 | **PASS** |
| 已删的测试批次名不出现在列表页 | **PASS** |
| 看板 `/release_batch/detail/13/` 含中止原因「阿松大」+ 「中止批次」「新建上线批次」两条留痕 | **PASS** |

DB 层核对（还原脚本输出）：

```
id=13 name='阿萨大大' demand='阿三大苏打' group=9 policy=strict by='archery'/'Archery Admin (Prod)'
     create=2026-12-28 10:59:36.638758 finish=None aborted=True abort_reason='阿松大'
     abort_time=2026-12-28 10:59:45.758701
id=42 name='20261229' demand='' group=9 policy=strict by='archery'/'Archery Admin (Prod)'
     create=2026-12-29 10:32:27.956206 finish=None aborted=False
```

⇒ 与 binlog 镜像**逐列一致**（含微秒）。

### 6.5 还原后的最终状态

| 对象 | 状态 |
|---|---|
| `release_batch` | 3 行：id=13 / 26 / 42（用户的原始批次，全部还原） |
| ↓ | **2026-12-29 15:06**：用户自己用本功能（留痕 id=109 / id=110，operator=`archery`）删掉了 id=13 / id=42 —— 用户的显式操作优先，本项目不再还原。详见 `docs/changelogs/2026-12-29_release-batch-void-member.md` §5.2 |

| `release_batch_item` | 0 行 —— 被误删的 2 个批次本来就没有成员（留痕原文即"成员 0 个：（空批次）"） |
| `release_batch_log` | **8 行**：id=35 / 36（→批次 13）、43（→批次 26）、74（→批次 42）为正常历史；id=104 / 105 是实拍测试批次的痕迹；**id=106 / 107 是本次事故的两条删除留痕 —— 故意保留**（见 §6.6） |
| `wf#10306` / `wf#10367` | `wf#10306`（用户的）不受影响；`wf#10367`（实拍造的）已随残留清理删除 —— 删除批次不删工单，工单是单独清的 |
| 实拍测试对象 | 归零：测试工单 `wf#10367`（含级联 2 行）、测试实例 `rb_p7_browser_mysql`（含级联 42 行）已删；测试账号 `rb_p7_browser` 已**停用 + 改随机密码**（不硬删，避免会话等 FK 断裂）。注：按 `session_data LIKE '%rb_p7_browser%'` 清会话命中 0 行 —— 会话内容是 base64 编码，LIKE 匹配不到；账号已停用，其残留会话本就不能再登录 |

### 6.6 事故留痕**故意不删**

id=106 / 107 是"谁在何时以什么原因删了这个批次"的真实记录 —— **删掉它们等于把事故抹掉**。
按本项目"留痕是审计事实、不是可清理的噪声"的约定，这两条保持原样。

### 6.7 后续改进建议（**本轮未实施**，需单独决策）

| # | 建议 | 说明 |
|---|---|---|
| A | 确认弹窗加「**此操作不可撤销**」 | 现在 `window.prompt` 的文案没把这层意思写死 |
| B | 删除成功后提示里写明被删批次名 | 现在提示里已经有批次名（`已删除批次「X」`），可再加粗 / 加"刚删除的是" |
| C | **软删除 + 「已删除批次」回收页** | 唯一能根治"不可逆"的做法；工作量最大，价值也最高 |
| D | 真跑验证纪律：破坏性操作只在**专用测试账号 + 独立筛选条件**下做 | 流程侧闭环，成本最低 —— 本次事故的直接成因 |

## 7. 踩坑记录

### 7.1 Django 的 `AddField` 会**顺手把 DB 默认值删掉** ⇒ 迁移必须显式补回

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

### 7.2 迁移回滚**半途失败**会留下"迁移记录说已应用、列却没了"的半截状态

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

### 7.3 端到端清理漏了"批次名快照为空串"的留痕

**现象**：清理脚本断言"演练留痕残留 = 0"通过，但库里实际还躺着 4 行。

**根因**：清理只按 `batch_name__startswith` / `batch__name__startswith` 找，
而 E2E 自己用 ORM 建的留痕**没传 `batch_name`**（空串）⇒ 两种条件都匹配不上；
批次删掉后它们的 `batch_id` 已是 NULL ⇒ `batch__name` 也匹配不上。

**修法**：清理条件补一条 `operation_info__startswith="E2E"`，且 E2E 建留痕时显式传
`batch_name`（旧模型没有这个字段 ⇒ 条件带上，保证同一套脚本能跑改前 / 改后两侧）。

### 7.4 Archery 的登录 POST 端点是 `/authenticate/`，**不是** `/login/`

**现象**：脚本 `POST /login/` 返回 200（拿到的是**登录页 HTML**，不是登录成功），
后续打业务页拿回来的 HTML 里一条数据都没有 —— 看着像"数据全没了"，实际是**根本没登录上**。

**根因**：`/login/` 只是 GET 表单页 + 下发 `csrftoken` cookie；
真正的登录接口是 `sql/urls.py:84` 的 **`/authenticate/`**（`common/auth.py:authenticate_entry`），
返回 JSON `{"status": 0, "msg": "ok", "data": null}`。少带 csrf token 则直接 403。

**修法**（脚本里的固定三步）：

```python
s.get(BASE + "/login/")                       # ① 拿 csrftoken cookie
s.post(BASE + "/authenticate/",                # ② POST 到真正的端点
       data={"username": u, "password": p, "csrfmiddlewaretoken": csrf},
       headers={"X-CSRFToken": csrf, "Referer": BASE + "/login/"})
assert '"status": 0' in r.text                 # ③ 先断言登录成功，再打业务页
```

> 断言登录那一步不能省 —— 否则"没登录上"会被误判成"数据没了"。

### 7.5 误删数据的精确还原：MySQL binlog 的 ROW 行镜像

**要点**（本次全部踩过）：

1. **binlog 文件在 `/dbdata/mysql/binlog/`**，不在 `datadir`（`SHOW VARIABLES LIKE 'datadir'` 指向的是数据目录）。
2. `mysqlbinlog --base64-output=DECODE-ROWS --verbose --start-datetime=… --stop-datetime=…`
   解码出的 `###   @N=value` 就是**被删前的完整行镜像**，`@1` 是主键。
3. **不要用 awk 过滤 `###` 行**：DELETE 事件里还有 `### WHERE` 一行，会把计数吃掉，容易漏掉真正的列值。
   解码结果**落文件、用 Python 解析**最稳。
4. **还原必须走原生 SQL**：模型里的 `create_time` 是 `auto_now_add=True`，
   ORM 一律覆盖成"现在" ⇒ 原始微秒时间戳丢失 ⇒ 还原失真。
5. **还原前先落全量快照**（三张表 JSON）⇒ 还原这个动作本身也可回滚。

### 7.6 事故留痕不能"清理干净"

误删产生的 `delete` 留痕（id=106 / 107）是审计事实 —— 清掉它等于把事故抹掉。
自动化 E2E 的留痕可以清（可重建、已在上文 §7.3 固化清理条件），**人操作留下的留痕不清**。

## 8. 关联文件

- `sql/extensions/release_batch/{models,views,urls,admin}.py`
- `sql/extensions/release_batch/services/{reorder,notify}.py`
- `sql/extensions/release_batch/templates/release_batch/{list,detail}.html`
- `sql/extensions/release_batch/migrations/000{3,4}_*.py`
- `tests/test_release_batch_delete.py`、`tests/test_release_batch_models.py`
- `docs/designs/2026-12-18_workflow-exec-order-{design.md,design.html,diagram.html,dev-plan.md}`
- `docs/manuals/2026-12-28_release-batch-usage.html`
- `scripts/_e2e_rb_p7.py`、`scripts/_ab_rb_p7.py`、`scripts/_rb_p7_head_gen.py`（不入库）
- 事故还原相关（不入库）：`scripts/_recover_rb_p7_binlog3.sh`、`scripts/_parse_rb_p7_binlog.py`、
  `scripts/_restore_rb_p7_batches.py`、`scripts/_http_recheck_rb_p7_restore.py`
