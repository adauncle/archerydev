# 碎片回收：进度页改为新标签页打开 + 任务列表补回收任务进度入口

> 日期：2026-12-15
> 类型：feat（交互优化）+ fix（任务列表回收任务无进度入口 / 进度页目标表名重复）
> 影响模块：
> - `sql/extensions/ddl_gh_ost/templates/ddl_gh_ost/rebuild_select.html`（碎片回收选表页）
> - `sql/extensions/ddl_gh_ost/templates/ddl_gh_ost/progress_rebuild.html`（碎片回收进度页）
> - `sql/extensions/ddl_gh_ost/templates/ddl_gh_ost/progress_rebuild_pending.html`（**新增**：进度页占位页）
> - `sql/extensions/ddl_gh_ost/templates/ddl_gh_ost/task_list.html`（gh-ost 任务管理列表页）
> - `sql/extensions/ddl_gh_ost/views.py`（新增 `rebuild_progress_pending` / `rebuild_pending_status` 两个视图）
> - `sql/extensions/ddl_gh_ost/urls.py`（新增 2 条路由）
> - `tests/test_gh_ost_rebuild_progress_new_tab.py`（**新增**：19 项单测）
> 关联：`docs/changelogs/2026-08-25_gh-ost-rebuild-select-page.md`（选表页）、
> `docs/changelogs/2026-08-12_gh-ost-task-list-page.md`（任务列表页）

---

## 1. 症状

碎片回收页（`/gh_ost/rebuild/select/`）的用法是：**选 instance → 看 top 碎片表 → 勾表 → 点「开始回收」**。

点完「开始回收」后：

1. **当前页整个跳走**，落到 `/gh_ost/rebuild/progress/<task_id>/`。
   选表页的 instance / 筛选条件 / 勾选状态全部丢失，看完进度想再回收第二张表，
   得从头再选一遍 instance、拉一遍表。
2. **一次只能看一个 task 的进度**：勾 N 张表就建 N 个 task，但页面只跳第一个成功的，
   其余 N−1 个 task 没有任何入口（列表页也看不到，见 §2.3）。
3. 进度页唯一的出口是「查看 admin 详情」→ 跳 **Django admin 登录页**
   → 生产上报 `403 CSRF验证失败 / CSRF token from POST incorrect`，
   DBA 卡在登录页，进不去也退不回。
4. 顺带发现：进度页标题与正文里的目标表显示成 `archery.e2e_rebuild_t1.e2e_rebuild_t1`
   —— **库名表名重复了一遍**（见 §2.5）。

## 2. 根因

### 2.1 选表页用整页跳转

`rebuild_select.html` 提交完直接：

```js
window.location.href = '/gh_ost/rebuild/progress/' + firstOk.task_id + '/';
```

页面被替换掉，没有任何"留下原页"的可能。

### 2.2 新开标签页不能照抄 `window.open`

浏览器只允许**在用户手势的同步上下文**里 `window.open`；提交是异步 `fetch`，
等 fetch 回来再 `window.open` 会被**弹窗拦截器**拦掉（表现为"点了没反应"）。
⇒ 必须**先同步开一个标签页占位**，拿到 `task_id` 之后再把它的 `location` 改到进度页。

### 2.3 任务列表里回收任务没有进度入口

`task_list.html` 的操作列整块包在 `{% if t.workflow %}` 里，
而**碎片回收 task 的 `workflow` 是 NULL**（DBA 手动触发，不挂工单）：

```html
{% if t.workflow %}
  <a href="{% if t.task_type == 'rebuild' %}/gh_ost/rebuild/progress/{{ t.id }}/{% else %}...{% endif %}">查看进度</a>
  ...
{% else %}
  <span>—</span>
{% endif %}
```

模板里**已经写好了 rebuild 分支**，但它永远走不到 ⇒ 回收任务在列表里操作列全是「—」。
⇒ DBA 触发完只能靠浏览器历史找回进度 URL，或者去 admin 找（而 admin 登录还 403）。

### 2.4 进度页的出口只有 Django admin

