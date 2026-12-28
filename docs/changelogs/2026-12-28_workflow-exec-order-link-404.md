# 上线批次 —— 链接 404 修正（需求链接渲染 + 看板「去执行」路径）

> 日期：2026-12-28
> 关联设计：`docs/designs/2026-12-18_workflow-exec-order-design.md`（§6.2 批次看板）
> 关联规划：`docs/designs/2026-12-18_workflow-exec-order-dev-plan.md`（§3 交付物 1.6 / §4 交付物 2.3）
> 关联阶段：Phase 1（看板 + 详情页区块）的落位修正
> 上游基线：Archery v1.14.0

---

## 1. 症状

人工验证时点到两个链接，都是 404：

| # | 现象 |
|---|------|
| (a) | 批次「阿萨大大」页面的**需求 / 上线单**链接 → 404，实际请求 URL 是 `/release_batch/detail/13/阿三大苏打` |
| (b) | 批次看板里每行的**「去执行」**按钮 → 404 |

## 2. 根因

### (a) 需求链接：任意文本被无条件渲染成链接

`demand_url` 是 `CharField`（最多 500 字），模板里无条件渲染成
`<a href="{{ demand_url }}">需求 / 上线单</a>`。

这个字段的用途是"贴需求单 / 上线单链接"，但**用户完全可以填单号、填说明文字**
（比如「阿三大苏打」）。渲染层不区分「URL」与「普通文本」⇒ 填了非 URL 就变成一个
**相对链接** ⇒ 浏览器按当前路径拼成 `/release_batch/detail/13/阿三大苏打` ⇒ 404。

附带风险：`javascript:` 之类的值也会被原样放进 `href`（href 注入面）。

### (b) 「去执行」：路径前缀写错

`services/board.py` 里写死了：

```python
row["detail_url"] = "/sql/detail/%s/" % item.workflow_id
```

但平台把 sql app 的路由挂在**根路径**（`archery/urls.py`）：

```python
path("", include(("sql.urls", "sql"), namespace="sql"))
```

⇒ 工单详情页的真实路径是 `/detail/<工单号>/`，**没有 `/sql/` 前缀**
（平台其它页面一致：`sql/templates/sqlworkflow.html` 里也是 `"/detail/" + row.id + "/"`）。
所以 `/sql/detail/<id>/` 必然 404。

这个错从 **Phase 1（2026-12-25）** 就在，一直没被发现，原因有二：

- 没有任何单测断言过这个 href；
- 端到端用例只点过**看板链接**（C11），没点过「去执行」——
  **只验了"链接指向哪儿"，没验"那个页面打不打得开"**。

## 3. 修法

### (a) 只有 http/https 才渲染成链接

- 新增 `services/board.py::is_http_url(value)`：只认 `http://` / `https://` 开头；
- 批次看板页（`templates/release_batch/detail.html`）与批次列表页
  （`templates/release_batch/list.html`）都改成：
  **是 URL ⇒ 渲染成外链；不是 ⇒ 按纯文本显示**（`需求 / 上线单：<原文>`），
  这样填错既不会 404，也不会把 `javascript:` 塞进 `href`。

### (b) 「去执行」改用 reverse 取真值

```python
def _workflow_detail_url(workflow_id):
    try:
        from django.urls import reverse
        return reverse("sql:detail", args=(workflow_id,))
    except Exception:  # pragma: no cover
        return "/detail/%s/" % workflow_id
```

## 4. 影响面

| 项 | 变化 |
|----|------|
| 看板「去执行」按钮 | **从必 404 恢复可用** |
| 需求链接（填了真 URL） | 行为不变 |
| 需求链接（填了非 URL） | 不再渲染成坏链接，改为纯文本显示 |
| 路由 / 权限 / 卡点 / 数据模型 | 不变；无迁移 |

## 5. 验证

### 5.1 单测

`tests/test_release_batch_views.py` 新增 **4 项**（视图单测 12 → **16 项全过**）：

