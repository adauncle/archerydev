# 上线批次 Phase 5 —— 工单列表页勾选批量加入批次

> 日期：2026-12-28
> 关联设计：`docs/designs/2026-12-18_workflow-exec-order-design.md`（§6.4 工单列表页）
> 关联规划：`docs/designs/2026-12-18_workflow-exec-order-dev-plan.md`（§5 Phase 3 的延伸）
> 关联阶段：Phase 3（工单列表页两列 + 批次筛选）的延伸
> 上游基线：Archery v1.14.0

---

## 1. 这一阶段要解决什么

Phase 3 把「上线批次」「顺序」两列和批次筛选做进了工单列表页，但**加工单仍然只能手填工单号**：

> 看板页「加入工单」输入框填 `wf#xxx` → 提交 → 回看板 → 再填下一个 → ……

一次上线八个工单就要点八次、回看板八次；顺序完全由"谁先被加进去"决定。

Phase 5 把它改成：**在工单列表页勾选一批工单 → 一次加入**（可直接加入已有批次，也可一站式新建批次并加入）。

## 2. 方案（用户 2026-12-28 拍板）

选 **方案 A：工单列表页勾选后批量加入**（另两个备选：看板页列候选工单勾选、粘贴工单号批量加入）。

理由：DBA 本来就是在工单列表页挑工单的（那里能同时看到状态、组、实例、提交人），
在别处挑一遍再回来填 id 是白折腾。

## 3. 交互设计

| 元素 | 行为 |
|------|------|
| 勾选列 | 表格最左新增一列，每行一个 checkbox，**跨页保留勾选** |
| 已选面板 | 工具条显示「已选 N 个」；表格上方面板列出已选工单（wf# + 名称），带「清空」 |
| 批量加入 | 选目标批次 → 提交 → 弹窗报结果（成功 N 个 / 跳过 M 个 + 逐条原因） |
| 新建批次并加入 | 弹窗填批次名 / 卡点强度 / 主组 / 需求链接 / 备注 → 建批 + 加入 → 回到列表页并把新批次加进下拉 |
| 已在批次的工单 | 该行勾选位显示「—」（不可勾），鼠标悬停提示「已在批次：X」（数据来自 Phase 3 已有的 `release_batch_name`） |
| 无 `change_releasebatch` | 整个勾选列与批量加入控件都不渲染（页面与改动前完全一致） |

## 4. 关键设计决策

### 4.1 勾选列自己画，不用 bootstrap-table 内置的 `checkbox: true`

- **根因**：平台里的 bootstrap-table 是 **1.22.4**，**没有 `checkField`**（已 grep 确认命中 0 次）
  ⇒ 内置勾选列的 `getSelections()` 只返回**当前页**勾选的行，翻页就丢。
- **做法**：自己写一列 formatter，输出 `<input type="checkbox" class="rb-pick-box" data-wf-id="...">`，
  用**自己的 JS 数组**（`rbPicked`）维护已选集合，并在 `onLoadSuccess`（翻页/筛选后重新渲染）按
  `data-wf-id` **恢复勾选** ⇒ 跨页、跨筛选都稳，且不依赖 bootstrap-table 的私有行为。
- **旁证**：平台里 bootstrap-table 的勾选事件（`check.bs.table` / `uncheck.bs.table` /
  `check-all.bs.table`）在 1.22.4 是有的（各命中 1~2 次），但内置 `getChecked()` 没有（0 次）。
- **XSS**：勾选框用 `document.createElement` 构造后取 `outerHTML`（不拼 `innerHTML`），
  工单名里的引号不会破 HTML；已选面板同样用 DOM 节点 + `textContent` 渲染。

### 4.2 顺序 = 工单号升序（= 提交先后）

批量加入按 **workflow id 升序**追加到队尾。理由：列表是服务端分页，"用户勾选的先后顺序"
跨页无法可靠还原；而 id 升序稳定、可预期，且天然等于"提交先后"。

### 4.3 部分成功，不是全有或全无

一次加八个，其中一个状态不对 ⇒ 全部回滚会让用户反复试。
**做法**：逐个校验，不合格的**跳过并记原因**，其余照常加入；结果在弹窗里逐条列出。
（整个批次仍在**一个事务**里：中途出现真正的异常 ⇒ 整体回滚，不会留半截。）

### 4.4 批量加入**不锁工单行**

单条 `add_member` 会 `select_for_update()` 锁工单行；批量时**不锁** ——
执行中的工单状态已是 `workflow_queuing`/`workflow_executing`，本就不满足"已审批通过"的加入条件；
而批量锁 20 个工单行会与执行链抢锁（DBA 点一次"批量加入"可能卡在某个正在执行的工单上）。