`progress_rebuild.html` 的按钮只有「查看 admin 详情」→ `/admin/ddl_gh_ost/ddlghosttask/<id>/change/`。
Django admin 是**另一套登录**（不是 Archery 登录态），没登 admin 就会跳 admin 登录页。

### 2.5 进度页目标表名重复

模板写的是：

```html
{{ task.target_table|default:task.db_name|stringformat:"s"|add:"."|add:task.table_name }}
```

rebuild 场景 `target_table` 本来就是 `db.table`，`default` 过滤器**不生效**，
于是渲染成 `db.table` + `.` + `table` → `db.table.table`。

### 2.6 占位窗拿不到句柄（`window.open` 返回值不可靠）

设计上是"先 `window.open('', '_blank')` 开空白窗，提交完再 `w.location = url`"。
但 134 dev 内置浏览器（Electron FilePanel 宿主）实测：

- `window.open()` 的**返回值是 `null`** —— 标签页被宿主开出来了，但**页面拿不到那个窗口的句柄**，
  事后改它的 `location` 改不动；
- 就算能拿到句柄，**`about:blank` 不继承 opener 源**，给它赋 `location` 抛跨域 `SecurityError`。

⇒ 「开空白窗 + 事后改 location」这条路在部分宿主里**根本走不通**，
方案必须改成**不依赖 `window.open` 返回值**。

## 3. 修法

### 3.1 进度页新标签页打开，当前页不跳转

`rebuild_select.html`：

| 步骤 | 动作 |
|---|---|
| 点「开始回收」 | 同步 `window.open('/gh_ost/rebuild/progress/pending/', '_blank')` 开**同源服务端占位页** |
| 提交中 | 串行 POST `/gh_ost/rebuild/start/`（行为不变） |
| 拿到 task_id | Chrome 快路径：改指占位页到进度页；**所有宿主通用路径**：占位页自己轮询到 task 后 `location.replace` 跳进度页 |
| 全失败 | 关掉占位页，当前页提示失败 |

关键点：**占位页是服务端页面，自己轮询 `/gh_ost/rebuild/pending_status/` 找到刚建的 task 后自己跳**，
所以完全不看 `window.open` 的返回值 ⇒ 在 Electron 这种返回 `null` 的宿主里照样跑通。

- 当前页**不跳转**，instance / 筛选 / 勾选状态全保留；
- 提交成功后**成功的表自动取消勾选**（防重复触发），**失败的保留勾选**（方便重试）；
- 无论占位页有没有跳过去，当前页都给一个**可点的进度页链接**兜底，不静默失败。

### 3.2 当前页加「本次提交结果」面板

列出每张表的结果：✓ 表名 / task # / 「查看进度 ↗」（新标签页），✗ 表名 / 失败原因，
外加一个「查看全部碎片回收任务 →」指向 `/gh_ost/admin_list/?task_type=rebuild`。
⇒ 一次勾 N 张表，**每个 task 都有独立进度入口**，不用回列表页找。

### 3.3 进度页的出口改成平台自己的任务列表

`progress_rebuild.html` 操作栏：

- **「查看碎片回收任务列表」→ `/gh_ost/admin_list/?task_type=rebuild`**（主按钮）
  —— 用 Archery 登录就能看，不需要 Django admin 登录，不再有 403 死路；
- 「查看 admin 详情」保留，**降级为次要按钮 + `target="_blank"`**（有 admin 权限的人用）。

### 3.4 任务列表补回收任务的进度入口

`task_list.html` 操作列改成三分支：`rebuild` → 出「查看进度」按钮（走 rebuild 进度页，新标签页）；
`ghost` → 原样（view + cancel / retry / rollback）；都不是 → 「—」。
⇒ 回收任务在列表里也能一键开进度（新标签页）。

### 3.5 进度页目标表名去重

`progress_rebuild.html`（标题 + 正文「目标表」）改成显式分支：

```html
{% if task.target_table %}{{ task.target_table }}{% else %}{{ task.db_name }}.{{ task.table_name }}{% endif %}
```

