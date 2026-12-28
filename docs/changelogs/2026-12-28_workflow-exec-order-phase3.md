# 上线工单顺序（上线批次）· Phase 3 —— 工单列表页两列 + 批次筛选

> 日期：2026-12-28
> 关联设计：`docs/designs/2026-12-18_workflow-exec-order-design.md`（§6.4 / §7）
> 关联规划：`docs/designs/2026-12-18_workflow-exec-order-dev-plan.md`（§5）
> 架构图：`docs/designs/2026-12-18_workflow-exec-order-diagram.html`
> 上一阶段：`docs/changelogs/2026-12-28_workflow-exec-order-phase2.md`
> 上游基线：Archery v1.14.0

---

## 1. 这一阶段做了什么

Phase 0/1/2 把「批次 → 卡点 → 能调序」整条链打通了，但 DBA 回到**工单列表页**时，
看到的还是一张与上线批次毫无关系的表 —— 哪些工单在批次里、我排第几，只能一个个点进详情页看。

Phase 3 在工单列表页补上**「上线批次」「顺序」两列**和一个**批次筛选下拉**，
让"这次上线有哪些工单、谁该先执行"在列表页一眼可见、可筛。

## 2. 交付物

### 2.1 新增文件

| 文件 | 作用 |
|------|------|
| `sql/extensions/release_batch/services/listview.py` | 列表页的批次取数与筛选逻辑（app 内，与上游文件解耦） |
| `tests/test_release_batch_listview.py` | Phase 3 单测 |
| `docs/changelogs/2026-12-28_workflow-exec-order-phase3.md` | 本文件 |

### 2.2 修改文件

| 文件 | 改动 |
|------|------|
| `sql/extensions/release_batch/services/__init__.py` | 导出 listview |
| `sql/sql_workflow.py::_sql_workflow_list` | 支持按批次筛选；给每行补「上线批次 / 顺序」两列的数据 |
| `sql/views.py::sqlworkflow` | 上下文注入筛选下拉用的可见批次列表 + 功能开关标志 |
| `sql/templates/sqlworkflow.html` | 工具条加「上线批次」下拉；表格加两列；下拉变更自动刷新 |
| `docs/designs/2026-12-18_workflow-exec-order-diagram.html` | 架构图同步（列表页两列 + 筛选） |
| `docs/designs/2026-12-18_workflow-exec-order-design.md` | §6.4 落点修正 + Phase 3 状态回填 |
| `docs/designs/2026-12-18_workflow-exec-order-dev-plan.md` | Phase 3 状态回填 |

### 2.3 关键接口

```
GET  /sqlworkflow/                       工单列表页（工具条多一个「上线批次」下拉，表格多两列）
POST /sqlworkflow_list/                  列表数据接口
     参数 release_batch_id                按批次筛选（传空 = 不过滤）
     返回行新增 release_batch_id / release_batch_name / release_batch_seq /
           release_batch_total / release_batch_url
```

**无模型变更、无数据库迁移**。

## 3. 关键设计决策

### 3.1 「上线批次」列的口径：能看工单 ⇒ 能看到它的批次上下文

列表页的行**本来就是按用户自己的工单权限过滤出来的**（超管/审计员全量、组内执行权限看本组、
其他人只看自己提交的），所以行里的工单用户本来就有权看。

那要不要再按**批次主组**给批次名打码？**不打**。理由：

- Phase 1 的工单详情页「上线批次」区块**本来就没有**按批次可见范围打码 ——
  能看工单就能看到它所属批次的名字。列表页若反过来打码，同一个平台两处口径不一致，
  DBA 会遇到"详情页看得见、列表页看不见"的怪事；
- 批次名是工单的执行上下文的一部分，隐藏它反而让人不知道"为什么这个工单被卡了"。

**但跳转链接要给权限**：只有该用户**有权查看该批次**时，批次名才是可点链接（指到看板）；
无权查看时给纯文本 —— 既避免点进去 404，也不把批次内部结构暴露出去。

