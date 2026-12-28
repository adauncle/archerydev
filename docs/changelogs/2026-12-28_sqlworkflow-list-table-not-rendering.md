# 修复：SQL 上线页（工单列表页）表格不渲染

> 日期：2026-12-28
> 引入阶段：Phase 3（上线批次两列 + 批次筛选），2026-12-28
> 发现阶段：Phase 5（工单列表页勾选批量加入）验收时
> 影响文件：`sql/templates/sqlworkflow.html`
> 上游基线：Archery v1.14.0
> 关联变更：`docs/changelogs/2026-12-28_workflow-exec-order-phase3.md`、`docs/changelogs/2026-12-28_workflow-exec-order-phase5.md`

---

## 1. 症状

- 打开 `/sqlworkflow/`（SQL 上线）：**表格区域一片空白**，连表头都没有；
  但页面本身 **HTTP 200**、左侧导航、日期控件、筛选下拉都正常。
- 浏览器控制台有 JS 报错（Phase 5 验收时截图为）：
  `Uncaught SyntaxError: Numeric separators are not allowed at the end of numeric literals`
  —— 报错位置在 `sqlworkflow:1198`。
- 后端完全正常：`/sqlworkflow_list/` 接口有数据、Phase 3 的「上线批次 / 顺序」两列
  字段都在、筛选也生效 —— 只有**表格渲染不出来**。

## 2. 根因

`sql/templates/sqlworkflow.html` 里 bootstrap-table 的 `columns` 数组是一段**内联 JS**。
向数组里插入新列时，**漏了对象闭合括号**，导致这段 JS 语法错误，
**整个 `<script>` 块无法解析** ⇒ bootstrap-table 根本没初始化 ⇒ 表格空白。

具体两处（都属于同一类错误）：

| # | 位置 | 写法 | 应为 |
|---|------|------|------|
| 1 | Phase 3 引入「上线批次 / 顺序」两列 | `{% if release_batch_enabled %}, {` | `{% if release_batch_enabled %}` 换行 + `}, {` |
| 2 | Phase 5 引入「勾选」列 | `},` | `}, {` |

`columns: [{` 里的第一个 `{` 是**数组第一个元素（对象）的开括号**，
所以每插入一列，后面必须补 `}, {`；漏补就成了：

```js
columns: [{
    title: '组',
    field: 'group_name'
, {                       // ← 上一层的 '}' 丢了
    title: '上线批次',
```

浏览器在解析到 `, {` 时的报错信息具有误导性：
`2026-12-28_workflow-exec-order-phase3.md` 里的 `28_` 被当成**数字分隔符**，
于是报「Numeric separators are not allowed at the end of numeric literals」——
看起来像数字写错了，实际是**上一行缺了 `}`**。

### 为什么之前没发现

Phase 3 的验收（页面 200、接口有数据、字段断言通过）全部照常通过：

| 检查 | 能否发现 |
|------|----------|
| 页面 HTTP 200 | ❌ |
| 单测断言页面里含 `title: '上线批次'` | ❌ |
| 列表接口 E2E（真实 POST `/sqlworkflow_list/`） | ❌ |
| **浏览器实拍** | ✅ |
| `node --check` 内联 JS | ✅ |

⇒ **134 dev 上从 Phase 3 部署起，SQL 上线页的表格就一直是空白的**，直到 Phase 5 验收
时浏览器实拍才暴露。

## 3. 修法

1. 两处补齐闭合括号（`sql/templates/sqlworkflow.html` 的 `columns` 数组）；
2. **加两个回归守卫**（`tests/test_release_batch_batchadd.py`）：
   - `test_columns_array_elements_are_wellformed` —— 按括号深度扫描 `columns` 数组，
     要求每个顶层元素都是完整的 `{ ... }`；能同时抓出「少了闭合」与「元素悬空」两种形态；
   - `test_no_multiline_html_comment_inside_inline_script` —— 内联 `<script>` 里
     不允许出现**跨行**的 HTML 注释（`<!--` 在 JS 里只注释到行尾，跨行会把后面几行
     当成代码解析）。
3. 端到端脚本 `_e2e_rb_phase5.py` 增加一步：把三个页面的**全部**内联 JS 抠出来，
   拿回本地逐段 `node --check`（不能只抠本次新增的那段 —— 本次两个坑都在别的块里）。

## 4. 验证

- **单测**：新增守卫后 `tests/test_release_batch_batchadd.py` **20 项全过**；
  全量回归 **311 passed**（134 dev，`--reuse-db`）。
- **内联 JS 语法**：三个页面共 **12 段**内联 JS，逐段 `node --check` **12/12 OK**。
- **守卫有效性**：用**真实坏页面**导出样本回灌 ⇒ 守卫报不合法（证明不是摆设）；
  另用 4 个手工样本（两种坏形态 + 两种好形态）锁死行为。
- **端到端**：134 dev 真实 HTTP **38/38 PASS**。
- **浏览器实拍**：用户在 Chrome 刷新 SQL 上线页，确认
  **表格正常渲染、最左侧有勾选方框、点一个后显示「已选 1 个工单」**。

## 5. 影响与遗留

- 影响面：**仅 134 dev**（Phase 3 部署后、修复前的这段时间）。
  110 prod 未部署上线批次功能 ⇒ 不受影响；Phase 4 发布时会带上修复后的模板。
- 本次同时修掉的同类问题：Phase 5 勾选列插入时漏 `}, {`（同一模板、同一类错误）。
