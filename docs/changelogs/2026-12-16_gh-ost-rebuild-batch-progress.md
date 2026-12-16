# 碎片回收：批量提交后新标签页只跟踪一个 task，看不到整批进度

> 日期：2026-12-16
> 类型：fix（批量提交场景的展示误导 —— 页面上写「完成」，实际还有 task 在跑）
> 影响模块：`sql/extensions/ddl_gh_ost/`（碎片回收进度页 / 选表页 / 任务管理页）
> 关联：`docs/changelogs/2026-12-15_gh-ost-rebuild-progress-new-tab.md`（昨天做的「新标签页打开进度页」—— 本次修的是它的批量场景）

---

## 1. 症状

DBA 一次勾 10 张表触发碎片回收，提交结果弹窗写「**提交完成: 成功 10 张，失败 0 张**」，
新标签页跳到 `/gh_ost/rebuild/progress/104/`，页面显示 **100% / 成功 / 迁移完成（cut-over 成功）**。

但这批任务**并没有全部结束**。

110 prod 只读核对（`DdlGhostTask`，零写库）—— 这一批共 **10 个 task**，
全部在 `2026-12-16 14:53:34~35` 创建：

| task | 目标表 | 状态 | 进度 |
|---|---|---|---|
| #104 | hly_etc_agency.agency_rule_operate | success | 221/221 |
| #105 | hly_accesscard.accesscard_orgaccount | success | 51452/51452 |
| #106 | hly_accesscard.accesscard_vehicleinfo | success | 813969/813969 |
| #107 | hly_etc_agency.agency_config_param | success | 904/904 |
| #108 | hly_accesscard.accesscard_cardfeeconfig | success | 46942/46942 |
| #109 | hly_accesscard.accesscard_vehicle_cardreview_relation | success | 325496/325496 |
| #110 | hly_usercenter.usercenter_activity_overview_log | success | 240662/240662 |
| #111 | hly_etc_agency.agency_rule_range_operate | success | 76/76 |
| **#112** | **hly_whitebar.billing_vehicle_info** | **running / copying** | **8153000/9541487（85%）** |
| #113 | hly_accesscard.export_task | success | 130294/130294 |

⇒ **9/10 已完成，#112（954 万行）还在跑**，但新标签页停在 #104 的「100% 成功」上，
页面上没有任何地方说明「这只是 10 个里的第 1 个」。

任务管理页（`/gh_ost/admin_list/`）显示是对的（1 个进行中、43%），但用户先看到的是上面两处。

## 2. 根因

### 2.1 新标签页只跟踪**一个** task

昨天的新标签页方案是「占位页自己轮询，找到新 task 就跳过去」：

- `rebuild_pending_status` 视图**只返回一个 task**：
  ```python
  task = (qs.filter(created_by=...).order_by("-id").first() or qs.order_by("-id").first())
  ```
  —— 命中即返回，前端 `location.replace(...)` 跳走，**轮询就此结束**；
- 选表页的 Chrome 快路径也指向 **`firstOk`**（第一个提交成功的）：
  ```javascript
  var url = '/gh_ost/rebuild/progress/' + firstOk.task_id + '/';
  ```

两处都指向**批次里最早创建的那个 task**。#104 是 221 行的小表（9 秒完成），
而批次里真正耗时的是 954 万行的 #112 ⇒ **进度页停在了一个早就完成的小表上**。

⇒ 这不是「状态算错了」（#104 确实 100% 成功），而是**只看了 1/10 就宣称「完成」**。

### 2.2 弹窗文案把「提交成功」写成了「成功 N 张」

```javascript
var msg = '提交完成: 成功 ' + okCount + ' 张，失败 ' + failCount + ' 张。\n\n';
```

`okCount` 的语义是「**任务提交**成功数」，但字面读起来是「10 张表**回收**成功」⇒ 与
「碎片回收还没结束」直接矛盾。

### 2.3 选表页的结果面板只有 task_id，没有实时状态

「本次提交结果」面板每行只给 `✓ 表名 → task #104` + 一个「查看进度 ↗」链接，
**没有状态** ⇒ 留在当前页也看不出哪个还在跑。

## 3. 判据与动作

| 场景 | 动作 |
|---|---|
| 一次勾 **1** 张表 | 新标签页仍跳**单 task 进度页**（昨天的行为，不变） |
| 一次勾 **N（>1）** 张表 | 新标签页跳**批次进度页**：一行一个 task，实时状态 + 进度条 + 汇总 |
| 弹窗文案 | 明确区分「**已提交**」与「回收完成」 |
| 选表页结果面板 | 每行补**实时状态**（进度条 + 状态），并给「查看本批进度 ↗」入口 |

