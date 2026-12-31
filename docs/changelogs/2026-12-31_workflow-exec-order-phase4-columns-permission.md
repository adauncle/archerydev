# 上线批次 Phase 4 —— 工单列表页两列/筛选下拉改为「有批次权限才显示」

> **日期**：2026-12-31
> **阶段**：Phase 4 · 段 2（功能已开）—— 可见扰动修正
> **关联变更**：`sql/views.py`（新增 `release_batch_can_view`）、`sql/templates/sqlworkflow.html`（两处守卫）
> **关联文档**：`docs/changelogs/2026-12-31_workflow-exec-order-phase4-deploy-110prod.md` §9.3 / §11

---

## 1. 症状

prod 把功能总开关打开后，**所有登录用户**（含没有任何批次权限的同事）的
工单列表页都多出：

- 两个**空列**「上线批次 / 顺序」；
- 一个**空的下拉**「上线批次」（里面只有占位选项）。

⇒ 对用不上这个功能的人，纯噪声。

## 2. 根因

模板里这两处的守卫是 `release_batch_enabled`，而它是**全局总开关**：

```django
{% if release_batch_enabled %}      ← 筛选下拉
{% if release_batch_enabled %}      ← 两列
```

但**取数侧其实早就按权限判过了**（`sql/views.py`）：

```python
if request.user.has_perm("sql.view_releasebatch") or release_batch_can_change:
    release_batches = visible_batch_choices(request.user)
```

⇒ **守卫与取数口径不一致**：数据按权限给，界面按开关给。
总开关一开，界面就把两列和下拉发给所有人。

## 3. 修法

### 3.1 视图层：把「能不能看」算成一个显式标志

`sql/views.py`：

```python
release_batch_can_change = request.user.has_perm("sql.change_releasebatch")
# 有权查看批次的人才拿得到"目标批次"下拉；有调序权限的人也要能往批次里加工单
release_batch_can_view = (
    request.user.has_perm("sql.view_releasebatch")
    or release_batch_can_change
)
if release_batch_can_view:
    release_batches = visible_batch_choices(request.user)
```

并把 `release_batch_can_view` 放进模板上下文。

### 3.2 模板层：两处守卫改用它

`sql/templates/sqlworkflow.html`：筛选下拉 + 两列，`release_batch_enabled` → `release_batch_can_view`。

### 3.3 为什么「有 change 权限」也算能看

能调序 / 加成员的人本来就要用「目标批次」下拉来选目标批次
⇒ 不能因为没有 `view_releasebatch` 就少东西。
（`change_releasebatch` 的人本来就该看得到批次。）

## 4. **没有**改的东西（刻意保持）

| 项 | 为什么不动 |
|---|---|
| 列表 API 返回的 `release_batch_id / _name / _seq / _total / _url` 字段 | 数据侧口径不变；**看板链接**仍按可见范围打码（`visible_ids`）。界面上不显示 ≠ 数据不能给 |
| 工单**详情页**的批次区块 | 它解释「这个工单卡在批次里 / 为什么执行不了」，对**所有人**都有用（尤其被卡的提交人） |
| 勾选列 / 批量加入面板 | 本来就按 `change_releasebatch` 渲染，没问题 |
| 「上线批次」菜单 | 本来就按 `menu_releasebatch` 渲染（超管可见），没问题 |

## 5. 验证

| 检查 | 结果 |
|---|---|
| dev 单测 | release_batch 子集 **224 passed**（新增 2 条：**无权限 ⇒ 没有下拉/两列**；**只有 change 权限 ⇒ 仍然有**） |
| dev 列表页渲染用例 | 4 条全过（开关开有 / 开关关没有 / 无权限没有 / 只有 change 有） |
| prod | `mkq`（DBA 组，有 view/change）⇒ 下拉 + 两列 + 勾选列都在；`hc`（组外）⇒ **三者都没有**；`/login/` 200、两单元 active、无 traceback |

> 断言全部用 **DOM id**（`release_batch_id` / `rb_pick`）与**真实标签**
> （`title: '上线批次'` / `title: '顺序'`），
> 不用中文文案 —— 模板的 `<!-- CUSTOM-MODIFIED -->` 注释里就有「上线批次」，
> 用文案断言会**假阳性**（见 `2026-12-31_workflow-exec-order-phase4-upstream-gap.md` §5）。

## 6. 落位提示

改的是**上游文件**（`sql/views.py` + `sql/templates/sqlworkflow.html`）
⇒ 生产需落位后**重启 gunicorn 与 qcluster**（模板走 cached loader，不重启不生效）。