⇒ rebuild 场景显示 `db.table`（一遍），老数据没 `target_table` 时用 `db_name.table_name` 兜底。

### 3.6 新增两个视图 + 路由

| 路由 | 视图 | 作用 |
|---|---|---|
| `GET /gh_ost/rebuild/progress/pending/` | `rebuild_progress_pending` | 渲染占位页，带 `since`（渲染时刻 − 10s） |
| `GET /gh_ost/rebuild/pending_status/?since=<ISO>` | `rebuild_pending_status` | 找 `task_type="rebuild"` 且 `created_at >= since` 的 task（优先 `created_by == 当前用户`，取 `-id` 最新），返回 `{ok, pending, task_id, status, target_table}` |

两个视图都带 `ddl_gh_ost.view_ddlghosttask_rebuild` 权限守卫（未授权返 403 JSON，不 raise）。

## 4. 验证

> 环境：134 dev（`172.20.2.134`，`/opt/archery/prod`，9003）—— 唯一真跑场地。
> gh-ost 二进制 `/usr/local/bin/gh-ost` 已在位，`CUSTOM_GH_OST_REBUILD_ENABLED=True`。
> 测试表 `archery.e2e_rebuild_t1`（3000 行插 / 删 2400 / 剩 600 行，碎片率 99.8%）为本次专用。

### 4.1 单测

新增 `tests/test_gh_ost_rebuild_progress_new_tab.py`，**19 项全绿**，覆盖：

- 选表页**不再有** `window.location.href = '/gh_ost/rebuild/progress/`；
- 选表页用 `window.open('/gh_ost/rebuild/progress/pending/', '_blank')` 开**同源占位页**，
  且 `openProgressPlaceholder()` 在点击处理器里**同步**调用（排在 `fetch(` 之前）；
- 选表页有结果面板容器 + 每 task 一条 `target="_blank"` 进度链接 + 平台任务列表入口；
- 进度页主出口是平台任务列表（带 `target="_blank"`），admin 链接保留但降级 + `target="_blank"`；
- 任务列表模板 rebuild 分支渲染出 rebuild 进度链接（且在 workflow 判断之外）；
- 占位页视图能渲染 + 带轮询脚本；`pending_status` 三种情形（无 task / 找到 / 太老的 task 不认领）
  及未登录 302；
- `pending_status` 传 **aware** `since` 不炸（`USE_TZ=False` 归一化）；
- 进度页目标表名**不重复**，且无 `target_table` 时兜底正常。

### 4.2 134 dev 端到端（真实浏览器 + 真实登录态 + 零桩）

浏览器实测走的是**真实页面 + 真实接口 + 真实 gh-ost**（没有任何 fetch 桩）：

| 步骤 | 实测结果 |
|---|---|
| 打开碎片回收选表页 | 落在 `/gh_ost/rebuild/select/`，Archery 导航齐全（登录态有效） |
| 选 instance「archery (172.20.2.134:3306)」 | 真实请求 `/gh_ost/rebuild/list/?instance_id=1` → 200 张表，`e2e_rebuild_t1` 碎片率 **99.8%** 可勾选 |
| 勾选该表 → 点「开始回收」 | confirm 弹窗「即将触发 1 张表的 gh-ost rebuild，确认？」→ 确认 |
| **新标签页** | 开出 tab → `/gh_ost/rebuild/progress/pending/` → **自动 `location.replace` 到 `/gh_ost/rebuild/progress/145/`**，标题「碎片回收进度 · archery.e2e_rebuild_t1」 |
| **当前页** | URL 仍是 `/gh_ost/rebuild/select/`（**没有跳转**），出现「本次提交结果」面板：✓ `archery.e2e_rebuild_t1` → task #144 / #145 + 「查看进度 ↗」+「查看全部碎片回收任务 →」 |
| 真实 gh-ost | task **#144 / #145 均 `status=success`**；进度页显示「100%」「成功」「迁移完成（cut-over 成功）」 |
| 任务列表页 | `/gh_ost/admin_list/?task_type=rebuild` 共 49 条回收任务，首行 #145/#144；操作列渲染出 `<a href="/gh_ost/rebuild/progress/145/" target="_blank" title="查看进度">`（**改前该列全是「—」**） |
| 进度页出口 | 主按钮 `<a class="btn btn-primary" href="/gh_ost/admin_list/?task_type=rebuild" target="_blank">查看碎片回收任务列表</a>`；admin 详情降级为 `btn-default` + `target="_blank"` |
| 表名去重 | 改后标题 `碎片回收进度 · archery.e2e_rebuild_t1`（改前是 `archery.e2e_rebuild_t1.e2e_rebuild_t1`） |