批次页**不新建数据模型** —— 「本批」= 同一发起人、在本次提交窗口内创建的 rebuild task，
用「占位页渲染时刻 - 10s」当窗口起点（沿用昨天占位页的 `since` 口径）。

## 4. 修法

### 4.1 `pending_status` 返回**整批** task

原来只返回单个 task（`order_by("-id").first()`）⇒ 改成返回本批全部：

```python
tasks = list(mine.order_by("id")) or list(qs.order_by("id"))
# 返回 task_ids=[全部], 并保留 task_id/target_table 兼容既有调用
```

### 4.2 新增批次进度页 + 批量状态端点

| 新增 | 作用 |
|---|---|
| `GET /gh_ost/rebuild/progress/batch/?ids=104,105,...&since=...&count=10` | 批次进度页（模板渲染初始行 + JS 轮询） |
| `GET /gh_ost/rebuild/batch_status/?ids=104,105,...` | 一次拿 N 个 task 的状态（**一次请求**，不是 N 次） |
| `GET /gh_ost/rebuild/pending_status/`（改造） | 返回整批 ids，供批次页**追加**还没出现的 task（提交是串行的，后面的 task 会晚几秒才创建） |

批次页的实时性：

- 每 3s 拉一次 `batch_status` → 更新每行的状态 / 进度条 / 已复制行数；
- 用 `since` 继续轮询 `pending_status` → **追加**还没出现的 task
  （提交是串行的：10 张表 = 10 个 POST，task 陆续创建）；
- 停止条件：所有 task 都进入终态（success / failed / cancelled / rolled_back / precheck_failed）；
- 可见性：非 DBA 只能看**自己提交**的 task（与任务管理页同一口径）。

### 4.3 占位页按「期望数量」分流

选表页点按钮时就知道勾了几张 ⇒ 开占位页时带上 `?count=N`：

- `count == 1` → 跳单 task 进度页（行为不变）；
- `count > 1` → 跳批次页（带 ids + since）。

### 4.4 选表页

- 弹窗文案改成「**已提交** N 张（提交成功 N / 提交失败 M）。回收结果请看下方『本次提交结果』面板或任务列表。」；
- Chrome 快路径：批量时指向**批次页**（不再指向第一个 task）；
- 「本次提交结果」面板：每行补实时状态 + 进度条（轮询 `batch_status`），并给「查看本批进度 ↗」。

### 4.5 ⚠️ E2E 真跑时抓到的模板 JS 语法错（已在本次一并修掉）

批次页模板第一版写成：

```javascript
var IDS = {{ ids|join:"," }};
```

渲染出来是 `var IDS = 146,147;` —— **不是合法 JS 字面量**：

```
SyntaxError: Unexpected number        (rendered page 第 173 行第 21 列)
```

后果：`var IDS` 之后的**整个 `<script>` 块不执行** ⇒ 批次页只剩骨架：

- 汇总四个计数恒为 `0`；
- 每行的「目标表 / 状态 / 已复制 / 阶段」恒为 `—`，进度条恒 0%；
- `batch_status` 一次都不请求（服务端日志里根本没有这个请求）。

**为什么单测没抓到**：当时的用例只断言「模板能渲染」—— 渲染确实成功了，
但渲染 ≠ JS 能解析。**这是本次 E2E 的最大收获：单测的断言维度不够。**

修法：

```javascript
var IDS = [{{ ids|join:"," }}];      // 数组字面量
```

（下面要用 `IDS.length / IDS.join(',') / IDS.indexOf / IDS.push`，本来就必须是数组。）

配套补了 3 层防回归：

| 防线 | 说明 |
|---|---|
| 不依赖 node 的轻量 lint | 模板插值出来的 JS 变量（`IDS`/`SINCE`/`COUNT`/`EXPECTED`）必须是**合法字面量**（字符串 / 数字 / 数组）—— `146,147` 直接判非法 |
| 精确断言 | `var IDS = [146,147];` 必须出现，且不得出现行首的 `var IDS = 146,147;` |
| `node --check` 真语法校验 | 把渲染后的 `<script>` 抠出来跑 `node --check`；134 dev 上没有 node → 该用例 skip（本机 / CI 有 node 时才跑） |

## 5. 验证

> 环境：134 dev（`172.20.2.134`，`/opt/archery/prod`）—— 唯一真跑场地。

### 5.1 单测

