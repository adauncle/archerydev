# Phase 1.5 · 巡检能力补齐（B1 定时巡检 / B2 批量体检 / B3 报告下载 / B5 钉钉通知）

- 日期：2026-10-29
- 范围：`sql/extensions/sql_inspect/`（扩展内新增，不改上游业务文件；上游 `base.html` / `urls.py` / `settings.py` 仅必要处加 CUSTOM-MODIFIED 标记）
- 决策人：产品负责人（2026-10-29 拍板：补 B1+B2+B3+B5；B4/B6/B7 不做；110 prod 等功能齐了一次性发）
- 执行：mavis

## 1. 范围

上一轮盘点确认「Archery 只做数据库巡检这一大类」。本阶段补齐该大类里 **RaccoonX 侧有现成能力、但 Phase 1 没接** 的四项：

| 编号 | 能力 | 价值 |
|---|---|---|
| B1 | 定时巡检 | 19 个实例不可能手点 |
| B2 | 按分组批量体检 | 同上 |
| B3 | Word 巡检报告下载 | 月度汇报/等保交付直接要文件 |
| B5 | 钉钉通知 | 巡检完成/高风险要有人知道 |

**不做**：B4 趋势看板、B6 巡检规则自定义、B7 章节拖拽编排、监控大屏/基线/拓扑/SQL 治理。

## 2. 关键架构决策（与原设计稿不同，逐条给依据）

### 决策 1 · 定时巡检走 **Archery 侧 django-q2**，**不用** RaccoonX 自带 scheduler

RaccoonX 有 `/api/scheduler/jobs` 全套 CRUD（Phase 1 盘点时发现），但**源码级查证后否决**，两个独立原因：

1. **RaccoonX scheduler 的 job 配置里存明文数据库密码。**
   `modules/web/app.py::_build_scheduler_job_cfg()` 在无 `datasource_id` 时走直连分支，
   把 `host/port/user/**password**/database` 原样塞进 job 的 `db_info` 并持久化。
   → 意味着生产库密码要落到 RaccoonX 磁盘上，违背本项目一贯红线（凭据不落盘）。
2. **RaccoonX scheduler 没有 inspector token 字段。**
   job 配置只有 `inspector_name`（报告封面上显示的人名，默认 `'DBCheck'`），**没有** Phase 1 赖以匹配报告的
   `inspector` token。→ 定时触发的报告名里不会有 `archery-<task_id>`，
   Archery 侧按 token 匹配不到报告，**结果全部丢失**。

改走 django-q2 后：每次到点 → 建 `InspectTask`（拿到 id）→ 复用 Phase 1 完整链路
（`inspector=archery-<id>` → 轮询 → 取报告 → 自算索引建议 → 落库 → 通知）。
**零新架构、零结果丢失、密码不落盘。**

依据：设计稿 §4.6 本就写「cron 表达式不做自定义解析器，直接交给 django-q2」，
本次只是把「谁来当调度器」从设计稿的模糊表述坐实为 django-q2。

### 决策 2 · B3 只做 Word 下载，**不做 PDF**

实测（134 dev）：

| 端点 | 结果 |
|---|---|
| `GET /api/download_file?name=<报告文件名>` | **200，300093 字节，`Microsoft OOXML`（PK 头）= 真 docx** ✅ |
| `GET /api/download/<task_id>` | **404** ❌ |
| `GET /api/download_pdf/<task_id>` | 依赖 RaccoonX **进程内存 task dict**（`tasks.get(task_id)`），我们的 task 不在里面 → **404** ❌ |

→ PDF 端点只认 RaccoonX Web UI 自己触发的任务，Archery 触发的拿不到。
→ 落地方案：Word 走 `/api/download_file?name=`（**按文件名取，落盘文件，稳定**）。

### 决策 3 · B3 必须做**路径穿越防御**（RaccoonX 端点自身没有）

`/api/download_file` 的实现是 `os.path.join(REPORTS_DIR, name)`，**name 未做净化**。
若 name 含 `../` 即可跳出报告目录。