### 3.2 批次筛选下拉：只列可见批次，传了看不见的批次 id ⇒ 空列表

- 下拉里的批次 = `visible_batches(user)`（按批次主组判可见范围），且要求用户有 `sql.view_releasebatch`；
- 筛选接口收到一个该用户**无权查看**的批次 id 时，返回**空结果集**而不是忽略该参数 ——
  忽略等于"批次不存在"，空集等于"这个批次里没有你能看的工单"，两者都不泄露。

### 3.3 取数逻辑放 app，上游文件只做一次 try/except 调用

工单列表页与列表接口都是上游文件，但"批次列怎么算"是本功能的业务规则
⇒ 全部放 `services/listview.py`，上游文件只做一次 `try/except` 调用，
**功能未启用 / 判定出错时行为与改动前完全一致**（与 Phase 1 详情页区块同一套路）。

### 3.4 权限：Phase 1 已备齐，本阶段不需要新权限码

| 动作 | 权限 | 来源 |
|------|------|------|
| 看批次看板（菜单） | `sql.view_releasebatch` | Phase 1 |
| 建批次 | `sql.add_releasebatch` | Phase 1 |
| 加成员 / 调序 / 插队 | `sql.change_releasebatch` | Phase 1 |
| 看列表页两列 | 无额外权限（跟工单列表页本身一致） | — |
| 用批次筛选下拉 | `sql.view_releasebatch` | Phase 1 |

### 3.5 顺序列显示 `3/8`

`我在第几位 / 批次共几个成员`。不在批次 ⇒ 空。
批次总数用一次 `values_list().annotate(Count)` 统计（不是"当前页有几个"）。

## 4. 落地偏差说明

| # | 设计稿/规划的写法 | 本阶段的落地 | 原因 |
|---|-------------------|---------------|------|
| 1 | §6.4「该页是 Element UI `el-table`（列定义在 line 188 起），加列方式与现有列一致」 | 该页实际是 **bootstrap-table**（`columns: [...]` 数组 + `/sqlworkflow_list/` 服务端分页），按 bootstrap-table 的方式加列 | 设计稿写的是 Element UI，但这个页面从来不是 Element UI（Element UI 只在 `sqlworkflow.html` 之外的其它页用）。按实际栈加列才是能跑的写法 |
| 2 | §6.4 只说「新增两列 + 筛选下拉」 | 额外加了「批次名可点跳看板」（仅当用户有权查看该批次时） | 规划 §5 任务 3.2 明确要求"批次筛选与看板跳转联动" |
| 3 | §7 的跨组打码规则 | 列表页**不**对批次名打码（只对"跳看板链接"设限） | 见 §3.1：与详情页区块保持同一口径 |

## 5. 验证

### 5.1 pytest

| 范围 | 命令 | 结果 |
|------|------|------|
| 本阶段单测 | `pytest tests/test_release_batch_listview.py --reuse-db -q` | **11 passed**（首过，无需返工） |
| 全量回归 | `pytest`（慢查 10 个文件 + release_batch 5 个文件） | **287 passed**（Phase 2 的 276 + 本阶段 11） |

### 5.2 134 dev 端到端真跑

**真实 HTTP 打运行中的 gunicorn（9003）+ 真实 DB**，不是模拟、不是 dry-run。
脚本：`scripts/_e2e_134_phase3.py`（不入库），开关切换：`scripts/_sh_134_phase3_switch.sh`。

**PART=on（功能开）—— 12 / 12 PASS**

