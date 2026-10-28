# DBA-bug 51 —— 一个源工单产生 2 个相同镜像工单

- **日期**：2026-10-28
- **模块**：`sql/extensions/ddl_sync`（DDL 跨库同步）
- **严重度**：中（污染工单列表；DBA 需人工识别并终止重复工单；历史库存在重复 DDL 执行风险）
- **影响面**：生产 3 个源工单命中重复（wf#4821 产生 4 个镜像、wf#4971 产生 2 个、wf#5023 产生 2 个）

---

## 1. 症状

生产反馈：一个源工单 `wf#5023`（`#25549【ETC】展期少还款数据处理`，业务库 `hly_whitebar`，
表 `whitebar_dynabill`）在历史库侧生成了 **2 个内容完全相同的镜像工单**：

```
wf#5027 | [镜像] #25549【ETC】展期少还款数据处理 | create_time=2026-10-28 10:47:04.259716
wf#5028 | [镜像] #25549【ETC】展期少还款数据处理 | create_time=2026-10-28 10:47:04.412750
```

两个工单的 SQL 内容、目标实例（instance=27）、目标库（`hly_whitebar`）、审批组
（`prod core for 历史库`）、状态（`workflow_manreviewing`）完全一致。

DBA 审核时需要在两个一模一样的工单里挑一个，另一个应当终止 —— 选错就会漏同步，
两个都批则历史库被执行两次同样的 DDL。

---

## 2. 根因

### 2.1 直接原因：`workflow_passed_handler` 只看 status，不看「状态是否刚变」

`sql/extensions/ddl_sync/services/sync_trigger.py::workflow_passed_handler` 是挂在
`SqlWorkflow` 上的 `post_save` 信号处理器，触发条件只有三条：

```python
if created:
    return
if instance.status != "workflow_review_pass":
    return
audit = instance.get_audit()
if not audit or audit.current_status != WorkflowStatus.PASSED:
    return
```

问题在于：Django 的 `post_save` **对每一次 `save()` 都会触发**，而这三条判据只回答
「这个工单现在是不是已通过审核」，没有回答「这次 `save()` 是不是把状态**改成**了
已通过审核」。

于是：工单一旦进入 `workflow_review_pass`，**之后任何一次对该工单的 `save()`**
（哪怕只改一个跟同步毫不相干的字段）都会重新满足条件 → 再跑一遍完整的同步流程
→ 再建一个镜像工单。

### 2.2 触发源：gh-ost lazy auto-enable 的 `save(update_fields=["native_alter_results"])`

`sql/extensions/ddl_gh_ost/views.py:537-540`（`_enable_ghost_for_workflow` 尾部）：

```python
if small_alters:
    workflow.native_alter_results = small_alters
    workflow.save(update_fields=["native_alter_results"])   # ← 二次触发点
```

`native_alter_results` 存的是「小表走原生 ALTER」的分流结果（对应 DBA-bug-47/48 的
INSTANT / INPLACE 路线）。写这个字段时 `workflow.status` 仍是 `workflow_review_pass`，
`audit.current_status` 仍是 `PASSED` → **两条判据全部成立** → handler 第 2 次执行。

该 save 由 `sql/views.py:1269-1289` 的 **lazy auto-enable** 触发（DBA 打开工单详情页时，
若 `enable_gh_ost=True` + `status=workflow_review_pass` + 尚无 `DdlGhostTask`，则自动启用 gh-ost）。

本例中 `wf#5023` 的 `native_alter_results` 记录了 1 条 INSTANT 路线分流
（`route_reason=instant`，表 1389.5MB / 8012082 行），所以 `small_alters` 非空 → 走到了
第 540 行 → 二次触发。

### 2.3 生产时间线证据（110 prod 只读查询）

| 时间 | 事件 | 来源 |
|---|---|---|
| 10:47:04.236159 | mkq 审批通过（`workflow_audit_detail#11143`） | 审批动作 |
| 10:47:04.237268 | `workflow_log#30264` 审核通过 → `workflow.save()`（status 变更） | **handler 第 1 次** |
| 10:47:04.259716 | **wf#5027 创建** | |
| 10:47:04.278138 | audit#5151 创建（当前节点 DBA） | |
| 10:47:04.282415 | `ext_ddl_sync_history#43` 落库 → target=5027 | |
| ~10:47:04.4 | lazy auto-enable → `_enable_ghost_for_workflow` | |
| 10:47:04.412750 | **wf#5028 创建** | **handler 第 2 次** |
| 10:47:04.474513 | audit#5152 创建（当前节点 DBA） | |
| 10:47:04.481576 | `ext_ddl_sync_history#44` 落库 → target=5028 | |

