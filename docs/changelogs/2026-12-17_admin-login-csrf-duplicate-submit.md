# Django admin 登录页：重复提交导致 403「CSRF token from POST incorrect」（登录其实已成功）

> 日期：2026-12-17
> 类型：fix（用户管理入口的登录表单提交两次 → 第二次撞上 CSRF token 轮换 → 403 死胡同）
> 影响模块：`common/views.py`（新增 CSRF 失败处理视图）、`archery/settings.py`（`CSRF_FAILURE_VIEW`）
> 关联：无（与碎片回收系列无关）

---

## 1. 症状

点 Archery 左侧菜单的「**用户管理**」→ 新标签页打开 `/admin/sql/users/` →
跳到 Django admin 的登录页 `/admin/login/?next=/admin/sql/users/` →
输入账号密码点「Log in」→ **偶尔**弹出一个看不懂的页面：

```
禁止访问 (403)
CSRF验证失败，请求被中断。
Reason given for failure:
    CSRF token from POST incorrect.
```

用户反馈是「用户管理页面报错」。

**但登录其实已经成功了** —— 日志里能证明（见 §3）：第一个 POST 返回 302（登录成功），
1~2 秒后的第二个 POST 才返回 403。403 页面只是**盖在**成功结果前面，
用户看到的却是失败。

## 2. 复现路径

| 步骤 | 现象 |
|---|---|
| 1 | 点「用户管理」（`common/templates/base.html` 里是 `<a target="_blank" href="/admin/sql/users/">`） |
| 2 | 新标签页访问 `/admin/sql/users/` → Django admin 发现当前账号不是 `is_staff` → 302 到 `/admin/login/?next=/admin/sql/users/` |
| 3 | 在 Django admin 的原生登录表单里输入账号密码，点「Log in」 |
| 4 | **表单被提交了两次**（双击按钮 / 回车重复 / 慢网络下再点一次） |
| 5 | 第一次提交 → 登录成功（302）；第二次提交 → 403「CSRF token from POST incorrect.」 |

## 3. 证据（110 prod，只读）

### 3.1 用户那次（2026-12-17 09:01:56 ~ 09:02:00）

```
09:01:56  GET  /static/admin/js/theme.js                      304   referer=/admin/login/?next=/admin/sql/users/
09:01:59  POST /admin/login/?next=/admin/sql/users/           302   ← 登录成功
09:02:00  Forbidden (CSRF token from POST incorrect.): /admin/login/
09:02:00  POST /admin/login/?next=/admin/sql/users/           403   ← 同一表单的第二次提交
09:02:00  GET  /admin/sql/users/                             200   ← 目标页已经能正常打开
```

⇒ **同一个 URL、相隔 1 秒、两次 POST**：先 302 后 403；
⇒ 403 之后的 `GET /admin/sql/users/` 返回 200 ⇒ **admin session 已建立，登录是成功的**。

### 3.2 上一次（2026-12-15 16:42:11 ~ 16:42:13），形态完全一致

```
16:42:11  POST /admin/login/?next=/admin/ddl_gh_ost/ddlghosttask/83/change/  302
16:42:13  POST /admin/login/?next=/admin/ddl_gh_ost/ddlghosttask/83/change/  403
16:42:13  GET  /admin/ddl_gh_ost/ddlghosttask/83/change/                     200
```

### 3.3 统计（近 7 / 30 天）

| 指标 | 数值 |
|---|---|
| 近 7 天全站 403 总数 | 18 |
| 其中 CSRF 失败 | 4，**全部**是 `CSRF token from POST incorrect.`，**全部**在 `/admin/login/` |
| 近 30 天 CSRF 失败 | 8 次（Nov 20 / Nov 23 / Nov 30 / Dec 03 / Dec 09 / Dec 15 / Dec 17），**路径全部是 `/admin/login/`** |
| `POST /admin/login/` 成功（302）与失败（403） | **成对出现**（每个 next 目标各一次 302 + 一次 403） |
| `POST /authenticate/`（Archery 主站登录） | 183 次全部 200 ⇒ 主站登录链路正常 |