### 4.5 批量加入**不发通知**

加入工单本身不发通知（Phase 2 只有"顺序被调整""工单被卡"才发）⇒ 加八个不会刷屏。

### 4.6 新建批次 + 加入 = 一个事务

`create_with_items`：建批次、写创建留痕、加成员、写成员留痕 —— 全在一个事务里。
中途失败 ⇒ 批次也不留下（不会出现"空批次 + 半批成员"）。

### 4.7 上游文件影响

| 文件 | 改动 | 注释头 |
|------|------|--------|
| `sql/templates/sqlworkflow.html` | 勾选列 + 已选面板 + 批量加入交互 | `## CUSTOM-MODIFIED` |
| `sql/views.py::sqlworkflow` | 上下文注入：可加入的批次、用户所在资源组、是否有 `change_releasebatch` 权限 | `## CUSTOM-MODIFIED` |

`sql/sql_workflow.py` **不用改**：勾选列需要的 `id` / `workflow_name` / `release_batch_name`
（判断"已在批次"）Phase 3 已经返回了。

## 5. 新增端点

```
POST /release_batch/<batch_id>/member/add_batch/    批量加入已有批次
     参数 workflow_ids（逗号分隔）
     权限 sql.change_releasebatch
     返回 {ok, added:[{workflow_id,seq}], skipped:[{workflow_id,reason}], batch_url}

POST /release_batch/create_with_items/              新建批次并加入
     参数 name / demand_url / group_id / policy / remark / workflow_ids
     权限 sql.add_releasebatch + sql.change_releasebatch
     返回 {ok, batch_id, batch_url, added:[...], skipped:[...]}
```

## 6. 验证

### 6.1 单测

`tests/test_release_batch_batchadd.py`（**20 项，全过**）：

- 服务层 `add_members_batch`：按工单号升序追加 / 接在队尾 / 部分成功逐条记原因 /
  批次已中止拒绝 / 重复 id 去重 / 每个工单一条 `add_item` 留痕；
- 视图层 `add_members`：成功 / 空参数 400 / 无权限 `PermissionDenied` / 无权查看的工单跳过；
- 视图层 `create_with_items`：成功 / 批次名必填 / 权限（缺 add 或缺 change 都拒） /
  **失败时批次也不留下**（monkeypatch 制造异常，验证事务回滚）；
- `_parse_ids` 的分隔符解析（逗号 / 空格 / 换行 / 重复参数 / 非数字丢弃）；
- 工单列表页：有 `change_releasebatch` ⇒ 出现勾选列与三个控件；无 ⇒ 整个不渲染；
  总开关关 ⇒ 零侵入；
- **回归守卫**：内联 `<script>` 里没有跨行 HTML 注释；`columns` 数组的每个顶层元素
  都是完整的 `{ ... }`（见 §7）。

**全量回归**：慢查询系列 + 上线批次系列 = **311 passed**（134 dev，`--reuse-db`）。

### 6.2 134 dev 端到端（真实 HTTP 打运行中的 gunicorn:9003）

`scripts/_e2e_rb_phase5.py` —— **38 项全过**，覆盖：

- 真实 POST `/release_batch/<id>/member/add_batch/`：乱序 + 夹一个状态不合格的工单 ⇒
  合格的两个按 **id 升序**加入、seq 1/2；不合格的那个进 `skipped` 并给出原因
  （「状态是「已正常结束」，只能加入「已审批通过、尚未执行」的工单。」）；
- **落库核对**：批次成员数、落库顺序、每个工单一条 `add_item` 留痕；
- 重复加入 ⇒ 跳过并说明所在批次，**不新增成员**；
- 用只有 `change_releasebatch` 的普通账号：自己的工单正常加入、**别人的工单进 skipped**
  并写「无权查看 wf#xxxx。」；
- 真实 POST `/release_batch/create_with_items/`：批次 + 成员 + `create` 留痕；
  批次名为空 ⇒ 400 且不落库；
- 无权限账号 ⇒ **403**，且没有加进任何工单；
- 工单列表页 200，勾选列 / 目标批次下拉 / 三个按钮 / 已选面板 / CSRF token 全部在；
- 列表接口真的返回 E2E 造的工单，且已在批次的行带 `release_batch_id`（勾选位显示「—」）。

### 6.3 内联 JS 语法校验

把三个页面（工单列表页 / 批次看板 / 批次列表）渲染后的**全部 12 段**内联 JS 抠出来，
本地 `node --check` 逐段过：**12/12 OK**。

> ★ 必须抠**全部**段，不能只抠本次新增的那段 —— §7 的两个坑都在**别的** script 块里。

