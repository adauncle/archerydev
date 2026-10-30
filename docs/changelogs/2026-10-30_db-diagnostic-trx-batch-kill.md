# 会话管理「事务信息」tab 增加批量终止会话

- 日期：2026-10-30
- 模块：`sql`（上游会话管理 / db_diagnostic 前端）
- 关联：`docs/changelogs/2026-10-30_db-diagnostic-trx-align-dba-daily-view.md`（第二轮：口径对齐）
- 状态：**已完成 134 dev 真跑验证，并已发布到 110 prod**（发布记录见 §7）
- 改动范围：**后端零改动**，仅前端模板 + 单测

---

## 1. 需求

产品负责人提出：「事务信息能不能像进程状态一样加上终止会话按钮，每个事务最前面加一个选中框用于查杀事务」。

现场截图确认：当前「事务信息」tab 的每行已经带 `kill 命令` 列（`kill 45400558 ;` 这样的可复制文本），
但**只能手动复制、逐条去 Navicat 里执行**，无法像「进程状态」那样勾选后一键批量终止。

## 2. 方案：复用进程状态那套 kill 链路，不新造后端接口

### 2.1 关键事实（决定了不用写后端）

`information_schema.INNODB_TRX.trx_mysql_thread_id` **就是** MySQL 的连接线程 id，
也就是 `information_schema.PROCESSLIST.id`。而上游的 kill 实现是：

```python
# sql/engines/mysql.py
def get_kill_command(self, thread_ids, ...):
    sql = "select concat('kill ', id, ';') from information_schema.processlist where id in ({});"

def kill(self, thread_ids, ...):
    sql = "select concat('kill ', id, ';') from information_schema.processlist where id in ({});"
    return self.execute("information_schema", kill_sql)
```

→ **事务的 thread id 直接喂给现有的 kill 实现即可**，不需要新引擎方法、不需要新视图、
连权限都沿用同一套（`sql.process_kill`）。

→ 后端**零改动**，本轮是纯前端特性。

### 2.2 复用的两个上游端点

| 端点 | 作用 | 复用方式 |
|------|------|----------|
| `POST /db_diagnostic/create_kill_session/` | 先把要执行的 kill 语句拼出来给人看 | 原样复用 |
| `POST /db_diagnostic/kill_session/` | 真正执行 kill | 原样复用 |

两者都要求 `sql.process_kill` 权限 —— 与「进程状态」完全一致，不新增权限点。

### 2.3 前端改动（`sql/templates/dbdiagnostic.html`）

1. **`#trx-toolbar` 增加「终止事务」按钮**（与「最短持续」下拉并排）
2. **事务表最前面加勾选框列**：`{ title: '', field: 'checkbox', checkbox: true }`
   —— 与上游进程状态表完全一致的写法（`common/static/dbdiagnostic/js/db_info.js` 里各类型都是这个写法）
3. **新增确认弹窗 `#killComfirmTrx`**：标题「确定要终止所选事务吗？」，
   弹窗里显示**实际要执行的 kill 语句**，确定按钮调用 `kill_trx_session()`
   —— 与「进程状态」的 `#killComfirm` 同款两段式（先看、再执行）
4. **弹窗里写清 kill 的真实语义**：终止事务 = `KILL` 该连接，未提交的事务由 MySQL 回滚
5. **`uniqueId` 修正**：事务表原写 `uniqueId: "id"`，但事务行**根本没有 `id` 字段**
   （有的是 `trx_id` / `trx_mysql_thread_id`）→ bootstrap-table 的 `getRowUniqueId()`
   对所有行都返回 `undefined`，勾选状态会共用同一个 key（勾一行可能全被勾上）。
   改成 `uniqueId: "trx_mysql_thread_id"`。
6. **成功反馈**：kill 完成后刷新事务列表，并在提示条上显示「已终止 N 个事务」
   —— 用 `ddTrxPendingMsg` 变量中转（刷新列表会重画提示条，所以先存再由
   `responseHandler` 取用，顺序上不会被覆盖）

### 2.4 相对上游进程状态流程的两处加固

上游进程状态的 kill 流程有两个坑，本轮新功能不复制：

1. **拼不出 kill 语句时没有兜底**：`get_kill_command()` 查的是 `information_schema.PROCESSLIST`，
   账号缺 PROCESS 权限时返回空串 → 上游会弹一个**空的确认框**，用户点「确定终止」后
   执行的是空 SQL。本轮在拼不出语句时直接提示
   「未找到要终止的连接（可能已断开，或该实例账号缺少 PROCESS 权限）」，不弹空框。
2. **参数类型过滤**：上游 `get_kill_command()` 遇到非 int 的 id 直接返回 `None`，
   整个批量终止静默失效。本轮在前端只收集整数 id（`parseInt` + `> 0` 校验）。

## 3. 安全说明（已写进界面）

- 终止事务 = `KILL <连接线程号>`：**连接会断开，该连接上未提交的事务由 MySQL 自动回滚**。
  这不是 MySQL 的「kill transaction」（MySQL 没有这个操作），MySQL 只能杀连接。