| 用例 | 断言 |
|------|------|
| `test_board_go_execute_link_resolves` | 「去执行」href 是 `/detail/<工单号>/`、**不含** `/sql/detail/`，且 `resolve()` 能解析出视图 |
| `test_demand_url_rendered_as_link_only_when_http` | 需求链接填非 URL ⇒ 不出现 `href="阿三大苏打"`，按纯文本显示 |
| `test_demand_url_rendered_as_link_when_http` | 需求链接填真 URL ⇒ 仍是外链 |
| `test_list_page_demand_url_not_link` | 批次列表页同样不把非 URL 渲染成链接 |

全量回归 **291 passed**（原 287 + 新增 4）。

### 5.2 端到端（134 dev，真实 HTTP 打运行中的 gunicorn 9003）

脚本 `scripts/_e2e_rb_link.py`（不入库），**11 / 11 PASS**。关键点：
C6 会**真的把「去执行」那个链接 GET 一次**，确认目标页打得开。

| 用例 | 断言 |
|------|------|
| C1 | 看板页 200 |
| C2 / C3 | 非 URL 的需求链接不再渲染成链接 / 按纯文本显示 |
| C4 / C5 | 看板有「去执行」按钮，href 为 `/detail/<工单号>/`（不再是 `/sql/detail/`） |
| **C6** | **「去执行」目标页真的 GET 得通（HTTP 200）** |
| C7 | 真 URL 的需求链接仍是外链 |
| C8 ~ C10 | 批次列表页同样不把非 URL 渲染成链接，文本仍在 |

### 5.3 A/B 对照（改前失败 / 改后成功，证明因果）

同一份数据、同一条脚本，只换代码：

| | 改前（HEAD 版四个文件） | 改后（修复版） |
|---|---|---|
| 「去执行」href | `/sql/detail/10303/` | `/detail/10304/` |
| **真的 GET 该链接** | **HTTP 404** | **HTTP 200** |
| 非 URL 需求链接 | 仍渲染成 `<a href="阿三大苏打">` | 按纯文本显示 |
| 端到端结果 | 6 PASS / **5 FAIL** | **11 / 11 PASS** |

> A/B 的做法：把 `HEAD` 版的 `board.py` + `views.py` + 两个模板一起换回 dev（**必须四个一起换** ——
> 只换 `board.py` 会因为新版 `views.py` 调用了旧 `board.py` 里没有的 `is_http_url` 而 500，
> 得到的是"半回退"的假象），重启服务，跑同一条脚本，再换回修复版复跑。

### 5.4 收尾

| 项 | 结果 |
|----|------|
| 残留（批次 / 成员 / 工单 / E2E 用户 / 假实例） | **全部清理干净** |
| 服务状态 | `archery-prod-gunicorn` / `archery-prod-qcluster` 均 `active` |
| **110 prod** | **零改动** |

## 6. 踩坑记录

- **不能凭「应用名 + 视图名」拼路径**：平台把 sql app 的 URL 挂在根路径 + namespace，
  真实路径是 `/detail/<id>/` 而不是 `/sql/detail/<id>/`。
  **写死路径之前一律用 `reverse()` 取真值**（本次已改成 reverse）。
- **凡是页面上出现的 href，都要至少验一次它 resolve 得通**：
  本次端到端只验了"链接指向哪儿"，漏了"目标页打不打得开" ⇒ 漏掉一个必 404 的按钮。
  新增的端到端断言直接用 `resolve()` 校验 href，并**真的 GET 一次**。
- **A/B 回退要么全退要么不退**：只退 `board.py`、不退回 `views.py`，
  会因为新版 `views.py` 调用了旧 `board.py` 里没有的 `is_http_url` 而整页 500 ——
  看到 500 别急着下结论，先把相关文件一起退到位再判因果。

## 7. 后续

- **同类路径错误的另一处（本次未动）**：`sql/extensions/dingtalk_oa/drivers/dingtalk.py`
  里推送的工单链接是 `f"{base}/sql/detail/{workflow.id}/"` —— 同一类前缀写错，
  属**钉钉 OA 扩展**（另一个功能线），不在本次范围内，单独记录、待独立处理。