两次间隔 **153ms**，且每组都是「建工单 → 建 audit → 写 history」完整走一遍 —— 是
handler 跑了两次，不是单次跑出两个工单。

### 2.4 佐证：代码注释里的防重是**空头支票**

`workflow_passed_handler` 的 docstring 写着：

```
3. **重复触发**: DdlSyncHistory.sync_status='syncing' 唯一约束防重
```

但 `sql/extensions/ddl_sync/models.py::DdlSyncHistory.Meta` 里**只有 `indexes`，没有
`unique_together` / `UniqueConstraint`**：

```python
class Meta:
    db_table = "ext_ddl_sync_history"
    indexes = [
        models.Index(fields=["sync_status", "-created_at"]),
        models.Index(fields=["pair", "-created_at"]),
    ]
```

也就是说**防重从未落地**，这段注释只是描述了一个不存在的机制。任何一次重复触发都会
真的建出第二个镜像工单（生产已实证）。

---

## 3. 修法

### 3.1 源头消除二次触发（精确判定「这次 save 有没有动 status」）

handler 入口加 `update_fields` 判定：Django 的 `post_save` 会把 `update_fields` 原样
传下来，当 `save(update_fields=[...])` 明确只更新了**非 status** 字段时，
这次保存跟同步判定毫无关系，直接返回。

```python
update_fields = kwargs.get("update_fields")
if update_fields and "status" not in update_fields:
    return   # 本次保存没有改 status → 跟同步判定无关
```

这精确命中 `save(update_fields=["native_alter_results"])`，同时不影响
`save(update_fields=["status", ...])` 和全量 `save()`。

### 3.2 幂等兜底：`(源工单, 库对)` 只处理一次

即使触发源不止一个（比如某处整对象 `save()`），也要保证**同一个源工单 + 同一个库对
最多产出一个镜像工单**。这与现有代码结构一致 —— `create_target_workflow()` 在 pair
循环里每个 pair 只调用一次，一个 `(源工单, 库对)` 本来就只对应一个镜像工单。

判定方式：进入 pair 循环时，查 `DdlSyncHistory` 是否已有该 `(source_workflow, pair)`
的记录（任意状态）：

- **有** → 说明这个库对已经处理过 → 跳过整个 pair，记 log。
- **无** → 正常流程。

用「任意状态」而不是只查 `syncing`/`synced`，是因为：
- `skipped`（黑名单不匹配 / 目标库无表）同样代表「这个库对已经判定过」，
  不该每次触发都重判一遍、重写一条 skipped；
- `failed`（镜像工单创建失败）同样不该自动无限重试，失败原因已落库，DBA 可人工介入。

### 3.3 并发串行：`select_for_update` 锁源工单行

3.2 的「先查后写」在并发下有 race：两个请求同时进入 handler，都查不到记录 → 都建工单。

用 `transaction.atomic()` + `SqlWorkflow.objects.select_for_update()` 锁住源工单行，
把同一源工单的并发触发串行化：第二个事务拿到锁后，第一个已经提交，幂等检查就能看到
记录 → 跳过。

> **决策：为什么不加数据库唯一约束？**
>
> 曾经考虑给 `DdlSyncHistory` 加 `UniqueConstraint(source_workflow, pair, table_name)`，
> 但**不采用**，理由有二：
>
> 1. **会撞「同表多 ALTER」**：一个工单里对同一张表写两条 ALTER
>    （`alter table t add column a; alter table t add column b;`）是合法场景，
>    `_extract_all_alters()` 会拆成两条、当前代码写两条 history（生产 wf#4886 就是
>    这种形态）。加唯一约束会让第二个 `create()` 抛 `IntegrityError` → 整个同步事务回滚
>    → **引入一个比原 bug 更严重的新 bug**。
> 2. **生产 schema 变更风险**：110 prod 是 MySQL 5.7 + 非 git 仓库的 scp 部署，
>    加约束前还得先清理 3 个源工单的历史重复数据并跑 migration，风险收益比不合适。
>
> `select_for_update` 提供的并发保证与唯一约束等价，且**零 schema 变更**。
> （SQLite 后端不支持 `select_for_update`，Django 会静默忽略，单测不受影响。）

### 3.4 顺手修正失实注释

把 docstring 里「`DdlSyncHistory.sync_status='syncing'` 唯一约束防重」改成实际做法
（update_fields 精确判定 + `(源工单, 库对)` 幂等 + `select_for_update` 串行），
避免下一个人再被这句注释误导。

---

## 4. 验证

### 4.1 134 dev 端到端真跑（唯一真跑场地）

**E2E 脚本**（真实 MySQL + 真实 `post_save` signal + 真实 model，非 mock）：
造源工单 → 第 1 次触发（审批通过 `save()`）→ 第 2 次触发（lazy auto-enable
`save(update_fields=["native_alter_results"])`）→ 第 3 次触发（全量 `save()`）→ 断言 → 清理。

