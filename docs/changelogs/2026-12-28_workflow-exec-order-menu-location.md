# 上线批次 —— 菜单位置修正（从「SQL优化」移到「SQL审核」）

> 日期：2026-12-28
> 关联设计：`docs/designs/2026-12-18_workflow-exec-order-design.md`
> 关联规划：`docs/designs/2026-12-18_workflow-exec-order-dev-plan.md`
> 关联阶段：Phase 1（菜单入口）的落位修正，独立于 Phase 0~3 的功能开发
> 上游基线：Archery v1.14.0

---

## 1. 症状

「上线批次」菜单挂在顶部 **SQL优化** 下面，和「优化工具」「慢查日志」并列。

但这个功能管的是**工单的上线执行顺序**：批次里的成员就是「SQL上线」列表页里的那些工单，
卡点也直接挂在工单执行链上（`sql_workflow.py::execute` / `execute_sql.py::execute`）。
它属于 **SQL审核** 区，不属于 SQL优化 区。

## 2. 根因

Phase 1 落菜单时，是按「加在最后一个二级菜单里」的位置插进去的，
**没有按功能语义判断归属** ⇒ 菜单项挂错了父菜单。

## 3. 修法

`common/templates/base.html`：把「上线批次」条目从 **SQL优化** 的
`<ul class="nav nav-second-level">` 里挪到 **SQL审核** 的同一个 `<ul>` 里（排在「SQL上线」「SQL分析」之后）。

- 菜单项自身的守卫**不变**：`{% if release_batch_enabled and perms.sql.menu_releasebatch %}`
  （功能总开关 + 菜单权限码，缺一不显示）
- 父菜单「SQL审核」本身的守卫是平台既有的 `perms.sql.menu_sqlcheck`，**未改动**

## 4. 影响面

| 项 | 变化 |
|----|------|
| 菜单挂载位置 | SQL优化 → **SQL审核** |
| 可见性 | 进「SQL审核」区需要 `sql.menu_sqlcheck`（平台既有守卫）——本来就是做 SQL 上线工单的人，天然持有 |
| 路由 / 权限码 / 页面 / 卡点逻辑 | **完全不变**（一行 JS / CSS 都没动） |
| 数据模型 | 无变更，无迁移 |

## 5. 验证

**端到端（134 dev，真实渲染 `base.html` 的导航）** —— 用超级用户 `archery` 登录后
请求 `/release_batch/list/`（该页 extends `base.html`，导航与首页一致），
解析 body 里每个 `nav nav-second-level` 块并定位「上线批次」链接归属：**6 / 6 PASS**

| 断言 | 结果 |
|------|------|
| 页面渲染成功（HTTP 200） | PASS |
| 「上线批次」链接存在 | PASS |
| ★ 「上线批次」挂在 **SQL审核** 的二级菜单下 | PASS（实际挂在：SQL审核） |
| ★ 「上线批次」**不在** SQL优化 的二级菜单下 | PASS（SQL优化 区现存子项：优化工具、慢查日志） |
| SQL审核 区同时含 SQL上线 / SQL分析 / 上线批次 | PASS |
| 批次列表页仍可打开（HTTP 200） | PASS |

**单测**：全量回归 **287 passed**（慢查 10 个文件 + release_batch 5 个文件）——
本次只改模板挂载位置，无回归。**没有单测断言菜单位置**（已 grep 确认），
所以菜单位置的正确性由上面这条端到端断言守住。

## 6. 踩坑记录

- **落菜单要看语义，不要看位置**：往二级菜单里加条目时，先问「这个功能归哪一区」，
  再决定挂在哪个 `<ul>` 下。挂错父菜单不影响功能可用性（链接照样能进），
  但会让使用者在该区找不到入口 —— 属于「能跑但不好用」的问题，只能靠人眼发现。
- **Django test client 的 Host**：dev 的 `ALLOWED_HOSTS` 里没有 `testserver`，
  用 `Client()` 取页面必须显式传 `HTTP_HOST="127.0.0.1"`，否则一律 400。
  （首页 `"/"` 还会 302，改用 `/release_batch/list/` 取导航更稳。）

## 7. 架构图影响

**无需改图**：本次只改菜单挂载位置，未触及模块结构 / 执行流程 / 页面路由 / 拦截点 / 数据模型
（AGENTS.md 硬规则 8 的五类）。架构图 §一「菜单与权限码」一行记的是**代码位置**
（`common/templates/base.html`），不含导航树，不受影响。

## 8. 后续

- 110 prod 零改动 —— 菜单位置修正与发布无关，随 Phase 4 一起上 prod。
- 本次一并入库 `docs/manuals/2026-12-28_release-batch-usage.html`（上线批次操作使用说明），
  手册里的「菜单位置」已同步改成 **SQL审核 → 上线批次**。