⇒ 这是**偶发**（依赖用户手速/网络），不是每次必现；
⇒ 但 30 天内至少发生了 4 次「成功被 403 盖住」，用户只会记住「报错了」。

## 4. 根因

### 4.1 Django 登录成功会轮换全站共享的 CSRF cookie

`django.contrib.auth.login()` 内部调用 `rotate_token(request)`：

```python
def rotate_token(request):
    request.META.update({
        "CSRF_COOKIE_USED": True,
        "CSRF_COOKIE": _get_new_csrf_token(),   # 新的 secret
    })
```

Archery 的主站登录（`common/auth.py`）和 Django admin 的登录都走这个函数，
而 `csrftoken` cookie 是**全站共享**的（`CSRF_COOKIE_PATH="/"`、`CSRF_USE_SESSIONS=False`）。

⇒ **admin 登录表单里的 token 与浏览器 cookie 里的 secret 必须一致**；
⇒ 登录成功后 cookie 被换掉 ⇒ **同一个表单再提交一次，必然对不上**。

Django 官方文档对同一现象的描述：
> "After logging in in another browser tab or hitting the back button after a login,
> you may need to reload the page with the form, because the token is rotated after a login."

### 4.2 为什么第二次提交会发生

Django admin 的登录表单（`admin/login.html`）只有一行提交按钮，**没有任何防重复提交**：

```html
<form action="{{ app_path }}" method="post" id="login-form">{% csrf_token %}
  ...
  <input type="submit" value="Log in">
```

用户点一下之后，如果响应稍慢（admin 登录会做一次密码哈希校验），
很容易再点一次 / 再按一次回车 ⇒ 表单提交两次 ⇒ 第二次必 403。

### 4.3 为什么 403 把成功结果盖住了

第二次提交返回的是 Django 的 CSRF 失败页（403），浏览器就停在这个页面上；
而第一次提交的 302 跳转（去 `/admin/sql/users/`）被第二次的 403 顶掉了。
⇒ 用户看到的是「报错了」，实际账号**已经登录进 admin**。

## 5. 修法

### 5.1 自定义 `CSRF_FAILURE_VIEW`，只接管 `/admin/login/` 这一条路径

`archery/settings.py`：

```python
CSRF_FAILURE_VIEW = "common.views.csrf_failure"
```

`common/views.py` 新增 `csrf_failure(request, reason="")`，三条分支：

| 分支 | 条件 | 动作 |
|---|---|---|
| **① 重复提交（本次修的主场景）** | 路径是 `/admin/login/` **且** `request.user` 已认证 **且** `is_staff` | **302 直接跳回 `next` 目标页** ⇒ 用户无感，看不到 403 |
| ② 真正的 token 过期 | 路径是 `/admin/login/`，但不满足① | **独立说明页** `errors/csrf_expired.html`：说明原因 + 「重新登录一次」按钮 |
| ③ 其它路径 | 非 `/admin/login/` | **沿用 Django 默认** `django.views.csrf.csrf_failure`（行为**完全不变**） |

分支①的判定依据是**硬事实**（admin session 已经建好 = 登录确实成功了），
不是推测；且只做**同源跳转**（`url_has_allowed_host_and_scheme` 校验 `next`），不给开放重定向。

分支②用**普通 Context 渲染**（`get_template(...).render(dict)`，不走 `RequestContext`），
所以**不触发上下文处理器** —— Archery 的 `global_info` 会去查 `Config` 表，
**错误页不该依赖数据库**。模板也是独立页面（不 `{% extends "base.html" %}`），
不覆盖 Django admin 的模板，避免 Django 升级漂移。

### 5.2 踩坑：134 dev 的 pytest 里渲染 RequestContext 会炸 MySQL 连接