| 触发次数 | 修复前镜像工单数 | 修复后镜像工单数 |
|---|---|---|
| 第 1 次（审批通过 `save()`）| 1（`wf#10083` @ 11:17:19.118896）| 1（`wf#10081`）|
| 第 2 次（lazy auto-enable）| **2**（`wf#10084` @ 11:17:19.157178，间隔 **38ms**）| **1** |
| 第 3 次（全量 `save()`）| **3**（`wf#10085` @ 11:17:19.181306）| **1** |
| `ext_ddl_sync_history` 条数 | 3 条（h#39/h#40/h#41）| 1 条（h#38）|

修复前「每 save 一次多一个镜像工单」的现象与生产 wf#5027 → wf#5028（间隔 153ms）**同源同构**。
修复后恒定 1 个镜像工单 + 1 条 history。
（134 dev 库名 `archery_prod`，目标表 `sql_workflow`；E2E 造的数据已全部清理，
残留检查 = history 0 / pair 0 / 镜像工单 0。）

**A/B 对照（单测层）**：把 `sync_trigger.py` 换回修复前版本（md5 `f3a6de72c7fb18fc3d417d8fe0328494`，
`grep "DBA-bug 51"` = 0 确认是修复前代码），同一套测试：

```
坏版本: 6 failed, 4 passed
  FAILED test_save_without_status_field_does_not_trigger_sync
  FAILED test_repeated_full_save_creates_only_one_mirror_workflow
  FAILED test_production_topology_second_trigger_creates_one_mirror_only
  FAILED test_existing_history_blocks_new_mirror_workflow
  FAILED test_different_source_workflows_are_independent
  FAILED test_concurrent_triggers_do_not_duplicate
修复版: 10 passed
全量回归: 35 passed (bug49 16 + bug50 9 + bug51 10)
```

关键失败断言即生产现象本身：`AssertionError: 重复触发必须被幂等挡掉, 不能生成第 2 个镜像工单 / assert 2 == 1`。

### 4.2 过程中发现并修掉的一处自身回归

第一版实现把 `select_for_update()` 和幂等查询直接放进 `transaction.atomic()`，
结果 bug49 的 5 个**全 mock** 单元测试全挂（替身对象 `FakeWorkflow` 没有 `pk`，
且 pytest-django 在无 `django_db` mark 时禁止任何 DB 访问，连事务块都进不去）。

修法（生产行为不变）：
- 只有 `isinstance(instance, SqlWorkflow)` 时才进事务块 / 加锁 / 查幂等；
  单元测试用的替身对象走 `contextlib.nullcontext()` 无事务路径。
- 加锁与幂等查询各自包 try/except，DB 异常时**降级继续**（不阻断同步），
  符合 handler「异常不能阻塞业务库 DDL 主流程」的设计原则。

### 4.3 110 prod 只读验证

发布后只读跑「重复检查」：同一 `(源工单, 库对)` 对应多个不同镜像工单的组合数应为
**0**（历史存量 2 组需人工确认后清理，见 §5）。

---

## 5. 遗留（需人工确认后处理）

生产存量重复数据，**本次不自动清理**（删生产工单属于破坏性操作，需决策人明确确认）：

| 源工单 | 库对 | 重复镜像工单 | history | 状态 |
|---|---|---|---|---|
| wf#5023 | pair#6 hly_whitebar | wf#5027 + **wf#5028** | h#43 + **h#44** | 2026-10-28，syncing，待审 |
| wf#4971 | pair#1 hly_accesscard | 2 个 | 同表 2 条 | 2026-09 历史 |
| wf#4821 | pair#1 hly_accesscard | 4 个（4827/4828/4829/4830） | h#5/h#6 + h#7/h#8 | 2026-09 历史，均 skipped |

建议：wf#5028（+ h#44）终止并删除；2026-09 的历史记录保留（审计价值），在库对详情页
标注「历史重复」即可。

---

## 6. 关联

- 上游代码：`sql/extensions/ddl_sync/services/sync_trigger.py`、
  `sql/extensions/ddl_sync/models.py`、
  `sql/extensions/ddl_gh_ost/views.py`、`sql/views.py`
- 相关变更：[[2026-10-27_dba-bug-49-ddl-sync-whitelist-and-target-precheck]]、
  [[2026-10-27_dba-bug-50-pair-list-count-fanout-and-sync-scope-display]]、
  [[2026-10-21_dba-bug-48-risk-tiered-threshold]]、
  [[2026-10-21_dba-bug-47-instant-add-column-native]]
- 决策人：产品负责人