### 4.3 全仓回归

`pytest tests/ --reuse-db`：**888 收集 / 881 passed / 7 failed**。

失败的 7 项全部是**改动前就存在**的钉钉 OA 夹具问题，失败集合与基线完全一致：
`tests/test_dingtalk_person_notifier.py` 5 项（`ext_group_dingtalk_auditor` 外键 1452
`resource_group_id=25` 不存在）+ `tests/test_dingtalk_oa_integration.py` 2 项
（`external_id` 断言 + `select_related` 字段名 `workflow` 不存在）。
⇒ 本次改动**零回归**，新增 19 项全绿。

## 5. 踩坑

1. **新标签页 ≠ `window.open` 直接调** —— 异步回调里 `window.open` 会被弹窗拦截器吞掉，
   必须**先在点击处理器里同步开页**，再处理 task_id。
2. **`task_list.html` 里 rebuild 分支是死代码** —— 模板写了 `task_type == 'rebuild'` 的分支，
   但外层 `{% if t.workflow %}` 把它挡住了（回收 task 的 workflow 是 NULL）。
   写分支时要确认**外层守卫**放不放得它进来。
3. **Django admin 是另一套登录** —— 平台页面里给 DBA 的出口不要只指向 `/admin/...`，
   admin 登录页本身还可能因 CSRF 直接 403；平台自己的任务列表才是可靠出口。
4. **生产上 admin 登录 403 CSRF 的机理**：Django 登录会轮换 CSRF token，
   若 admin 登录页在轮换前渲染、提交时 cookie 已是新值，就会
   `CSRF token from POST incorrect` —— 所以这条链路不能作为 DBA 的必经路径。
5. **`window.open` 在 Electron 内置浏览器返回 `null`** —— 标签页被宿主开出来了，
   但页面拿不到窗口句柄，事后改 `location` 改不动。
   ⇒ **不要把「开窗 + 事后改 location」当唯一路径**，占位页必须能自己找到 task 并跳过去。
6. **`about:blank` 占位窗不继承 opener 源** —— 给 `w.location` 赋值抛跨域 `SecurityError`。
   ⇒ 占位页必须是**同源的、服务端渲染的页面**。
7. **生产模式 gunicorn 不热加载 URLConf / 模板** —— 改了 `urls.py` 或模板必须
   `systemctl restart archery-prod-gunicorn`。本次实测：pending 路由不重启就是 404
   （`Page not found at /gh_ost/rebuild/progress/pending/`），重启后正常。
8. **`USE_TZ=False` 时 MySQL 拒收 aware datetime** —— 视图里 `timezone.make_aware()`
   造出的 aware 时间查 MySQL 报 `ValueError: MySQL backend does not support
   timezone-aware datetimes when USE_TZ is False`。
   ⇒ 必须按 `settings.USE_TZ` 分支归一化（False 时 `make_naive`）。
9. **登录态可以自己造，不用手填密码** —— `Client().force_login(user)` 会往**真 session 后端**
   写一条 session，把 sessionid 写进同源静态页，浏览器访问该静态页即带登录态；
   配合 Django 对任意 GET 响应下发的 masked `csrftoken` cookie，页面 JS 读它当
   `X-CSRFToken` 提交就能真过 CSRF ⇒ 全程可做**零桩真链路** E2E。
10. **占位页认领 task 的口径** —— `created_at >= 渲染时刻 − 10s` 且优先 `created_by == 当前用户`，
    取 `-id` 最新 ⇒ 不会把「上一次触发」的旧 task 当成本次。

