# 上线批次 —— 工单标识改用工单名称

> **日期**：2026-12-29
> **功能**：上线批次相关页面上的工单标识由 `wf#编号` 改为 **「工单名称（wf#编号）」**
> **关联**：
> - `docs/designs/2026-12-18_workflow-exec-order-design.md` §6（页面设计）
> - `docs/changelogs/2026-12-29_release-batch-void-member.md`（作废成员语义修正）
> - `docs/changelogs/2026-12-29_release-batch-delete.md`（Phase 7 删除批次）
> **影响范围**：`sql/extensions/release_batch/`（本项目自有 app）+ 3 个上游文件的**取参**改动。
> **不涉及**模型、迁移、权限码、路由、卡点判定逻辑、留痕文案、通知文案。
> **生产环境**：**零改动** —— 本轮只在 134 dev 验收，生产发布未授权。

---

## 1. 症状

用户反馈（2026-12-29 16:34，附批次看板与工单详情页两张截图）：

> 上线批次工单要使用工单名称，当前使用 wf 开头的非常不直观

`wf#10368` 这种编号对 DBA 没有信息量 —— DBA 脑子里的工单是「订单中心改字段」这样的**业务名称**，
看到编号得先查一遍才知道是哪张单；同一批次里两张同名单（现场就有两张都叫「测试2」的）更是完全分不清。

## 2. 决策：显示格式与三条硬约束

### 2.1 格式：`名称（wf#编号）`

**名称在前、编号在后**。

**编号必须保留** —— 现场 wf#10368 / wf#10369 **同名**（都叫「测试2」）。
只给名称 ⇒ DBA 在看板上分不清是哪一张；名称 + 编号两者都在才是无歧义的。

| | 显示 |
|---|---|
| 有权查看 | `订单中心改字段（wf#10368）` |
| 无权查看（跨组） | `wf#10368`（**不露名称**） |
| 工单没有名称 | `wf#10368` |

### 2.2 约束一：跨组打码的口径不变

批次允许跨组收工单，成员的名称 / 实例 / 库名是否露出，取决于**该工单自己的查看权限**
（`sql.utils.sql_review.can_view`）。本轮**不放松**这条规则：

- 看板成员行：无权查看 ⇒ 只有 `wf#编号`；
- 「上一个 / 下一个 / 下一个该执行」：同上；
- **操作提示消息**（加入 / 移出 / 调序 / 插队）：同上 ——
  操作人可能动了别的组的成员，提示里不能顺手把名称带出来；
- **卡点话术**（挡住执行时的提示）：同上。

### 2.3 约束二：名称过长要截断

工单名称是自由文本，可以很长。表格列宽有限 ⇒ 超过 **30 字**截断并加省略号（`NAME_MAX_LEN`）。

### 2.4 约束三：留痕与通知**不改**

- **留痕**（`ReleaseBatchLog.operation_info`）是审计事实：**名称可变而编号不可变** ——
  工单改名后，留痕里的旧名称就成了错误的历史记录。留痕继续只记 `wf#编号`。
- **通知**（钉钉 / 邮件）走既有批次事件通道，收件人是自己单子的提交人 / 批次创建人，
  编号够用；本轮不动通知文案。

## 3. 改法

### 3.1 新增 `services/labels.py`（本 app 自有模块）

显示规则**只有一份**，四个调用点共用（不能各写一遍 —— 否则一处漏改又是一处症状）：

```python
NAME_MAX_LEN = 30

def truncate_name(name): ...      # 超长截断 + 省略号
def workflow_label(workflow_id, name="", masked=False): ...   # 「名称（wf#编号）」/「wf#编号」
def can_view_workflow(user, workflow_id): ...   # 从 board.py 移过来（gate.py 也要用）
```

> `can_view_workflow` 原本在 `board.py`，而 `board.py` 又 import `gate.py` ——
> 让 `gate.py` 反向 import `board.py` 会成环 ⇒ 把它下沉到 `labels.py`，
> `board.py` 再原样 re-export（`board_service.can_view_workflow` 的调用点不用改）。