分支②最初写成 `render(request, "errors/csrf_expired.html", ...)`，单测报：

```
MySQLdb.OperationalError: (2006, '')          <- MySQL server has gone away
django.db.transaction.TransactionManagementError: An error occurred in the current transaction
```

- 现象：**只有分支②挂**，其余 6 项全绿；
- 原因链：`render(request, …)` → `RequestContext` → 上下文处理器 `global_info`
  → `SysConfig().get()` → `Config.objects.filter(item=…).last()`
  → 该请求里 MySQL 连接已经断了 → 事务被标记为 broken →
  随后的 `SessionMiddleware` 保存 session 抛 `TransactionManagementError`；
- 为什么只有分支②：其它分支（① 的 302、③ 的 Django 默认页）**都不渲染 Archery 模板**
  —— Django 自己的 CSRF 失败页用的是 `template.render(context)`（**普通 Context，不带 request**），
  所以不跑上下文处理器，也就不碰 `Config` 表；
- 为什么实机没事：134 dev 的**线上进程**跑同样的请求完全正常
  （POST → 403 → 页面正常渲染出来），只有 pytest 事务环境下才复现；
- 修法：分支②改用普通 Context 渲染 → 不跑上下文处理器 → 不碰数据库 → 单测稳定。

⇒ **教训：任何错误页 / 兜底页都用普通 Context 渲染，别用 `render(request, …)`。**

### 5.3 考虑过但否决的方案

| 方案 | 否决理由 |
|---|---|
| 覆盖 `templates/admin/login.html`，加 JS 禁用提交按钮防重复提交 | 要复制 Django 自带模板，Django 升级会漂移；且只是**掩盖症状**——CSRF 失败本身无害化（分支①）才是正解 |
| 给 `/admin/login/` 加进 `CheckLoginMiddleware` 的 `IGNORE_URL` 白名单 | 该白名单只影响**匿名**用户（认证用户本来就放行），跟本次 403 无关；且会改变 Archery「所有页面统一走 `/login/`」的设计，不在本次范围 |
| 改 `CSRF_USE_SESSIONS=True`（把 token 放进 session） | 全局行为变更，风险远大于收益；且 session 模式下 `rotate_token` 同样会改 session 里的值，**解决不了问题** |
| 用 `@csrf_exempt` 放开 admin 登录 | 引入真实的 CSRF 漏洞，**绝对不做** |

## 6. 影响面与边界

- 只改 `/admin/login/` 的 CSRF 失败处理；**其它所有 CSRF 失败的行为一字未变**（走 Django 默认）；
- 不改任何登录逻辑、认证逻辑、session 逻辑；
- 不改数据模型，不动数据库；
- 不改 Django admin 的模板，不覆盖上游文件；
- 分支①的 302 目标来自请求里的 `next`，经同源校验后使用；
- 这次修复**不消除**「重复提交」本身（第二次 POST 仍会发出、仍会 CSRF 失败），
  只是把它的后果从「403 死胡同」变成「正常跳转」。

## 7. 附带发现（本次**不**处理）

110 prod 的 `/dbdata/archery_v114_c9236a0/.env` 第 2 行是 `DEBUG=True`
（`archery/settings.py` 里 `DEBUG = env("DEBUG")`）。

⇒ 生产环境开着 DEBUG ⇒ 任何报错页都会把 Django 的调试信息摊开
（本次这张 CSRF 失败页就带着整段 DEBUG Help 说明）。

这是**独立于本 bug 的生产配置问题**，改 `DEBUG=False` 属于生产配置变更
（会影响错误页 / 静态文件 / ALLOWED_HOSTS 等），需单独评估与授权，**本次不动**。

## 8. 验证

> 环境：134 dev（`172.20.2.134`，`/opt/archery/prod`）—— 唯一真跑场地。

### 8.1 单测

新增 `tests/test_admin_login_csrf_failure.py`（**7 项全绿**）：