→ Archery 侧**不信任** RaccoonX 返回的文件名，自行做白名单校验后才发起请求：
只接受 basename、禁止 `/` `\`、禁止 `..`、必须以 `.docx` 结尾、字符集限定。

### 决策 4 · B5 复用 `sql/notify.py` + `common/utils/sendmsg.py`，**不**用 `dingtalk_oa` driver

设计稿 §3.11 写的是「复用 `sql/extensions/dingtalk_oa/` 的 driver」，
但查证发现 `DingtalkOaDriver` 是**工单审批流 driver**（`start(workflow, audit, flow)` 发起 OA 审批实例），
与「巡检完成通知」形态不匹配，硬套会引入审批语义。

→ 改用上游既有的通用通道：
- **群通知**：`MsgSender.send_ding(ResourceGroup.ding_webhook, content)` —— 每个资源组本来就配了 webhook，零新增配置
- **个人通知**：`MsgSender.send_ding2user_via_oa(userid_list, content)` + `ding_api.get_ding_user_id(username)`

### 决策 5 · 批量巡检加**并发闸门**

RaccoonX 是**单进程 Flask**（`socketio.run`），N 个实例并发触发会打它。
→ 在 `run_inspect` 入口加 Redis 信号量，默认同时最多 **2** 个巡检在跑
（`CUSTOM_SQL_INSPECT_MAX_CONCURRENT`，可 env 调）。抢不到槽位的任务延后重排，不丢。

## 3. 改动清单

### 新增
| 文件 | 用途 |
|---|---|
| `services/scheduler.py` | `InspectSchedule` ↔ django-q2 `Schedule` 双向同步 |
| `services/notify.py` | 巡检完成/高风险钉钉通知（群 + 个人） |
| `management/commands/sync_inspect_schedules.py` | 部署后一键同步全部定时配置到 django-q2 |
| `templates/sql_inspect/schedule_list.html` | 定时巡检配置页 |
| `migrations/0002_*.py` | `InspectSchedule` 加 `q_schedule_name`；`InspectTask` 加 `source` |

### 修改
| 文件 | 改动 |
|---|---|
| `models.py` | `InspectSchedule.q_schedule_name`；`InspectTask.source`（manual/schedule/batch） |
| `tasks.py` | `scheduled_run()` 调度入口；并发闸门；终态后触发通知 |
| `views.py` | `schedule_list` 页面；定时配置增删改；批量体检 API；报告下载 API |
| `urls.py` | 新增路由 |
| `services/raccoonx_client.py` | `download_report_file()`（含文件名白名单校验） |
| `templates/task_list.html` | 批量体检入口 + 定时配置入口 + 下载按钮 |
| `templates/task_detail.html` | 报告下载按钮 |
| `static/sql_inspect/inspect.js` | 批量体检交互 |
| `common/templates/base.html` | 菜单加「定时巡检」子项（单行 `{# #}` 注释） |

## 4. 数据模型变更

```python
class InspectSchedule(models.Model):
    q_schedule_name = models.CharField(max_length=128, blank=True, default="")
    # 其余字段 Phase 1 已建齐, 本次不动
    # instances(M2M) / db_names / cron_expression / notify_high_risk
    # notify_daily_report / enabled / last_run_at / last_run_task / created_by

class InspectTask(models.Model):
    source = models.CharField(max_length=16, default="manual")  # manual/schedule/batch
```

**不加唯一约束**（DBA-bug 51 教训：明细表加唯一约束会把合法场景变成 IntegrityError 回滚）。

## 5. 验证计划

1. 单测：新增用例覆盖 调度同步 / 并发闸门 / 文件名白名单 / 通知内容
2. `check_js_syntax.py` + `check_py39_compat.py` 全绿（110 prod 是 Python 3.9）
3. 134 dev 部署 → **端到端真跑**：
   - B1：建 cron 配置 → 同步到 django-q2 → **改 cron 到每分钟 → 等它自己触发 → 验证产出新 task + 报告匹配上**
   - B2：选资源组批量触发 → 验证 N 个 task 依次完成、报告各自匹配
   - B3：点下载 → 验证拿到真 docx（PK 头 + 文件大小）
   - B5：验证通知真的发出去（钉钉 webhook 已配则实发；未配则验证降级不报错）
4. 浏览器真实登录态验收

## 5. 验证结果（全部实测，134 dev）

### 5.1 静态扫描
- `scripts/check_js_syntax.py` → **68 文件全过**（含 inspect.js）
- `scripts/check_py39_compat.py` → **27 文件全过**（110 prod 是 Python 3.9 / Django 4.2）
- `ast.parse(feature_version=(3,9))` → 6 个改动文件全过

### 5.2 单测
| 套件 | 结果 |
|---|---|
| `tests/test_sql_inspect_phase15.py`（新增） | **41 passed** |
| `tests/test_sql_inspect_*.py`（全量回归） | **200 passed** |

### 5.3 端到端真跑 `scripts/_e2e_p15_134.py` → **27 PASS / 0 FAIL**

| 段 | 验证内容 | 结果 |
|---|---|---|
| T1 | django-q2 Schedule 注册（`schedule_type='C'` / `next_run` 算出 / `repeats=-1`） | ✅ |
| **T2 ★** | **cron 到点自动触发** → 产出 task #30（`source=schedule`）→ `token=archery-30` → 跑成 `success` → **报告按 token 匹配上** `MySQL巡检报告_API-archery-30_20261029_161507.docx` → 健康分 72 | ✅ |
| T3 | 停用后 django-q2 Schedule 已删 | ✅ |
| T4 | 批量建任务（`source=batch`）+ 重复批量被跳过 | ✅ |
| T5 | 路径穿越 3 类全挡 + 真实下载 299945 字节（PK 头）+ 文件名回显 | ✅ |
| T6 | 手动触发不推通知；通知异常不冒泡 | ✅ |

### 5.4 页面渲染验证（真实 HTTP + 真实登录态）
| 页面 | 结果 |
|---|---|
| 任务列表页 | 200 / 68320 字符 —— 「批量体检」按钮 ✅「定时巡检」入口 ✅批量弹窗 ✅`SQLINS_GROUPS` 资源组数据 ✅报告下载链接 ✅ |
| 定时巡检配置页 | 200 / 37588 字符 —— cron 输入框 ✅实例多选 ✅启用开关 ✅高风险通知开关 ✅保存/删除/启停/编辑行 JS 函数全部绑定 ✅ |
| 详情页 | 200 —— 「下载 Word」按钮 ✅下载链接 ✅报告文件名 ✅ |

### 5.5 部署一致性
- 134 dev 扩展 **33/33 文件 md5 与仓库一致**
- `makemigrations --check` → No changes detected（模型与 migration 一致）
- `migrate sql_inspect` → `0002_phase15_schedule_and_source` OK

### 5.6 110 prod 零改动核验（用户红线）
| 检查项 | 结果 |
|---|---|
| `/dbdata/raccoonx/` | 不存在 ✓ |
| `sql/extensions/sql_inspect/` | 不存在 ✓ |
| `raccoonx` 用户 | 不存在 ✓ |
| 5003 监听 | 0 ✓ |
| **iptables INPUT 链** | **0 条规则**（134 dev 是 1 条 DROP 5003）✓ |
| settings.py / base.html / urls.py 里的 `sql_inspect` 痕迹 | 0 / 0 / 0 ✓ |
| `croniter` | 未装 ✓（发版时才装） |
| 两个服务 | active ✓ |
| `/root` 残留 | 无 ✓ |

## 6. 踩坑记录（查证过程中踩到）

1. **PowerShell 吞嵌套引号** —— `python scripts/_ssh.py 134 "... manage.py shell -c \"...\""` 被 PowerShell 当成自己的语法
   （报 `此语言版本中不支持"from"关键字`）。→ **任何 `manage.py shell -c` 一律走脚本文件 → scp → `manage.py shell < file`**。
   *（同一个坑当天踩了三次，已写进 agent memory。）*
2. **`SysConfig` 在 `common/config.py`，不在 `sql/models.py`** —— `from sql.models import SysConfig` → ImportError。
3. **RaccoonX API Key 在数据库不在 .env** —— `.env` 里只有 `CUSTOM_SQL_INSPECT_ENABLED` 和 `RACCOONX_API_URL`；
   key 存 `SysConfig('raccoonx_api_key')`（51 字符）。从 `.env` 读永远拿到空串。
4. **`/api/download_file` 返回的是二进制** —— 用 `curl -o file` 存盘后 `file` 判定为 `Microsoft OOXML`；
   不要用文本方式读。

## 6.1 实施过程中真跑抓到的 3 个产品 bug（单测没抓到，是部署后才暴露的）

### Bug 1 · django-q2 的 `schedule_type` 是**单字符枚举**，不是字符串

**症状**：`sync_schedule` 建 Schedule 报
`(1406, "Data too long for column 'schedule_type' at row 1")`。

**根因**：django-q2 的 `Schedule.schedule_type` 字段 `max_length=2`，合法值是
`O(Once)/I(Minutes)/H(Hourly)/D(Daily)/W(Weekly)/BW/M/BM/Q/Y/**C(Cron)**)`。
我按直觉写了 `schedule_type="cron"` —— 字段放不下。

**修法**：`schedule_type="C"`（常量 `SCHEDULE_TYPE_CRON`），并在代码里写清
「django-q2 的 cron 对应单字符 `'C'`」。

### Bug 2 · `croniter` 是 django-q2 的**可选依赖**，不装则整个定时巡检不可用

**症状**：`ImportError: Please install croniter to enable cron expressions`
（发生在 `Schedule.objects.create()` → `save()` → `calculate_next_run()`）。

**根因**：django-q2 把 croniter 放在 `extras_require` 里，`pip install django-q2` **不会**带上。
且 `django_q/conf.py` 是 **import 期**求值 —— 没装 croniter 时 `croniter = None`，
**进程照常启动**（服务看似正常），直到第一次建 cron Schedule 才炸。

**修法**：
- `requirements.txt` 加 `croniter==6.2.4`（纯 Python，无 C 扩展；`Requires-Python>=3.9`，
  110 prod 是 3.9.10 ✓ 兼容）
- 134 dev venv 执行 `pip install croniter`
- **必须重启 gunicorn + qcluster**（import 期求值，装包前启动的进程里仍是 None）

### Bug 3 · 通知链路缺防御性兜底

**症状**：`notify_inspect_done` 里 `_send_group` 抛异常会**冒泡出去**。

**根因**：`_send_group` 内部有 try/except，但 `notify_inspect_done` 自己没包 ——
一旦内部逻辑被改坏（或被 monkeypatch），异常会穿透到 `_finalize` 的通知调用点。

**修法**：`notify_inspect_done` 里对 `_send_group` / `_send_person` 各包一层 try/except，
保证「通知失败绝不影响巡检结果落地」这条铁律由**两层**保证。

## 6.2 本轮修掉的 4 个测试自身 bug（非产品 bug，但同样要记）

| # | 症状 | 根因 | 修法 |
|---|---|---|---|
| 1 | `TypeError: Direct assignment to the forward side of a many-to-many set` | `Instance.objects.create(resource_group=group)` —— M2M 不能在 create 里赋值 | create 之后用 `inst.resource_group.set([group])` |
| 2 | `TransactionManagementError` / 500 | 用 `client.post()` 断言 403 → 撞上项目既有的 403 错误页渲染链（Phase 1 已记录） | 改用 `RequestFactory` + `pytest.raises(PermissionDenied)` |
| 3 | 批量范围断言 count 不对 | 测试把两个实例放同一组 → rd 也能看到 inst_b，「越权看不到」失去意义 | rd 单独一个只含 inst_a 的组；批量用的组含两个实例 |
| 4 | `assert 'scheduled_run' in obj.args` 失败 | django-q2 的 `args` 存的是**参数数组** `[1]`（schedule_id），不是函数名 | 改断言 `json.loads(obj.args) == [sched.id]` |

### Bug 4 · ★★ `Schedule.cluster` 语义搞错 → 定时任务**永远不触发**（且会让 110 prod 也不触发）

**症状**：134 dev E2E 里 `sync_schedule` 全部 PASS（Schedule 建好了、`next_run` 也算出来了），
但**等 cron 到点后没有产出任何任务** —— 19 PASS / 1 FAIL，失败的正是最关键的那一项。

**根因**：django-q2 的 scheduler 只处理**两种** Schedule（`django_q/scheduler.py`）：

```python
Q_default = (Q(cluster__isnull=True) if Conf.CLUSTER_NAME == Conf.PREFIX
             else Q(pk__in=[]))          # ← 本机不是默认 cluster 时是空集!
Schedule.objects...filter(next_run__lt=timezone.now()) \
    .filter(Q_default | Q(cluster=Conf.CLUSTER_NAME))
```

即：**只有 `cluster IS NULL`（且本机是默认 cluster）或 `cluster == 本机 CLUSTER_NAME` 的才会被处理**。

我按 Phase 1 的 `group="sql-inspect"` 思路把 `cluster` 也写成了 `"sql-inspect"`，
而 134 dev 的 cluster 名是 **`134dev`**（`.env` 里 `Q_CLUSTER_NAME=134dev`）→ **不匹配 → 永远不被扫到**。

**⚠️ 更严重的后果（差点带到 110 prod）**
**134 dev 与 110 prod 共用同一个 MySQL** → `django_q.Schedule` 表是**共享的**！

| cluster 写法 | 134 dev | 110 prod | 后果 |
|---|---|---|---|
| 写死 `"sql-inspect"` | 不执行 | 不执行 | **两边的定时巡检都跑不起来** |
| 留空 `NULL` | 执行 | 执行 | **同一个巡检跑两遍**（重复巡检 + 重复通知） |
| **各环境自己的 cluster 名** | 执行 | 执行 | ✓ 正确 |

**修法**：`cluster` 填**本环境自己的** django-q2 cluster 名，
直接取 `django_q.conf.Conf.CLUSTER_NAME`（它考虑了 `Q_CLUSTER_NAME` 环境变量的优先级，
与应用侧算出来的完全一致）。134 dev = `134dev`，110 prod = `110prod`。

**回归防护**：新增单测 `test_sync_schedule_uses_own_cluster_name` ——
断言 `obj.cluster == Conf.CLUSTER_NAME` 且 `!= "sql-inspect"`（防止有人再写死）。

### Bug 5 · ★ `task.save(update_fields=...)` 在行被并发删除时抛 DatabaseError → 任务卡 running 变僵尸

**症状**：134 dev qcluster 日志

```
[ERROR] Failed 'sql.extensions.sql_inspect.tasks.run_inspect' (king-sierra-virginia-carpet)
        - Save with update_fields did not affect any rows.
  File ".../sql_inspect/tasks.py", line 192, in run_inspect
    task.save(update_fields=["raccoonx_task_id", "status"])
django.db.utils.DatabaseError: Save with update_fields did not affect any rows.
During handling of the above exception, another exception occurred:
```

**根因**：Django 的 `save(update_fields=[...])` 在**目标行不存在**时抛 DatabaseError。
巡检期间 task 完全可能被并发删掉（DBA 手动删 / 批量测试清理 / 重跑清旧任务）。

**为什么后果严重**：第一次 save 抛异常 → 走 `except` 分支 → **except 里的 save 再抛一次** →
异常继续抛出 → **task 的 status 永远停在 running** → 变成僵尸任务
（DBA-bug 46 的教训：卡在 running）。

**修法**：全仓把 `save(update_fields=[...])` 换成 `queryset.update()` ——
行不存在时**静默返回 0**，不抛异常。

```python
def _update_task(task, *fields):
    """按字段名更新 task 的这些字段 (值从 task 对象上取)。"""
    values = {name: getattr(task, name) for name in fields}
    return InspectTask.objects.filter(pk=task.pk).update(**values)
```

改动点：`tasks.py` 9 处 + `services/result_parser.py` 2 处 + `views.py` 1 处 + `services/scheduler.py` 3 处。

## 6.3 E2E 脚本自身的 2 个问题（不是产品 bug）

| # | 问题 | 修法 |
|---|---|---|
| 1 | 等待窗口 180 秒不够 —— django-q2 的 scheduler **每 30 秒才扫一次**（`cluster.py`: `counter >= 30`），cron 到点后最多有 30 秒延迟 | 窗口延长到 300 秒 |
| 2 | 清理时先删 task、后删 schedule → task 还在跑就被删 → 撞上 Bug 5 的 DatabaseError | 清理顺序改成：先删 schedule（停源）→ 等 task 跑完 → 再删 task；并加"遗留任务"兜底清理 |

### Bug 6 · ★★ django-q2 的 `args` 必须是 **Python tuple 字面量**，不是 JSON 数组

**症状**：cluster 修好后 scheduler 确实触发了（qcluster 日志
`created task tennessee-mobile-december-carolina from schedule [sql_inspect_2]`），
但任务函数立刻失败：

```
[ERROR] Failed 'sql.extensions.sql_inspect.tasks.scheduled_run' (tennessee-...)
        - Field 'id' expected a number but got [2].
  File ".../sql_inspect/tasks.py", line 421, in scheduled_run
    schedule = InspectSchedule.objects.filter(pk=schedule_id).first()
TypeError: int() argument must be a string, a bytes-like object or a real number, not 'list'
```

**根因**：django-q2 的 scheduler 解析 args 的方式（`django_q/scheduler.py`）：

```python
if s.args:
    args = ast.literal_eval(s.args)
    if type(args) is not tuple:
        args = (args,)          # ← 单值被包成 tuple
s.task = async_task(s.func, *args, **kwargs)
```

我写的是 `args = json.dumps([schedule.id])` → `"[2]"` → `literal_eval` 得到 **list** `[2]`
→ 因为不是 tuple → 被包成 `([2],)` → `scheduled_run` 收到的是**列表 `[2]` 而不是 int `2`**。

**修法**：`args = str((schedule.id,))` → `"(2,)"` → `literal_eval` → `(2,)`（是 tuple）→ 直接展开 → 收到 int `2`。

同时给 `scheduled_run` 加防御：`if isinstance(schedule_id, (list, tuple)): schedule_id = schedule_id[0]`。

**为什么单测完全测不出来**：单测直接 `scheduled_run(sched.id)` 传的是 int，
**根本没有经过 django-q2 的 args 解析这一层**。只有真跑才暴露。
→ 回归防护：单测断言 `ast.literal_eval(obj.args) == (sched.id,)`（断言是 **tuple** 不是 list）。

**这一条是本阶段最有价值的教训**：Phase 1.5 的三个真 bug（Bug 4 cluster / Bug 5 save / Bug 6 args）
**全部是单测全绿、只有真跑才暴露**的。详见 §6.4。

## 6.4 阶段小结：三个真 bug 的共同点

| # | 现象 | 单测为什么测不到 | 真跑为什么能测到 |
|---|---|---|---|
| Bug 4 | `Schedule.cluster` 不匹配 → 定时任务永远不触发 | 单测只断言"Schedule 建好了"，没断言"它会被执行" | 真等到 cron 到点，看有没有产物 |
| Bug 5 | `save(update_fields=)` 在行被删时抛 DatabaseError → 卡 running | 单测里 task 不会被并发删 | E2E 清理时删了正在跑的 task |
| Bug 6 | `args` 是 list 不是 tuple → 目标函数收到 `[2]` | 单测直接调函数，绕过了 django-q2 的 args 解析 | 真跑由 scheduler 投递，走了完整解析链 |

**共同点**：三个都在「**中间层**」——
- django-q2 的 **cluster 匹配**（我以为写什么都行）
- Django ORM 的 **save(update_fields) 边界**（行不存在时）
- django-q2 的 **args 解析规则**（tuple vs list）

单测直接调业务函数，**天然绕过所有中间层**。
→ 纪律：**凡是"通过框架/中间件/调度器触发"的路径，必须有一条真跑的 E2E**，
断言要落在**产物**上（"任务跑成功了"），而不是"配置写对了"。

## 7. 关联

- `docs/changelogs/2026-10-29_raccoonx-inspection-capability-inventory.md`（能力盘点 + 鉴权分层实测 + 补齐清单 B1~B7）
- `docs/changelogs/2026-10-29_raccoonx-phase1-implementation.md`（Phase 1 实施 + §16 验证证据）
- `docs/designs/2026-10-28_raccoonx-integration-design-v2.md` §1.1 决策 / §4.6 定时配置 / §3.11 通知
