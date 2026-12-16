# 碎片回收选表页：不种 csrftoken cookie，新会话提交直接 403

> 日期：2026-12-16
> 类型：fix（选表页的提交路径依赖一个本页从不种下的 cookie）
> 影响模块：`sql/extensions/ddl_gh_ost/views.py`（`rebuild_select_page`）
> 关联：`docs/changelogs/2026-12-16_gh-ost-rebuild-batch-progress.md`（批次进度页 E2E 时撞出来的）

---

## 1. 症状

选表页 `/gh_ost/rebuild/select/` 上点「开始回收」，**两张表全部提交失败**，
弹窗只显示：

```
✗ archery.e2e_rebuild_t2 → 网络错误: Unexpected token '<', "<!DOCTYPE "... is not valid JSON
✗ archery.e2e_rebuild_t1 → 网络错误: Unexpected token '<', "<!DOCTYPE "... is not valid JSON
```

服务端日志：

```
POST /gh_ost/rebuild/start/ HTTP/1.1" 403
Forbidden (CSRF cookie not set.): /gh_ost/rebuild/start/
```

前端把 Django 的 403 HTML 页面当 JSON 解析 → 报「网络错误」，**完全看不出是 CSRF 问题**。

## 2. 根因

选表页的 JS 用 cookie 里的 CSRF token 提交：

```javascript
var CSRF = getCookie('csrftoken') || '';
headers: { 'Content-Type': 'application/json', 'X-CSRFToken': CSRF },
```

但**选表页自己从不种 `csrftoken` cookie**：

- `sql/extensions/ddl_gh_ost/templates/ddl_gh_ost/rebuild_select.html` —— 无 `{% csrf_token %}`；
- `templates/base.html` —— 无 `{% csrf_token %}`（全仓 16 个带 `csrf_token` 的模板里没有 base）；
- 实测响应头：

  ```
  GET /gh_ost/rebuild/select/  -> 200
    Set-Cookie: sessionid=...; HttpOnly          <- 只有 sessionid
  GET /login/                   -> 200
    Set-Cookie: csrftoken=2supBG06kcBCilN0...; Max-Age=31449600   <- 登录页才有
  ```

Django 只在模板渲染了 `{% csrf_token %}`（即调用了 `get_token()`）时才会种下 cookie。
线上平时不出事，是因为用户几乎都从**登录页**或**SQL 审核页**进过站点 —— 那些页面带
`{% csrf_token %}`，顺手把 cookie 种下了。

⇒ 只要满足下列任一条件，就必然 403：

- 新会话 / 清过 cookie 的浏览器；
- 直接收藏 / 书签 `/gh_ost/rebuild/select/`（不走登录页）；
- 从别的入口进来且此前没碰过带 csrf 表单的页面。

## 3. 判据与动作

| 场景 | 修前 | 修后 |
|---|---|---|
| 老会话（碰巧有 csrftoken） | 能提交 | 能提交（不变） |
| 新会话 / 清过 cookie | **403，弹窗报「网络错误」** | 选表页自己种 cookie → 正常提交 |

动作：给 `rebuild_select_page` 加 `@ensure_csrf_cookie` —— 让页面自己种 cookie，
不再靠「用户碰巧访问过别的页面」。

**不改前端**：JS 读 cookie 的方式是对的（Django 官方推荐），问题在 cookie 没人种。

## 4. 修法

```python
from django.views.decorators.csrf import ensure_csrf_cookie

@ensure_csrf_cookie      # <- 本页自己种 csrftoken
@login_required
@require_GET
def rebuild_select_page(request):
    ...
```

放在 `@login_required` **外层** ⇒ 即便未登录被重定向到登录页，也会把 cookie 种下
（登录页本来就有，顺带无害）。

## 5. 验证

新增 `tests/test_gh_ost_rebuild_select_csrf.py`（3 项）：

- A. GET 选表页 → 响应带 `csrftoken` cookie；
- B. 用这个 cookie 当 `X-CSRFToken` 提交 `rebuild/start/` → **不再**是 403；
- C. 反向对照：没有 cookie 时确实被 CSRF 拦成 403（证明 B 不是假阳性）。

134 dev 真浏览器验证：新会话（只带 sessionid、无 csrftoken）打开选表页，
响应头出现 `Set-Cookie: csrftoken=...`；随后勾 2 张表提交 →
`POST /gh_ost/rebuild/start/` 两次都返回 **200**，两个 task 正常创建。

## 6. 影响面与边界

- 只影响碎片回收**选表页**这一个视图的响应（多下发一个 cookie）；
- 不改任何提交逻辑、不改数据模型、不改 gh-ost 执行；
- 顺带把「前端把 Django 的 403 HTML 当 JSON 解析」这个误导性报错的暴露面缩小了
  （真正出别的错时仍会看到「网络错误」，**这一条本次没动**，见 §7）。

## 7. 遗留

- 前端 `fetch` 的错误处理仍然是「JSON 解析失败 → 网络错误」，服务端返 403/500 时
  用户看不到真实原因。建议后续把 `rebuild/start/` 的错误响应统一成 JSON
  （Django 的 CSRF 失败默认返 HTML 403）—— **本次未做**，不在这次修复范围内。