### 6.4 浏览器人工确认（用户实拍）

用户在 Chrome 打开 `http://172.20.2.134:9003/sqlworkflow/` 实拍确认：

- 工单表格正常渲染（工单名称 / 类型 / 发起人 / 状态 / 上线批次 / 顺序 …）；
- 最左侧一列有可勾选的方框，**已在批次的行显示「—」**；
- 点一个方框 ⇒ 工具条出现「已选 1 个工单」，表格上方出现「已选 1 个 | wf#10329 … | 清空」；
- 「上线批次」「顺序」两列有值（如 `rb_p5_e2e 批次 2/2`）。

### 6.5 残留

E2E 造的批次 / 工单 / 账号 / 实例在 `PART=cleanup` 里按前缀清掉；
**用户自己的「阿萨大大」批次保留**。

## 7. 踩坑记录

### 7.1 在 `<script>` 块里写**跨行** HTML 注释 ⇒ 整块 script 语法失败

JS 沿用 HTML 风格的单行注释：`<!--` **只注释到行尾**。所以下面这段：

```js
columns: [{
<!-- CUSTOM-MODIFIED: ... 2026-12-28_workflow-exec-order-phase5.md §4.1
     ...说明...
     用 DOM 构造（不拼 innerHTML）⇒ ... -->
    title: '',
```

只有第一行被注释掉，**第 2 行开始全部被当成 JS 代码** ⇒
`2026-12-28_workflow-...` 里的 `28_` 被解析成数字分隔符 ⇒ 浏览器报
`Uncaught SyntaxError: Numeric separators are not allowed at the end of numeric literals`
⇒ **整个 `<script>` 块挂掉** ⇒ bootstrap-table 根本没初始化。

- **修法**：`<script>` 块里一律用 `//`（或 `{% comment %}`），不要用 `<!-- -->`。
- **注意**：base.html 里的 `<!-- 解决CSRF-->` 是**单行**闭合的，无害，不要去动它。
- **判据**：`<script>` 块里出现**跨行**的 HTML 注释才是坑。

### 7.2 往 `columns: [{` 里插入新列时**漏了 `}, {`**

`columns: [{` 里的第一个 `{` 是**数组第一个对象**的开括号。插入新列时若只补了 `},`：

```js
columns: [{
    title: '', field: 'rb_pick', ...
},              // ← 闭合了 rb_pick 对象
    title: '工单名称',   // ← 悬空！下一个对象的 '{' 没了
```

⇒ 浏览器报 `Unexpected token ':'` ⇒ bootstrap-table 没初始化 ⇒ **表格一片空白**。

- **修法**：新列后面补 `}, {`（第一个元素）或 `},` + `{`。
- **同源**：Phase 3 插入「上线批次 / 顺序」两列时用了
  `{% if release_batch_enabled %}, {` —— 同样漏了闭合 ⇒
  **134 dev 上 SQL 上线页从 Phase 3 起表格一直是空白的**（页面却 200）。
  详见 `docs/changelogs/2026-12-28_sqlworkflow-list-table-not-rendering.md`。

### 7.3 页面 200 + 单测全过 + API E2E 全过，**照样可能整个页面的 JS 是坏的**

这一类错误（§7.1 / §7.2）**不会**让页面 500，也**不会**让任何后端断言失败：

| 检查 | 能不能发现 §7.1 / §7.2 |
|------|------|
| 页面 HTTP 200 | ❌ |
| 单测断言页面里含 `field: 'rb_pick'` | ❌ |
| API 端点 E2E（真实 POST） | ❌ |
| **浏览器实拍**（表格有没有出来） | ✅ |
| `node --check` 内联 JS | ✅ |
| `columns` 数组结构扫描 | ✅ |

⇒ 端到端脚本里加了「把三个页面的**全部**内联 JS 抠出来逐段 `node --check`」这一步，
单测里加了「`columns` 数组结构扫描」与「跨行 HTML 注释检测」两个守卫。

### 7.4 `columns` 数组守卫自己踩的坑

写第一版结构扫描时，把 `(` / `[` 也当成了"元素开头"，误报；
第二版漏了「元素闭合」这一支，把数组整个吞掉，也误报。
⇒ 最后用显式状态机（`expect` → `in` → `expect_key` → `after`）重写，
并用**四种样本**（两种坏形态 + 两种好形态，含"属性值本身是对象"）锁死行为，
其中"坏样本"直接取真实坏页面，保证守卫不是摆设。

## 8. 后续

- 110 prod 零改动；发布仍属 Phase 4，需逐项授权。
- 未做：跨批次顺序、批次时间窗、一键串行执行（见开发规划 §9 本期明确不做）。