| 用例 | 断言 |
|---|---|
| ★ 重复提交 | 第一次 302 成功；第二次（旧 token）**302 跳回 next**，不是 403 |
| ★ **A/B 对照** | 同一套流程换成 Django 默认 `CSRF_FAILURE_VIEW` ⇒ 第二次**确实是 403**（证明前一条不是假阳性） |
| ★ 修复后页面 | 响应里不含 `CSRF token from POST incorrect`、不含「禁止访问」 |
| ★ 开放重定向 | `next` 是 `http://evil.example.com/steal` ⇒ 不跳外部 |
| ★ token 真过期 | 403 + 说明页，含「登录表单已失效」+ 重新登录入口 |
| ★ 其它路径 | `/authenticate/` 的 CSRF 失败**仍是 Django 默认的 403**，不出现 admin 的提示页 |
| ★ 配置 | `settings.CSRF_FAILURE_VIEW == "common.views.csrf_failure"` |

### 8.2 134 dev 端到端（真实 HTTP + cookie jar，行为等同浏览器）

脚本：`scripts/_e2e_admin_login_duplicate_134.py` —— 打 134 dev 真实 gunicorn，
全程走 HTTP，cookie 由 cookie jar 自动维护（跟浏览器一样，登录成功后 cookie 被换掉）。

```
=== 1. Archery 主站登录（普通账号）===
GET  /login/                                -> 200
POST /authenticate/                         -> 200 {"status": 0, "msg": "ok"}
=== 2. 打开 Django admin 登录页 ===
GET  /admin/login/?next=/admin/sql/users/   -> 200
     表单 token      前 16 = HsfptK5IF9lF14RS
     cookie csrftoken 前 16 = GFvHzTICHs9bdKKb
=== 3. 第一次提交（登录 admin）===
POST #1 -> 302（跟随后是目标页 200）
     cookie csrftoken 前 16 = YMECeNDyHbSsJzTD   -> 已轮换
=== 4. 第二次提交（同一个旧 token，= 线上现场）===
POST #2 -> 200        <- 修复前这里是 403
     响应里含 'CSRF token from POST incorrect' -> False
=== 5. 目标页能否打开 ===
GET  /admin/sql/users/ -> 200
=== 6. 分支②：token 真过期（非 staff 会话）===
POST (坏 token) -> 403
     含 '登录表单已失效'   -> True
     含 '重新登录一次'     -> True
     含 Django 的 CSRF 失败页 -> False
```

**A/B 对照（同一脚本，重启 gunicorn 之前的旧代码）**：

```
=== 4. 第二次提交（同一个旧 token，= 线上现场）===
POST #2 -> 403
     响应里含 'CSRF token from POST incorrect' -> True      <- 线上那条一模一样
```

⇒ 同一个脚本、同一段代码，**改前 403 / 改后 200**，因果链闭合。

（脚本跑完自动删除两个临时账号；134 dev 的 gunicorn / qcluster 已重启加载新 settings。）

### 8.3 全仓回归

134 dev，`pytest tests/ --reuse-db`：

```
963 collected
954 passed, 7 failed, 2 skipped
```

- **7 failed** 全部是既有钉钉 OA 那批（`tests/test_dingtalk_oa_integration.py` × 2、
  `tests/test_dingtalk_person_notifier.py` × 5），
  与本次改动前的**基线失败集合完全一致**（改动前是 947 passed / 7 failed / 2 skipped），
  不是本次引入；
- **2 skipped** 是两条 `node --check` 用例（134 dev 上没有 node）；
- 本次新增 **7 项**（`tests/test_admin_login_csrf_failure.py`），全部通过；
  比基线多出的 7 个 passed 正好就是这 7 项。

## 9. 110 prod 上线记录

> 授权：产品负责人**当轮**在对话里明确指示「发布到 110 prod」。
> 目标：`/dbdata/archery_v114_c9236a0`（v1.14.0 + 6 MR patch，Django 4.2.30 / Python 3.9.10 / MySQL 5.7.44）。
> 服务：`archery-v114-gunicorn.service`（9123）/ `archery-v114-qcluster.service`。
> 发布时刻：**2026-12-17 09:35:32**（服务重启时间）。