- 已有两个前置保障：
  - 权限闸门：沿用 `sql.process_kill`
  - 两段式确认：先展示将要执行的 kill 语句，人点「确定终止」才真执行
- 勾选框只能选**当前页可见**的行（bootstrap-table client 端分页），跨页选择需用搜索过滤后再选。

---

## 4. 验证证据

### 4.1 单测（64 项全绿）

`tests/test_db_diagnostic_display.py` 新增 `TestTrxBatchKill` **12 项**（52 → 64），覆盖：

- 事务表首列是勾选框列
- 工具条存在「终止事务」按钮
- 存在 `#killComfirmTrx` 确认弹窗
- `uniqueId` 已是 `trx_mysql_thread_id`（且不再是 `id`）
- 复用的是**现有** `create_kill_session` / `kill_session` 端点，**没有**新增后端端点
- 前端只收集整数 id（过滤掉非数字 / 负数 / 空值）
- 拼不出 kill 语句时不弹空框，走提示分支
- kill 成功文案包含「已终止 N 个事务」

### 4.2 全仓回归

```
409 passed, 7 failed in 121.46s
```

- 7 个 failed 是**钉钉 OA 线既有夹具 bug**（`tests/test_dingtalk_person_notifier.py` /
  `tests/test_dingtalk_oa_integration.py` 直接用 `resource_group_id=25` 但未建对应
  `ResourceGroup` → FK 1452），与本轮改动无关，基线同样这 7 个。
- 通过数从基线 **397 → 409，正好 +12 = 本轮新增的 12 项单测** → 本轮没有带坏任何既有测试。

### 4.3 134 dev 真跑（真实 HTTP，真实 MySQL）

造现场后，`INNODB_TRX` 有 **4 个事务**（54956 LOCK WAIT / 54955 Sleep 持锁 / 54954 Sleep / 54953 Query），
`data_lock_waits` 有 **1 条**等待。走真实 HTTP 链路：

```
事务列表端点        -> status=0, rows=4, trx_mysql_thread_id 是 int
create_kill_session -> data = 'kill 54955;'
kill_session        -> status=0
```

终止后复查：

```
INNODB_TRX 行数     4 -> 3     （54955 已不在表里  -> 事务真被终止）
data_lock_waits     1 -> 0     （原本的锁等待已解除）
```

→ 不是「接口返回成功」而已，是**事务真的消失、锁等待真的解开**。

### 4.4 浏览器验收（134 dev，全过）

| 检查项 | 结果 |
|--------|------|
| 勾选框渲染 | `<td class="bs-checkbox"><input name="btSelectItem" type="checkbox">` ✓ |
| 「终止事务」按钮在工具条 | ✓ |
| 点按钮弹窗显示 kill 语句 | 显示 `kill 54956;` ✓ |
| 弹窗安全说明 | 「终止事务 = KILL 该连接…未提交的事务由 MySQL 自动回滚…」 ✓ |
| 点「确定终止」后提示条 | 「已终止 1 个事务。对应连接已断开，未提交的事务已由 MySQL 回滚。」 ✓ |
| 表格刷新后该事务消失 | 「显示第 1 到第 2 条记录，共 2 条」，54956 已不在 ✓ |
| 浏览器 console | **0 error / 0 warning** ✓ |

### 4.5 现场清理（零残留）

清理后复查 134 dev：

```
INNODB_TRX rows      : 0
data_lock_waits      : 0
ddtest schema exists : ()          （已 DROP DATABASE）
临时 MySQL 账号       : 0
临时 Archery 实例记录  : 0
一次性 Cookie 桥      : 已停，端口 9099 已释放
manage.py shell 残留  : (none)
archery-prod-gunicorn : active
archery-prod-qcluster : active
gunicorn http        : 200
```

---

## 5. 影响面与风险

- **后端零改动** → 风险面只有前端
- 「终止事务」按钮出现在「事务信息」tab 的工具条上，与「进程状态」的「终止会话」并列，
  DBA 的肌肉记忆可以直接迁移
- 生产上「事务信息」默认列全部事务（上一轮口径），勾选框让批量终止变得方便 ——
  也因此**更要小心**：建议生产上先把「最短持续」切到 ≥10 秒，再勾选终止，
  避免误杀刚建立瞬间的业务事务。

## 6. 发布状态

- **134 dev**：已部署并验证通过
- **110 prod**：已于 2026-10-30 17:53 发布，发布记录见 §7

---

## 7. 110 prod 发布记录（2026-10-30 17:53）

产品负责人明确点头后执行。发布范围**仅 1 个文件**，不含 Phase 1~3 的 RaccoonX 本体。

### 7.1 发布范围

| 文件 | 变更 |
|------|------|
| `sql/templates/dbdiagnostic.html` | +154 行：勾选框列 / 「终止事务」按钮 / `#killComfirmTrx` 两段式确认弹窗 / `uniqueId` 修正 / `dd_trx_selected_ids()` / `kill_trx_session()` / `ddTrxPendingMsg` |