| 用例 | 断言 |
|------|------|
| C0 | 登录成功 |
| C1 | 工单列表页 GET 200 |
| C2 | 工具条出现「上线批次」下拉 |
| C3 | 下拉里列出本批次（按批次可见范围） |
| C4 | 表格有「上线批次」「顺序」两列定义 |
| C5 | 列表接口返回全部工单 |
| C6 | 批次成员的行带上 批次名 / 顺序 / 总数 / 看板链接 |
| C7 | 第二个成员的顺序是 `2/3` |
| C8 | 不在批次的工单 ⇒ 两列为空 |
| C9 | 按批次筛选 ⇒ 只剩批次内 3 条工单 |
| C10 | 传了**不存在**的批次 id ⇒ **空结果集**（不泄露该批次是否存在） |
| C11 | 行里的看板链接能打开（200 且能看到批次名） |

**PART=off（A/B 对照，功能关）—— 6 / 6 PASS**

| 用例 | 断言 |
|------|------|
| D0 | 登录成功 |
| D1 | 列表页 200 |
| D2 | ★ 功能关闭 ⇒ **没有**「上线批次」下拉 |
| D3 | ★ 功能关闭 ⇒ 表格**没有**这两列 |
| D4 | 接口正常返回 |
| D5 | ★ 功能关闭 ⇒ 行里**没有**批次字段（零侵入，与改动前完全一致） |

**A/B 对照的做法**：改 dev 的 `.env` 把 `CUSTOM_RELEASE_BATCH_ENABLED` 置 `False` →
重启 `archery-prod-gunicorn` / `archery-prod-qcluster` → 跑 `PART=off` → 改回 `True` → 重启 →
`diff .env.bak_phase3_ab .env` 确认**逐字节一致**（环境文件已完整还原，无残留）。

### 5.3 收尾核对

| 项 | 结果 |
|----|------|
| 残留（批次 / 成员 / 留痕 / 工单 / E2E 用户 / 假实例） | **全部 0** |
| 平台真实数据（实例 / 工单 / 查询权限） | **4 / 132 / 99** —— 与改动前一致，未受影响 |
| gunicorn 日志 | **0 条 traceback** |
| 服务状态 | `archery-prod-gunicorn` / `archery-prod-qcluster` 均 `active` |
| **110 prod** | **零改动** |

## 6. 踩坑记录

### 6.1 设计稿写的是 Element UI，页面实际是 bootstrap-table

- **症状**：按设计稿 §6.4 的"Element UI `el-table`，加列方式与现有列一致"去写，
  结果列定义根本不生效；
- **根因**：`sql/templates/sqlworkflow.html` 从来不是 Element UI —— 它用的是 **bootstrap-table**
  （`columns: [...]` 数组 + `/sqlworkflow_list/` 服务端分页）。Element UI 只在别的页面用；
- **修法**：按实际栈加列（`columns` 数组里插两项 + `queryParams` 传筛选参数）；
- **遗留**：设计稿 §6.4 的表述已在本 changelog §4 记为**有意偏差**，dev-plan §5 任务 3.1 同步改写。

### 6.2 bootstrap-table 的 formatter 输出**不被转义** ⇒ 批次名不能用 innerHTML 拼

- **症状**：新增的「上线批次」列要显示批次名（**用户输入**）；
- **根因**：平台既有的 formatter 全部返回 HTML（"操作"列的 `<button onclick>`、"工单名称"列的 `<a>`）
  且**实际渲染正常** ⇒ 说明 bootstrap-table 把 formatter 的返回值**直接塞进 innerHTML**，不做转义。
  也就是说，**不能靠"框架会帮我转义"来防 XSS**；
- **修法**：批次名用 DOM API 构造 —— `document.createElement('span')` + `textContent = value`，
  看板链接用 `setAttribute('href'/'title')` + `textContent`，
  **不做任何字符串拼接**（不 `"<a href='" + url + "'>"`）；
- **旁证**：既有的"innerHTML 注入必 escape HTML"规矩（D38 续 4）在这里**不够用** ——
  本项目的惯例是**从源头不把用户输入当 HTML**，比事后 escape 更稳。

### 6.3 jQuery 对不存在的元素 `.val()` 返回 `undefined`