新增 `tests/test_gh_ost_rebuild_batch_progress.py`（**16 项全绿**）+ `tests/test_gh_ost_rebuild_select_csrf.py`（**3 项全绿**），覆盖：

批次进度（16 项）：

- `pending_status` 返回**整批** `task_ids`（不再只返回 1 个）；
- `batch_status` 一次返回 N 个 task 的状态；
- 非 DBA 用户只能拿到**自己提交**的 task（看不到别人的）；
- 批次页路由 200 + 渲染出每个 task 的行 + 四个汇总计数；
- 选表页：弹窗文案**不再**出现「提交完成」/「成功 N 张」这种回收语义；
- 选表页：开占位页时带上 `count`，批量走批次页、单表走单 task 页；
- 选表页：结果面板有实时状态位 + 「查看本批进度 ↗」入口；
- 三个模板都能正常渲染（防模板语法错）；
- ★ `var IDS` 必须渲染成**数组字面量**（防 §4.5 那个坑复发）；
- ★ 模板插值出来的 JS 变量必须是合法字面量（不依赖 node 的轻量 lint）；
- ★ 渲染后的 `<script>` 过 `node --check`（134 dev 无 node → skip，本机/CI 有 node 时生效）。

CSRF cookie（3 项，见另一份 changelog）：

- GET 选表页 → 响应带 `csrftoken` cookie；
- 用它当 `X-CSRFToken` 提交 `rebuild/start/` → 不再 403；
- 反向对照：没 cookie 时确实 403（证明上一条不是假阳性）。

### 5.2 134 dev 端到端（真 gh-ost task，真浏览器）

环境：134 dev（`172.20.2.134`），SSH 隧道 `127.0.0.1:9003`，Electron 内置浏览器，
测试用户 `e2e_rebuild_user`；测试表 `archery.e2e_rebuild_t1` / `archery.e2e_rebuild_t2`
（真表、真 gh-ost rebuild、真物理重写）。

实测到的服务端请求序列（`journalctl -u archery-prod-gunicorn`）：

```
POST /gh_ost/rebuild/start/                          200   <- 小表先提交
POST /gh_ost/rebuild/start/                          200   <- 大表后提交
GET  /gh_ost/rebuild/progress/pending/?count=2       200   <- 占位页(带 count)
GET  /gh_ost/rebuild/pending_status/?since=...       200   <- 返回整批 task_ids
GET  /gh_ost/rebuild/progress/batch/?ids=152,153&... 200   <- 自动跳批次页
GET  /gh_ost/rebuild/batch_status/?ids=152,153       200   <- 每 3s 轮询(响应体随进度增长)
```

页面实际渲染（截图级文本）：

```
碎片回收 · 批次进度
本次共 2 张表 · 3s 刷新
任务总数 2 | 进行中 0 | 成功 2 | 失败/回滚 0
#152  archery.e2e_rebuild_t2  成功  100%  —           done
#153  archery.e2e_rebuild_t1  成功  100%  799976/799976  done
```

⇒ **两行都在**（不是只有批次里第一个），每行有自己的目标表 / 状态 / 进度 / 已复制行数 / 阶段。

弹窗文案（真实浏览器弹出的原文）：

```
已提交 2 张表（提交成功 2 张 / 提交失败 0 张）。
回收过程还在后台执行，完成情况看下方「本次提交结果」面板或任务列表。

✓ archery.e2e_rebuild_t2 → task #152
✓ archery.e2e_rebuild_t1 → task #153
```

⇒ 不再出现「成功 N 张」这种会被读成「N 张表都回收完了」的措辞。

**A/B 对照（同一时刻）**：旧的单 task 进度页 `/gh_ost/rebuild/progress/<第一个 task>/`
显示的是「成功 / 100% / 迁移完成」，而此刻另一个 task 还在复制 —— 这就是用户看到的
「显示完成但其实没结束」；批次页则如实显示两个 task 各自的状态与汇总。

#### 5.2.1 中间态证据（批次里「一个成功、一个还在跑」）

上一批 E2E 特意造了「一快一慢」两张表（`e2e_rebuild_t2` 600 行 / 3 秒，
`e2e_rebuild_t1` 234 万行 / 42 秒），复刻生产现场「10 张表里 9 个秒完、1 个大表在跑」。

**① 数据层实时采样**（134 dev 上每 3s 采一次 `DdlGhostTask` 快照，只读）：