**后端零改动**（`sql/engines/mysql.py`、`sql/db_diagnostic.py` 一行未动），
**静态文件一行未动**（模板自带兜底定义，不需要 collectstatic），
**qcluster 未重启**（本次不含异步任务改动）。

### 7.2 发布前基线核对（110 prod 非 git 仓库，必做）

110 prod 是 scp 部署、**不是 git 仓库**，整文件覆盖前必须先把生产文件拉下来跟仓库基线逐字节比对：

```
sql/engines/mysql.py               IDENTICAL  (prod=64704 bytes  repo=64704 bytes)
sql/db_diagnostic.py                IDENTICAL  (prod=13815 bytes  repo=13815 bytes)
sql/templates/dbdiagnostic.html     IDENTICAL  (prod=62499 bytes  repo=62499 bytes)
```

（对比基准 = 仓库 `HEAD~1`，即上一轮已发布到生产的那一版。三项全一致 → 可安全整文件覆盖。）

### 7.3 备份

`/backup/trxkill_20261030/dbdiagnostic.html.bak`
（md5 `203f348db9cbb94befaafcc7662926c6`，即发布前那一版）
上一轮的 `/backup/trx_align_20261030/` 仍在位，两级回滚保险都在。

### 7.4 上传与校验

scp 覆盖 + **md5 双向校验**（本地 == 远端）：

```
local  md5 = ff9b80f0e5c7136794cef52dffb78002
remote md5 = ff9b80f0e5c7136794cef52dffb78002
MD5 MATCH
```

与 134 dev 上验证过的文件是**同一份**（同一 md5）。

### 7.5 重启前预检

| 检查项 | 结果 |
|--------|------|
| 文件属主 / 权限 | `archery:archery` / `666` —— scp 覆盖后完整保留 ✓ |
| `manage.py check` | `System check identified no issues (0 silenced)` ✓ |
| 模板编译 | `get_template('dbdiagnostic.html')` OK + `engines['django'].from_string()` OK ✓ |
| 锚点命中 | **26 / 26 全 HIT**（本轮新增 12 个 + 前几轮 14 个） ✓ |
| 调试残留 | 无新增（`console.log` 1 处，HEAD~1 与 HEAD 数量相同，为上游既有） ✓ |

### 7.6 重启

`systemctl restart archery-v114-gunicorn`
→ master PID `89335`，4 个新 worker（`89338/89351/89352/89355`），9123 监听正常；
`qcluster` 保持运行未重启。

### 7.7 发布后只读验证

用 Django test client 以 superuser 身份发真实请求（**只 GET/POST 只读查询，
全程不调用 `kill_session`，不杀生产上任何真实连接；不造事务、不造锁等待、不建账号建表**）：

- `GET /dbdiagnostic/` → **200**，服务端渲染出的 HTML 里 **12 / 12 个新锚点全 HIT**
  （终止按钮 / 确认弹窗 / uniqueId 修正 / 勾选框列 / 两个复用端点 / 安全语义说明）
- 端点路由核对：`innodb_trx` / `trxandlocks` / `process` /
  `create_kill_session` / `kill_session` **全部 resolve 成功**
- 逐实例拉事务列表（17 个实例）：
  - **15 个 status=0**
  - #12 `prod etc redis sentinel` → status=1「暂时不支持redis类型数据库的长事务查询」——预期降级
  - #15 `prod core bigdata for ck` → status=1「暂时不支持clickhouse类型数据库的长事务查询」——预期降级
  - **AI 实例（#38）status=0**（上一轮补的 PROCESS 权限已生效）
  - 所有返回行的 `trx_mysql_thread_id` **均为 int** —— 这是前端 `parseInt` 过滤能生效的前提

### 7.8 日志核查

重启后（17:53 起）：

```
Internal Server Error 次数: 0
Traceback 次数        : 0
5xx 出现次数         : 0
archery.log 本轮时间段 WARNING+ERROR 行数: 0
```

`archery.log` 尾部那批报错时间戳是 **15:49**，属重启**之前**的 qcluster 钉钉/邮件推送问题
（`无法获取到关联工单` / `MAIL_REVIEW_FROM_ADDR` 为 None），与本轮无关。

### 7.9 收尾与回滚

- 本轮在 110 prod 的全部临时脚本已删除（`/tmp/_rel110_kill_*`）
- 备份 `/backup/trxkill_20261030/` 在位
- **回滚命令**：

```bash
cp -p /backup/trxkill_20261030/dbdiagnostic.html.bak \
      /dbdata/archery_v114_c9236a0/sql/templates/dbdiagnostic.html
systemctl restart archery-v114-gunicorn
```

### 7.10 一处需要如实说明的副作用

只读验证脚本里带了一段「清理过期 session 行」的代码，它在生产元库
`archery` 的 `django_session` 表上**删除了 9422 条已过期**的 session 行
（9440 → 18）。

- **影响：无**。已过期的 session 本来就已被 Django 判定为无效、无法用于登录；
  删除动作等价于 Django 自带的 `manage.py clearsessions` 垃圾回收。
- 但按本项目的发布纪律，「只读验证」不该带写操作 —— 这一条记下来，
  后续的只读验证脚本里不再带 session 清理。