- **症状**：功能总开关关闭时，模板里的 `#release_batch_id` 根本不存在，
  而 `queryParams` 里写的是 `release_batch_id: $("#release_batch_id").val()`；
- **根因**：jQuery 对空集合的 `.val()` 返回 `undefined` ⇒ 序列化后请求里带上
  `release_batch_id=undefined` 这个**字符串** ⇒ 后端 `int("undefined")` 抛 `ValueError`；
- **修法**：显式判存在 —— `$("#release_batch_id").length ? $("#release_batch_id").val() : ""`。
  （后端 `filter_queryset_by_batch` 也做了 `int()` 的 try/except 兜底，双保险。）

### 6.4 改 CRLF 文件时，`edit` 的 old_string 容易匹配不上

- **症状**：按 `read` 出来的内容拼 `old_string` 去改 `sql/templates/sqlworkflow.html`，报
  "Could not find the exact text"；
- **根因**：该文件行尾是 CRLF，整块文本匹配时空白/行尾对不上；
- **修法**：改用**更短且唯一**的锚点（例如 `<option value="{{ rgp.group_id }}">{{ rgp.group_name }}</option>`
  这类只出现一次的行）去定位，命中率高得多。

### 6.5 bootstrap-table 的 escape 行为在 minified 库里读不出来

- **症状**：想确认"formatter 输出到底转不转义"，去读
  `common/static/bootstrap-table/js/bootstrap-table.min.js` —— 压缩后根本读不出逻辑；
- **结论**：**别去猜 minified 源码**。用平台既有 formatter 的**实际渲染行为**反推即可
  （既有 formatter 返回 HTML 且生效 ⇒ 不转义）。这个结论直接催生了 6.2 的修法。

### 6.6 架构图新面板：连线穿盒 + 标签压住盒内标题

- **症状**：新增的「五、工单列表页的两列与批次筛选」面板渲染出来，
  中间那个盒子「列表接口 /sqlworkflow_list/」的标题与副标题**叠在一起**，
  一条横线**直接从盒身上穿过去**；
- **根因**：
  ① 连线画成 `M262 31 H536`（列表页右边缘 → 看板左边缘），而中间的盒子正好落在
  x=282..522 ⇒ 横线**横穿盒身**；
  ② 标签用 `.bnd`（`text-anchor:start`）放在 x=330, y=22，
  而盒内 `.t1` 标题是 `text-anchor:middle` 居中在 x=402, y=24
  ⇒ 两段文字**占同一条基线、同一竖直区间**；
- **修法**：给这条连线一条**顶层专用通道** —— 改成 `M142 38 V22 H620 V38`
  （从列表页**顶部**绕行到看板顶部），标签上移到 y=12；
  三个盒子整体下移 30px（y=8 → y=38），viewBox 高度 220 → 240；
- **纪律**（写 SVG 前先记住）：
  - `.t1` / `.t2` 是 `text-anchor:middle` + `dominant-baseline:middle`，
    **标签文字的 y 坐标不能落进盒内文字的 ±12px 区间**；
  - **连线不许穿盒子** —— 要绕就从顶上/底下绕。
- **验证**：改完用内置浏览器 `file://` 实拍核对（不能只看源码）。


## 7. 风险与后续

- **110 prod 零改动**：本阶段只在 134 dev 验证，发布仍属 Phase 4，需逐项授权。
- **Phase 4 发布前仍需单独确认** prod 库有没有 `sqlexportworkflow.group_id/group_name` 等列
  （prod 的 `sql` app 0001 是残缺 stub，state 里没有 `permission` 模型，禁用 `AlterModelOptions`）。
- **Phase 4 建议 Phase 2 + Phase 3 一起上 prod**：Phase 2 提供调序/插队，Phase 3 提供"在列表页看见批次"，
  三者缺一都会出现"能拦不能调"或"看得见卡点提示却找不到批次在哪"的半成品体验。