### 3.2 `services/board.py`

| 位置 | 改动 |
|---|---|
| `member_view` | 新增 `row["label"]`（有权 ⇒ `名称（wf#编号）`；无权 ⇒ `wf#编号`） |
| `build_workflow_context(workflow, user=None)` | **加 `user` 参数**；`_brief()` 带 `label` 并按权限打码 |
| `check_gate(workflow)` 调用 | 传 `user`（卡点话术也要带名称） |

`user=None` 时**保守只给编号**（不知道权限就不给名称）。

### 3.3 `services/gate.py`

| 位置 | 改动 |
|---|---|
| `check_gate(workflow, user=None)` | **加 `user` 参数**（默认 None ⇒ 话术里只给编号，与改动前逐字一致） |
| `_describe(members, user=None)` | `名称（wf#编号，顺序 N）`；打码时退回 `wf#编号（顺序 N）` |
| `_waiting_review_text(members, user=None)` | 同上 |
| 失败前置提示 | 同上 |
| `describe_blocking(result, user=None)` | 补 `label` 字段 |

### 3.4 `services/reorder.py`

`remove_member` 的返回值补 `name`（视图拼提示要用）；
`add_member` / `reorder` / `set_bypass` 的返回值里已经带着 `workflow` / `item`，视图直接取名。

### 3.5 `views.py`

| 位置 | 改动 |
|---|---|
| `list_view` / `detail_view` | 新增 `next_label`（「下一个该执行」的显示文本） |
| `add_member` | 提示：`已把 名称（wf#10368） 加入批次（顺序 3）。` |
| `remove_member` | 提示：`已把 名称（wf#10368） 移出批次，剩余成员顺序已重排。` |
| `reorder` | 提示：`已把 名称（wf#10368） 从第 3 位移到第 2 位。` |
| `bypass` | 提示：`已给 名称（wf#10368） 开插队豁免（原因：…）。` / `已撤销 名称（wf#10368） 的插队豁免。` |
| `add_member` 的「无权查看」分支 | **不变** —— 看不到的工单不能连名称一起带出来 |
| `_split_by_permission` 的跳过原因 | **不变** —— 同上 |

### 3.6 模板

| 文件 | 改动 |
|---|---|
| `templates/release_batch/detail.html` | 「工单」+「名称」两列**合并成一列「工单」**，显示 `row.label`；空态 `colspan` 8→7 / 7→6；「当前应执行」用 `next_label` |
| `templates/release_batch/list.html` | 「下一个该执行」用 `row.next_label` |
| `sql/templates/detail.html`（上游） | 「上一个 / 下一个 / 下一个该执行」用 `label` |

### 3.7 上游文件的**取参**改动（不写业务逻辑）

| 文件 | 改动 | 为什么 |
|---|---|---|
| `sql/views.py::detail` | `build_workflow_context(workflow_detail)` → `(workflow_detail, request.user)` | 打码要用户上下文 |
| `sql/sql_workflow.py::execute` | `check_gate(wf)` → `check_gate(wf, user=request.user)` | 同上 |
| `sql/utils/execute_sql.py::execute` | `_check_release_batch_gate(wf)` → `(wf, user)` | 同上；异步任务路径 `user=None` ⇒ 保守只给编号 |

三个文件里都只加一个参数，**卡点判定逻辑一行没动**（`check_gate` 的返回值结构、
`GateResult` 字段、拦截行为全部不变）。

## 4. 验证

| 项 | 结果 |
|---|---|
| 新增单测 `tests/test_release_batch_workflow_label.py` | **28 passed** |
| release_batch 全量（10 个测试文件） | **209 passed**（181 基线 + 本轮 28） |
| 全仓回归 `pytest tests/` | **1071 passed / 8 failed / 2 skipped** —— 与基线**逐条一致**（7 条钉钉 OA 既有夹具 bug + 1 条 `test_probe_403_upstream.py` 既有缺陷），**无新增回归** |
| 134 dev 真实 HTTP | **31/31 PASS** |
| 134 dev 残留 | 清零 |