### 9.1 ⚠️ prod 的 `archery/settings.py` 与仓库不一致 —— 不能整文件覆盖

发布前体检发现：

| | md5 | 说明 |
|---|---|---|
| prod `archery/settings.py` | `a3da77ffaa3ccc514fd9eced30b75c1a` | **比仓库旧** |
| 仓库 HEAD `archery/settings.py` | `e693be7b11c5555ffa6e98dda7d5951b` | 多了 RaccoonX 那批配置 |

diff 出来 prod **没有**这些（仓库有、prod 没有）：

- `common.utils.global_info` 之后的 `sql.extensions.sql_inspect.context_processors.sql_inspect_info`
  （上下文处理器）；
- `CUSTOM_SQL_INSPECT_ENABLED` / `RACCOONX_API_URL` / `RACCOONX_API_KEY` /
  `CUSTOM_SQL_INSPECT_*` / `CUSTOM_SQL_INSPECT_RX_ADMIN_*` 等**约 100 行** RaccoonX 配置块。

⇒ **整文件覆盖会把「未发布功能」的配置和上下文处理器塞进 prod**（菜单会冒出来、
INSTALLED_APPS 会变），**属于超出本次修复范围的 prod 行为变更**。

⇒ **改法：外科式定点插入**，只在
`CSRF_TRUSTED_ORIGINS = env("CSRF_TRUSTED_ORIGINS")` 之后加 4 行，其它一个字节不动：

```
before md5 = a3da77ffaa3ccc514fd9eced30b75c1a   (26844 字节, 纯 LF)
after  md5 = 294b3f8b420067f3a56ba698af026ac5   (27100 字节, +256)
锚点出现次数 = 1  (唯一, 才允许插入)
复核: CUSTOM_SQL_INSPECT_ENABLED 仍缺席 -> True
      sql_inspect.context_processors 仍缺席 -> True
```

### 9.2 备份锚点

`/dbdata/archery_v114_c9236a0/_bak_admin_csrf_20261217/`

| 文件 | md5 | 说明 |
|---|---|---|
| `archery/settings.py` | `a3da77ffaa3ccc514fd9eced30b75c1a` | 定点插入前的原版 |
| `common_views.py` | `9c21fd9a0b86265d37e84b93686703c3` | 覆盖前的原版 `common/views.py` |

回滚 = 拷回原位 + 删掉新模板 + **重启两个服务**。

### 9.3 推送与校验（3 个文件）

| 文件 | 发布前线上 md5 | 发布后线上 md5（= 本地） |
|---|---|---|
| `common/views.py` | `9c21fd9a0b86265d37e84b93686703c3` | `26b17e9b37c1bd7ff6dc4ca9bc1ea5c5` |
| `common/templates/errors/csrf_expired.html` | **不存在（新增文件）** | `45f813587b05dab87464a4ced132c175` |
| `archery/settings.py` | `a3da77ffaa3ccc514fd9eced30b75c1a` | `294b3f8b420067f3a56ba698af026ac5` |

- scp 推送后**双向 md5 全部 MATCH**，发布完成后再复核一次仍一致；
- 属主 `archery:archery`；权限沿用原文件（`common/views.py` 666、`archery/settings.py` 644、
  新模板 666，与同目录 `errors/*.html` 一致）。

### 9.4 重启前静态检查（零写库）

```
py_compile common/views.py                     -> OK
py_compile archery/settings.py                 -> OK
settings.CSRF_FAILURE_VIEW                      -> common.views.csrf_failure
common.views.csrf_failure                       -> 签名 (request, reason='')
errors/csrf_expired.html 渲染                    -> 1826 字节, 含'登录表单已失效' + 重新登录链接
resolve('/admin/login/')                        -> login
resolve('/admin/sql/users/')                    -> changelist_view
resolve('/gh_ost/rebuild/select/')              -> rebuild_select_page
```