## 6. 110 prod 上线记录

> 授权：产品负责人当轮明确同意「发布到 110 prod」。
> 目标：`/dbdata/archery_v114_c9236a0`（v1.14.0 + 6 MR patch，Django 4.2.30，MySQL 5.7.44）。
> 服务：`archery-v114-gunicorn.service`（9123）/ `archery-v114-qcluster.service`。

### 6.1 发布前体检（避免覆盖线上独有改动）

线上 5 个待覆盖文件的 md5 与**改动前基线 `3d2956b` 逐字节一致**：

| 文件 | 线上 md5 = 基线 md5 |
|---|---|
| `views.py` | `849a6e58558e5fbd2653099d4e32da1e` ✅ |
| `urls.py` | `e42ca7074b36be6d4dd331e99cc5acbd` ✅ |
| `rebuild_select.html` | `1051fca8bf5bee536560808059c12f19` ✅ |
| `progress_rebuild.html` | `34b001345074220bedf234b4e8745d98` ✅ |
| `task_list.html` | `f8d7c5aaa3f3d31845ebfd45c634701a` ✅ |
| `progress_rebuild_pending.html` | 线上不存在（新文件）✅ |

⇒ **整文件覆盖完全等价于只落本次改动**，线上没有独有改动被覆盖。

### 6.2 备份锚点

`/dbdata/archery_v114_c9236a0/_bak_gh_ost_rebuild_newtab_20261215/`
（保留 5 个被替换文件的原件，md5 与上表一致；回滚 = 把这 5 个文件拷回原位 + 重启 gunicorn）。

### 6.3 推送与校验

6 个文件（5 覆盖 + 1 新增）scp 推送，**双向 md5 全部 MATCH**；
属主还原 `archery:archery`，权限按各文件原值还原
（`views.py` 644 / `urls.py` 664 / `rebuild_select.html` 664 / `progress_rebuild.html` 666 /
`task_list.html` 666 / 新模板 664）；
`py_compile` 通过。

### 6.4 重启前只读干跑（零写库）

| 检查 | 结果 |
|---|---|
| 环境 | Django 4.2.30 / `USE_TZ=False` / `CUSTOM_GH_OST_ENABLED=True` / `CUSTOM_GH_OST_REBUILD_ENABLED=True` |
| 路由解析 | 6 条全对；`/gh_ost/rebuild/progress/123/` → `rebuild_progress_page`（**未被 `pending` 遮蔽**） |
| 模板渲染 | 4 个模板全 OK（含新模板 `progress_rebuild_pending.html`） |
| 断言 | 14 项全 PASS（选表页 6 / 进度页 4 / 占位页 3 / 任务列表 1） |
| `pending_status` | naive / aware / 无 `since` 三种入参**均 HTTP 200**（aware 不炸，`USE_TZ=False` 的坑在 4.2 上同样成立） |
| 写库 | **0 次 INSERT/UPDATE/DELETE**（全程只做 SELECT 与渲染） |

### 6.5 重启与发布后核验

- `archery-v114-gunicorn` **18:05:30** 重启 → active（Main PID 7728）
- `archery-v114-qcluster` **18:05:46** 重启 → active（Main PID 9275）
  —— 一并重启的原因：`services/poller.py` 在运行时**懒加载** `ddl_gh_ost.views`，
  两个进程必须跑同一份代码，避免新旧版本混用
- 两个服务 journal（近 10 分钟）**0 报错**
- 发布后 6 个文件 md5 仍**全部匹配**
- 内网 `127.0.0.1:9123` 与公网 `prodarchery.ahggwl.com:9123` 的
  `pending` / `pending_status` / `select` / `admin_list` **全部 302（而非 404）** ⇒ 新路由已在运行进程生效
- 顺带：重启回收了 2 个 `[gh-ost] <defunct>` 僵尸进程（父进程是 gunicorn worker）

### 6.6 未做的事（按红线）

- 110 prod **不真跑 rebuild**（110 只 dry-run 留证据），真实业务库不碰；
- 未触发任何工单 / 审计 / 业务表写入。