## 5. 验证记录

### 5.1 单元测试

新增 `tests/test_release_batch_workflow_label.py`（**28 项**），逐条对应 §2 的四条规则：

| 组 | 用例 | 钉住什么 |
|---|---|---|
| 显示规则 | `test_label_is_name_then_id` | 格式 = 「名称（wf#编号）」，名称在前 |
| | `test_label_keeps_id_for_same_name` | 同名工单靠编号区分 |
| | `test_label_without_name_falls_back_to_id` | 没有名称时只给编号 |
| | `test_label_masked_hides_name` | 无权查看 ⇒ 名称一个字都不露 |
| | `test_long_name_is_truncated` / `test_name_at_limit_is_not_truncated` | 超 30 字截断；刚好到上限不截断 |
| | `test_label_seq_with_and_without_name` | 卡点话术里的带序号标识 |
| 看板 | `test_member_view_label_has_name` / `test_member_view_label_masked` | 行数据的 label |
| | `test_board_page_shows_name_and_id` | 页面同时出现名称与编号 |
| | `test_board_page_hides_name_for_cross_group` | 跨组：只有编号 + 「无权限查看」 |
| | `test_board_page_truncates_long_name` | 页面里的截断 |
| 列表 / 详情页 | `test_list_page_next_label_has_name` | 列表页「下一个该执行」 |
| | `test_workflow_detail_page_shows_name` | 详情页「上一个 / 下一个 / 下一个该执行」 |
| | `test_workflow_detail_page_masks_other_group_name` | 详情页里跨组成员不露名 |
| 操作提示 | `test_add_member_message_has_name` 等 4 项 | 加入 / 移出 / 调序 / 插队提示都带名称 |
| | `test_remove_message_masks_name_for_cross_group` | 操作跨组成员时提示不带名称 |
| | `test_add_member_denied_message_has_no_name` | 无权查看 ⇒ 连名称都不能带 |
| 卡点话术 | `test_gate_message_has_name_when_user_known` | 有 user ⇒ 带名称 |
| | `test_gate_message_without_user_unchanged` | 无 user ⇒ **逐字沿用改动前的说法** |
| | `test_gate_message_masks_cross_group_name` | 跨组前置 ⇒ 话术不露名 |
| | `test_gate_result_shape_unchanged` / `test_describe_blocking_has_label` | **卡点判定本身没变** |
| 服务层 | `test_remove_member_returns_name` / `test_add_member_returns_name` | 返回值带名称 |

> ★ **已有的 181 条 release_batch 用例一条没改就全过** ——
> 卡点话术在没有 user 上下文时逐字沿用改动前的说法（`wf#150（顺序 1）`），
> 所以既有用例里对那串文字的断言仍然成立。

### 5.2 134 dev 真实 HTTP（gunicorn:9003）

隔离夹具（全部带 `rb_lbl` 前缀，**不碰用户自己的批次**）：

| 对象 | 说明 |
|---|---|
| `rb_lbl_bot` | 超级用户（能看到全部成员） |
| `rb_lbl_viewer` | 非超管、批次创建人（跨组成员对它打码） |
| `rb_lbl_other` | 另一张单的提交人 |
| `rb_lbl_测试批次` | 批次（id=66） |
| wf#10373「订单中心改字段」/ wf#10374「加索引」/ wf#10375「切换发版开关」/ wf#10376「灰度开关」 | 前三张在批次里（第三张属 other 组），第四张留空用来验证「加入」 |

**31/31 PASS**，覆盖：