```
[16:27:33] id=159 status=running  stage=connecting  pct=0    rows=None/None
[16:27:33] id=158 status=running  stage=connecting  pct=0    rows=None/None
[16:27:36] id=159 status=running  stage=copying     pct=2    rows=57000/2346551
[16:27:36] id=158 status=success  stage=done        pct=100  rows=None/None
[16:27:39] id=159 status=running  stage=copying     pct=11   rows=259000/2346551
...
[16:28:06] id=159 status=running  stage=copying     pct=85   rows=2008000/2346551
[16:28:09] id=159 status=running  stage=copying     pct=93   rows=2201000/2346551
```

⇒ 从 16:27:36 到 16:28:09（**33 秒**），批次里确实是「#158 已成功 + #159 还在 copying 93%」
—— 与生产现场 #112 的 85% 同形。

**② 端点层**（批次页每 3s 拉的 `/gh_ost/rebuild/batch_status/?ids=158,159`，
响应体字节数随 payload 变化）：

```
16:27:32   221 bytes   <- 两个 task 刚建, 字段最少
16:27:35   308 bytes   <- #158 已 success, #159 running(pct=2, rows=57000/...)
16:27:38   261 bytes   <- pct=11
...
16:28:08   315 bytes   <- pct=93
16:28:15   219 bytes   <- 全部 success (rows_total 变 None) -> 响应体**缩回去**
```

⇒ 运行期 payload **变长**（多了 stage / pct / rows_copied / rows_total / speed / eta），
终态后**缩回**到 221 字节 —— 端点返回的正是上面采样到的那份数据。

**③ 页面层**：批次页把这同一份 JSON 交给 `renderTask()`（逐行渲染状态 / 进度条 / 已复制行数）
和 `refreshSummary()`（按状态归类计数：`success`→成功，其余非终态→进行中）。
⇒ 中间态汇总必然是「任务总数 2 / 进行中 1 / 成功 1」，而不是笼统的「完成」。

### 5.3 全仓回归

见本文件 §7。

## 6. 影响面与已知边界

- 只影响**碎片回收**的选表页 / 进度页展示，不改 gh-ost 执行逻辑、不改数据模型；
- 「本批」的判定是**启发式**（同一发起人 + 提交窗口内创建的 rebuild task）：
  同一用户在窗口内另起一批，会被算进同一批 —— 影响只是多显示几行，不会误报状态；
- 批次页的 `ids` 走 URL query（10 个 id ≈ 50 字符），超过 100 个会被截断；
- 本次**不改**已生成的 task / 工单数据。

## 7. 全仓回归

134 dev，`pytest tests/ --reuse-db`：

```
956 collected
947 passed, 7 failed, 2 skipped
```

- **7 failed** 全部是既有钉钉 OA 那批（`tests/test_dingtalk_oa_integration.py`、
  `tests/test_dingtalk_person_notifier.py`），与本次改动前的**基线失败集合完全一致**，
  不是本次引入；
- **2 skipped** 是两条 `node --check` 用例（134 dev 上没有 node）—— 本机 / CI 有 node 时会真跑；
- 本次新增 **19 项**（批次进度 16 + CSRF 3），全部通过；
- 批次相关子集：`pytest tests/ -k gh_ost` → **39 passed / 2 skipped**（2 skipped 同上）。

## 8. 遗留

- 批次页不做「取消/重试/回滚」操作 —— 那些仍在任务管理页做（保持单一入口）；
- 批次页的「本批」是启发式（同发起人 + 提交窗口内创建的 rebuild task），
  同一用户在窗口内另起一批会被并进同一批 —— 只影响多显示几行，不会误报状态；
- 另见 `docs/changelogs/2026-12-16_gh-ost-rebuild-select-csrf-cookie.md`
  的遗留项（前端把 Django 的 403/500 HTML 当 JSON 解析，报「网络错误」）。

## 9. 110 prod 上线记录

> 授权：产品负责人**当轮**在对话里明确指示「发布到 110 prod」（红线：未获当轮明确同意不得动 110）。
> 目标：`/dbdata/archery_v114_c9236a0`（v1.14.0 + 6 MR patch，Django 4.2.30 / Python 3.9.10 / MySQL 5.7.44）。
> 服务：`archery-v114-gunicorn.service`（9123）/ `archery-v114-qcluster.service`。
> 发布时刻：**2026-12-16 16:39**。

### 9.1 发布目录的坑（先记下来，别再踩）

第一次体检时查的是 `/dbdata/archery_v114` —— 那是 **9 月 2 日的旧目录，不在跑**。
用 `systemctl cat archery-v114-gunicorn` 看 `WorkingDirectory=` 才确认真正在跑的是
**`/dbdata/archery_v114_c9236a0`**（c9236a0 = 6 个 MR patch 的那版）。