### 9.5 重启

- `archery-v114-gunicorn` + `archery-v114-qcluster` 于 **09:35:32** 一并重启 → 两个都 active；
- journal（自 09:35:32 起）：gunicorn **0 条** traceback / internal server error；
  qcluster 同样 **0 条**；
- **改了 `settings.py` 必须重启**（生产模式 gunicorn 不热加载 settings）——
  134 dev 第一次 E2E 就是因为没重启仍打出 403，重启后才转绿，这条已写在 §9.7。

### 9.6 发布后功能验证（**零净写入**）

手法：整个验证包在 `transaction.atomic()` 里，结束时 `transaction.set_rollback(True)`
⇒ 期间产生的所有写（`django_session` 行、`last_login` 更新等）**全部回滚**。

```
staff 账号 = archery | plain 账号 = hc
staff.last_login (验证前) = 2026-12-17 09:01:59.696225

=== ① 已认证且 is_staff + 旧 token -> 应 302 跳回 next ===
  status = 302 (修复前是 403)
  Location = /admin/sql/users/
  含 'CSRF token from POST incorrect' -> False
=== ① 的 A/B 对照: Django 默认 CSRF_FAILURE_VIEW ===
  status = 403 (对照组: Django 默认下确实是 403)
  含 'CSRF token from POST incorrect' -> True
=== ② 非 staff + 旧 token -> 应 403 + 本站说明页 ===
  status = 403
  含 '登录表单已失效'   -> True
  含 '重新登录一次'     -> True
  含 Django 的 CSRF 失败页 -> False
=== ③ 其它路径 + 旧 token -> 应仍是 Django 默认 403 ===
  status = 403
  含本站说明页 -> False (应为 False)
  含 Django 的 CSRF 失败页 -> True
=== 已标记回滚 ===
staff.last_login (验证后) = 2026-12-17 09:01:59.696225
未变 -> True
```

⇒ 三条分支行为全对；**净写入 = 0**（`last_login` 验证前后逐秒一致）。

### 9.7 ★ 一条决定性旁证：登录确实成功了

`archery` 账号（用户在 Django admin 登录页里用的就是它）的 `last_login` =
**`2026-12-17 09:01:59.696225`** ——

这正是 §3.1 里**第一次 POST（302 登录成功）的那一毫秒**。

⇒ 「用户管理报错」的真相闭环：**登录成功了（`last_login` 被更新到 09:01:59.696225），
1 秒后的第二次提交撞上 `rotate_token()` 才 403**；
⇒ 403 页面把成功结果盖住，用户只看到「报错了」。

### 9.8 公网复测

`prodarchery.ahggwl.com:9123`：

```
/                        -> 302
/login/                  -> 200
/admin/login/            -> 302
/admin/sql/users/        -> 302
/gh_ost/rebuild/select/  -> 302
```

无 404 / 500。

### 9.9 未做的事（按红线）

- **未改 prod 的 `DEBUG=True`**（见 §7，那是独立的生产配置问题，需单独授权）；
- 未在 prod 制造任何业务数据：未创建/删除用户、未触发工单、未改实例；
  功能验证的写操作全部在事务里回滚了；
- 未触发任何审计写入，未改任何已有任务 / 工单数据。

## 10. 遗留

- **prod 的 `archery/settings.py` 落后于仓库**（缺 RaccoonX 那批配置 + `sql_inspect`
  上下文处理器）—— 以后每次要往 prod 同步 settings 都得**定点插入**，
  不能整文件覆盖。这条已记在 §9.1；
- prod 的 `DEBUG=True` 仍未处理（§7）；
- 分支②的说明页是独立模板，样式与 Archery 主站不完全一致（有意为之：不依赖
  `base.html` ⇒ 不依赖数据库）；