| # | 断言 | 结果 |
|---|---|---|
| 1 | 批次列表页「下一个该执行」显示 `名称（wf#编号）` | PASS |
| 2 | 看板表格「工单」列显示 `名称（wf#编号）` | PASS |
| 3 | 看板「当前应执行」带名称 | PASS |
| 4 | 看板表格**只有一列「工单」**（`<th>工单</th>` 1 次 / `<th>名称</th>` 0 次） | PASS |
| 5 | 看板三行成员都带名称 | PASS |
| 6 | 工单详情页「上一个」「下一个」带名称 | PASS |
| 7 | 加入成员提示：`已把 灰度开关（wf#10376） 加入批次（顺序 4）。` | PASS |
| 8 | 移出成员提示：`已把 灰度开关（wf#10376） 移出批次，剩余成员顺序已重排。` | PASS |
| 9 | 插队提示：`已给 订单中心改字段（wf#10373） 开插队豁免（原因：…）。` | PASS |
| 10 | 撤销插队提示：`已撤销 订单中心改字段（wf#10373） 的插队豁免。` | PASS |
| 11 | 调序提示：`已把 加索引（wf#10374） 从第 2 位移到第 1 位。` | PASS |
| 12 | **非超管 viewer 看得到跨组成员的工单号 + 「无权限查看」标记** | PASS |
| 13 | **★ viewer 看不到跨组成员的名称** | PASS |
| 14 | **★ 移出跨组成员的提示只给 `wf#10375`，不带名称** | PASS |

### 5.3 残留清零

| 断言 | 结果 |
|---|---|
| 批次成员记录 | 0 |
| 批次 | 0 |
| 留痕（按批次名 + 说明含 `rb_lbl` 两种口径都查） | 0 |
| 工单（含 `SqlWorkflowContent`） | 0 |
| 实例 | 0 |
| 测试账号 | 三个全部**停用 + 改随机口令** |

用户自己的数据**未受影响**（只读核对）：

```
id=26 「20261229」 policy=strict derive=pending progress=(0, 2)
     成员: wf#10306「测试」[workflow_manreviewing]、wf#10369「测试2」[workflow_manreviewing]
wf#10368「测试2」 status=workflow_abort 批次=（不在批次）   ← 上一轮用户自己移除的
```

### 5.4 部署一致性

134 dev 上 12 个改动文件的 md5 与本地**逐字节一致**（0 不一致）；
服务已重启（`archery-prod-gunicorn` / `archery-prod-qcluster` 均 active，`/login/` 200）；
本轮临时脚本（setup / verify / cleanup / probe）已从 dev 上清空。

## 6. 边界与遗留

- **异步 / 定时执行路径**（`sql/utils/execute_sql.py`）拿不到用户上下文
  ⇒ 卡点话术里只给 `wf#编号`（与改动前一致，不泄露跨组名称）。
- **工单名称是自由文本**：可能含空格、括号、换行。界面按 Django 默认转义渲染；
  操作提示走 URL query 参数（`quote()` 编码），不会截断或破坏跳转。
- **改名的工单**：批次看板显示的是**当前**名称，不是加入时的名称快照
  （与现状一致 —— 看板本来就显示当前名称）。留痕里的编号不受影响。
- **★ 顺带发现的既有缺口（本轮未修）**：看板对**跨组成员**不渲染任何操作控件
  （显示「无权限操作」），但**后端写端点没有做同一条校验** ——
  有 `change_releasebatch` 的人构造一个 `item_id` 就能把跨组成员移出批次。
  这是**改动前就存在**的行为，本轮只把「提示文案不泄露名称」这一条兜住了
  （提示里只给 `wf#编号`）。要补的话是另一件事（给写端点加「该成员你无权操作」的校验），
  需要单独一轮 + changelog。
- **工单列表页的批量加入面板**（`sql/templates/sqlworkflow.html`）本来就带工单名称
  （`wf#编号 名称`），**本轮没动它** —— 用户反馈指向的是批次页面；
  它的顺序与格式与新规则不完全一致，如需统一可另开一轮。