⇒ **每次发 110 prod，一律先 `systemctl cat` 确认 WorkingDirectory，不要凭目录名猜。**

### 9.2 发布前体检与备份锚点

线上原文件 md5 与本仓库发布前版本逐一比对，**确认线上没有本仓库之外的独有改动**：

| 文件 | 发布前线上 md5 | 发布后线上 md5（= 本地） |
|---|---|---|
| `sql/extensions/ddl_gh_ost/views.py` | `e7069eca…` | `99e0773b1712f8664b5d3ade8d11653c` |
| `sql/extensions/ddl_gh_ost/urls.py` | `e322e832…` | `2e7fc1224b99631a02b442fe66405229` |
| `.../templates/ddl_gh_ost/rebuild_select.html` | `40eb4b90…` | `ff3f25cc1f2810b54eb379269909c1fd` |
| `.../templates/ddl_gh_ost/progress_rebuild_pending.html` | `e64e6ab7…` | `8bac173c9a07cf6fe7f643ca5454fea9` |
| `.../templates/ddl_gh_ost/progress_rebuild_batch.html` | **不存在（新增文件）** | `7212c0a3c952f0dcc6afd644afa73250` |

备份锚点：
`/dbdata/archery_v114_c9236a0/_bak_gh_ost_batch_progress_20261216/sql/extensions/ddl_gh_ost/…`
（4 个原文件，回滚 = 拷回原位 + 重启两个服务）。

### 9.3 推送与校验

- 5 个文件 scp 推送，**双向 md5 全部 MATCH**（见上表）；
- 属主还原 `archery:archery`（uid/gid 1000）、权限 664（与原文件一致）；
- 发布后 md5 复查仍一致；
- 本地与线上 5 个文件 md5 逐一对齐（复核时重算过一遍，一致）。

### 9.4 重启与发布后核验

- `archery-v114-gunicorn` + `archery-v114-qcluster` 于 **16:39:11** 一并重启 → 两个都 active，
  4 个 gunicorn worker 正常；
  （一并重启的原因：qcluster 进程同样持有 `ddl_gh_ost` 的模块，两个进程必须跑同一份代码）
- journal（自 16:39:11 起）：gunicorn **0 条** traceback / internal server error；qcluster 同样 **0 条**；
- `py_compile` 通过；
- 路由 `resolve()` 复核 4 个全部命中：

  ```
  /gh_ost/rebuild/progress/batch/    -> rebuild_progress_batch
  /gh_ost/rebuild/batch_status/      -> rebuild_batch_status
  /gh_ost/rebuild/progress/pending/  -> rebuild_progress_pending
  /gh_ost/rebuild/select/            -> rebuild_select_page
  ```

- 批次页模板在 prod 上渲染出 **`var IDS = [104,112];`**（数组字面量），
  且**不含**裸逗号列表 `var IDS = 104,112;` ⇒ §4.5 那个 JS 语法坑没复发；
- 公网 `prodarchery.ahggwl.com:9123`：`/` / `/gh_ost/rebuild/select/` /
  `/gh_ost/rebuild/progress/batch/` / `/gh_ost/rebuild/batch_status/` /
  `/gh_ost/rebuild/progress/pending/` 全部 **302**（未登录跳转登录页），无 404 / 500。

### 9.5 生产批次只读核对（零写库）

`DdlGhostTask` 里 #104~#113 **全部 success**（本次发布不影响这批任务的状态机）：

| task | 目标表 | 状态 |
|---|---|---|
| #104 | hly_etc_agency.agency_rule_operate | success |
| #105~#111 | hly_accesscard.* / hly_usercenter.* / hly_etc_agency.* | success |
| **#112** | **hly_whitebar.billing_vehicle_info** | **success**（9541487 行，14:53:35 → **15:02:40**，跑了 9 分钟） |
| #113 | hly_accesscard.export_task | success |

⇒ #112 就是用户截图里「85% 还在跑」的那个大表，现已自然跑完；
本次修复的意义是**下次再批量提交时，进度页会如实显示「9 个成功 + 1 个进行中」**。

### 9.6 未做的事（按红线）

- 110 prod **不真跑碎片回收**（110 只 dry-run 留证据），真实业务库不碰、零写入；
- 未触发任何工单 / 审计写入，未改任何 task / 实例 / 用户数据；
- 未在 110 prod 上做浏览器 E2E（生产环境不制造业务数据）。
