# 修复：批量体检「资源组下拉恒空」+ 同源的钉钉群通知静默失效

日期：2026-10-29
类型：缺陷修复（bugfix）
范围：`sql/extensions/sql_inspect/`（扩展内，不改上游文件）
发现人：产品负责人（浏览器实测截图）
关联：Phase 1.5 `docs/changelogs/2026-10-29_sql-inspect-phase15-capability-gap-fill.md`（B2 批量体检）
前一提交：Phase 2 `d741e79`

---

## 1. 症状

产品负责人在巡检任务列表页点「批量体检」，弹出框里：

- **资源组下拉只有「请选择资源组」一项**，没有任何资源组
- 下面那个「将被巡检的实例」框只有一个静态占位符 `——`（模板写死的，选组后才填）

即：**批量体检这个功能完全用不了**。

产品负责人原话：「资源组是否调用的 archery 资源组」→ 是，应该用 Archery 上游的 `ResourceGroup`。

---

## 2. 根因

### 2.1 直接根因：把 M2M 当成了 FK

上游 `sql/models.py:250-252`：

```python
class Instance(models.Model):
    ...
    resource_group = models.ManyToManyField(
        ResourceGroup, verbose_name="资源组", blank=True
    )
```

**`Instance` 与 `ResourceGroup` 是 ManyToManyField —— `Instance` 上根本没有 `group_id` 属性。**

134 dev 实测：

```
Instance 字段里含 'group' 的: ['resource_group']
hasattr(instance, 'group_id') = False
```

而 `views.py` 的资源组反推算法假设它是 FK：

```python
visible = list(instances)
group_ids = {i.group_id for i in visible if getattr(i, "group_id", None)}   # ← 恒空
```

`getattr(i, "group_id", None)` 因为属性不存在而**每次都返回 `None`** → 集合恒空 →
`if group_ids:` 恒假 → `resource_groups` 恒为 `[]` → **下拉恒空**。

### 2.2 为什么单测没抓到：**这条路径从来没被断言过**

Phase 1.5 的测试**本身用的是真实模型对象**（`_mk_instance()` 里 `inst.resource_group.set([group])`），
所以问题不在 mock 形状上。真正的缺口是**覆盖盲区**：

| 被测的 | 走的代码路径 | 结果 |
|--------|-------------|------|
| `test_api_batch_start_admin_sees_all` | `api_batch_start` → `group.instance_set` | ✅ M2M 反向访问器**本来就能用**，所以测试通过 |
| `test_api_batch_start_restricted_user_only_own_instances` | 同上 | ✅ 同上 |
| **`task_list` 的 `resource_groups` 上下文** | **无任何测试** | ❌ **完全没测** |

也就是说：**「资源组下拉怎么来的」这条路径一次都没被断言过**，
而测试全都在断言另一条（能工作的）路径 `group.instance_set`。
一个恒空的下拉 + 一套全绿的测试 —— 两者并不矛盾。

> **教训**：同一个功能的**多条代码路径要分别断言**。
> 尤其当"填下拉"和"提交"是两条独立实现时（一个在 view 里渲染、一个在 API 里查库），
> 只测后者会漏掉前者。
> 本次修复补了 4 项断言（见 §5.1），专门盯下拉这一侧。

### 2.3 134 dev 实测对照（同一份数据，两种算法）

| 算法 | 得到的 group_ids | 下拉项数 |
|------|------------------|---------|
| 旧（`getattr(i,'group_id')`） | `set()` | **0** |
| 新（M2M `i.resource_group.all()`） | `[6, 8, 9, 22, 23, 25, 29, 30]` | **8** |

admin 可见 3 个实例，分布在 8 个资源组里（一个实例可属多个组）：

```
gid=6  prod core for etc 日常        -> ['tmp_probe_inst']
gid=8  pod core for archery          -> ['archery']
gid=9  prod core for etc DML上线      -> ['tmp_probe_inst']
gid=22 prod core for 历史库           -> ['archery', '测试 MySQL 8.0']
gid=23 prod core for etc DDL 上线     -> ['tmp_probe_inst']
gid=25 测试组                        -> ['archery', '测试 MySQL 8.0']
gid=29 sqli_e2e_group                -> ['archery', 'tmp_probe_inst', '测试 MySQL 8.0']
gid=30 e2e_inspect_group             -> ['archery']
```

---

## 3. 影响面：同一根因共 **2 处**

### 影响 1 · 资源组下拉恒空（用户报的这个）

`views.py::task_list`。功能完全不可用。

### 影响 2 · 钉钉群通知静默失效（未被发现的隐藏 bug）

`services/notify.py::_resource_group_of` 用了**完全相同**的错误写法：

```python
group_id = getattr(instance, "group_id", None)      # ← 恒 None
if not group_id:
    return None
return ResourceGroup.objects.filter(group_id=group_id).first()
```

后果：**批量体检 / 定时巡检完成后，钉钉群通知一律发不出去**。

表现极具迷惑性 —— 日志里打的是
`"资源组没配钉钉 webhook, 跳过群通知 task=%s"`，
读起来像是「这个组没配 webhook」，**实际是「压根没找到组」**。

134 dev 实测：`gid=22 prod core for 历史库` **配了 webhook** 且包含 `archery` 实例 ——
修好后这条通知才能真正发出去。

### 未受影响（已核对）

| 位置 | 为什么没事 |
|------|-----------|
| `views.py::api_batch_start` 的 `group.instance_set` | M2M 反向访问器默认名就是 `<model>_set` = `instance_set`，**实测可用**（gid=22 → `[(1,'archery'), (2,'测试 MySQL 8.0')]`） |
| `views.py::api_batch_start` 的 `ResourceGroup.objects.filter(group_id=...)` | `group_id` 是 `ResourceGroup` 的**主键**，这里用得对 |
| 定时巡检 B1 | 按**实例 ID** 选实例，不走资源组 |
| Phase 2 趋势 / 指标采集 | 不涉及资源组关系 |

---

## 4. 修法

### 4.1 `views.py::task_list`

改成走 M2M 反向关系，并用 `prefetch_related` 避免 N+1：

```python
visible = list(instances.prefetch_related("resource_group"))
group_map = {}
for inst in visible:
    for grp in inst.resource_group.all():
        group_map.setdefault(grp.group_id, []).append(
            {"id": inst.id, "name": inst.instance_name}
        )
resource_groups = [
    {"group_id": grp.group_id, "group_name": grp.group_name,
     "instances": group_map[grp.group_id]}
    for grp in ResourceGroup.objects.filter(
        group_id__in=list(group_map.keys()), is_deleted=0,
    ).order_by("group_name")
]
```

**保持原设计口径不变**：仍只列「当前用户可见实例所属的资源组」，
不列空组、不越权 —— 提交时后端还会再用可见实例做一次交集。

### 4.2 `services/notify.py::_resource_group_of`

一个实例可能属于**多个**资源组（134 上 `archery` 实例就属于 5 个），
所以不能只取第一个 —— 要取**第一个配了钉钉 webhook 的组**：

```python
groups = instance.resource_group.filter(is_deleted=0).order_by("group_id")
for grp in groups:
    if grp.ding_webhook:
        return grp
return groups.first()
```

### 4.3 `services/perm_guard.py` 注释纠偏

原注释写 `ResourceGroup.users ←→ ResourceGroup.instance ←→ Instance` 容易被误读成 FK，
改为明确标注 **M2M**，并把「`Instance` 上没有 `group_id` 属性」这条坑写在最显眼处，避免下一个人再踩。

### 4.4 顺带加固：批量体检弹窗渲染 `{% csrf_token %}`

真跑时发现 `task_list.html` / `_batch_modal.html` **都不渲染 `{% csrf_token %}`**，
Django 因此不会在该页面下发 `csrftoken` cookie；而 `inspect.js::sqlinsCsrf()` 恰恰从 cookie 取 token。

那个 cookie 实际上是从**登录页**带下来的（登录页有 `{% csrf_token %}`）—— 真实浏览器登录过所以有，
但这不是本页面的**自我保证**（实测：已登录访问 `/login/` 会重定向到不渲染 token 的 `/index/`）。

→ 在批量体检弹窗里渲染 `{% csrf_token %}`，让每个访问本页的人都拿到/刷新 cookie。

---

## 5. 验证

| 层级 | 内容 | 结果 |
|------|------|------|
| 单测（新增） | 用**真实 `Instance` 模型对象**测资源组反推 / 群通知取组 | 见 §5.1 |
| 全量回归 | `sql_inspect` 全套必须全绿 | 见 §5.2 |
| 134 dev 真跑 | 浏览器点开批量体检 → 下拉有组 → 选组 → 列出实例 → 真发起批量 → 任务落库 | 见 §5.3 |
| 无残留核对 | 巡检项 / 基线 / 资源组数据未被改坏 | 见 §5.4 |
| 110 prod | **零改动**（本轮不动 110） | ✅ |

### 5.1 新增单测（8 项）

`tests/test_sql_inspect_views.py` 补 **4 项**（专盯下拉这一侧）+ `tests/test_sql_inspect_phase15.py` 补 **4 项**（取组与通知）：

**`test_sql_inspect_views.py`**
1. `test_task_list_dropdown_has_resource_group` —— 下拉里有该组 + 对应 option value
2. `test_task_list_dropdown_only_visible_instances_groups` —— 只列可见实例所属的组
3. `test_task_list_dropdown_instance_in_multiple_groups` —— 一实例属多组 → 每组下都列出
4. `test_task_list_dropdown_skips_deleted_group` —— `is_deleted=1` 的组不出现

**`test_sql_inspect_phase15.py`**
5. `test_resource_group_of_finds_m2m_group` —— 走 M2M 能查到组
6. `test_resource_group_of_prefers_group_with_webhook` —— 多组时取配了 webhook 的那个
7. `test_resource_group_of_none_when_no_group` —— 无组时返回 None 而不是抛异常
8. `test_notify_group_message_reaches_ding_when_webhook_set` —— 配了 webhook → 群通知真的发出去

全部用**真实模型对象**（`Instance` / `ResourceGroup` 真建，M2M 用 `.set()` / `.add()`），
不用手搓形状自洽的假对象 —— 手搓假对象会把 bug 一起 mock 掉。

### 5.2 全量回归

见 §6 实际执行记录。

### 5.3 134 dev 真跑

见 §6 实际执行记录。

### 5.4 无残留核对

见 §6 实际执行记录。

---

## 6. 实际执行记录

### 6.1 单测

| 文件 | 结果 |
|------|------|
| `tests/test_sql_inspect_views.py` | **21 passed**（原 17 + 新增 4 项下拉断言） |
| `tests/test_sql_inspect_phase15.py` | **45 passed**（原 41 + 新增 4 项取组断言） |
| `sql_inspect` 全量 | **246 passed, 77 deselected**（修复前 238 → +8） |

新增 8 项断言：

| # | 测试 | 断言点 |
|---|------|--------|
| 1 | `test_task_list_dropdown_has_resource_group` | 下拉里有 `si_rd_group (1 个实例)` + 对应 option value |
| 2 | `test_task_list_dropdown_only_visible_instances_groups` | 只列**可见实例所属**的组；别人的组不下拉 |
| 3 | `test_task_list_dropdown_instance_in_multiple_groups` | 一实例属多组 → 每组下都列出 |
| 4 | `test_task_list_dropdown_skips_deleted_group` | `is_deleted=1` 的组不出现 |
| 5 | `test_resource_group_of_finds_m2m_group` | `_resource_group_of` 走 M2M 能查到组 |
| 6 | `test_resource_group_of_prefers_group_with_webhook` | 多组时取**配了 webhook 的那个** |
| 7 | `test_resource_group_of_none_when_no_group` | 无组时返回 None 而不是抛异常 |
| 8 | `test_notify_group_message_reaches_ding_when_webhook_set` | 配了 webhook → 群通知**真的发出去**（桩住 `MsgSender` 断言收到） |

### 6.2 A/B 对照（证明因果，不是碰运气）

在 134 dev 上把 `views.py` **临时改回旧版写法**再跑同一批测试：

```
A: 旧版写法 (M2M 当 FK)
   FAILED test_task_list_dropdown_has_resource_group
   FAILED test_task_list_dropdown_only_visible_instances_groups
   FAILED test_task_list_dropdown_instance_in_multiple_groups
   退出码 = 1   ← 测试确实抓到了 bug ✅

B: 还原修复版
   ....  [100%]
   退出码 = 0   ← 修复后通过 ✅
```

第 4 项（已删除的组不出现）在旧版也 PASS —— 符合预期，旧版是「什么都不出现」，该断言天然成立。

### 6.3 134 dev 真实跑

**A. 浏览器端（真实 session）**

| 步骤 | 结果 |
|------|------|
| 点「批量体检」 | 弹窗打开，资源组下拉 **8 项**（修复前 **0 项**） |
| 下拉内容 | `e2e_inspect_group(1)` / `pod core for archery(1)` / `prod core for etc DML上线(1)` / `prod core for etc DDL 上线(1)` / `prod core for etc 日常(1)` / `prod core for 历史库(2)` / `sqli_e2e_group(3)` / `测试组(2)` |
| 与探针算法逐项比对 | **完全一致**（8 个组，实例归属一一对应） |
| 选 `e2e_inspect_group` | 下方实例预览列出 `· archery` ✅ |

**B. 真实 HTTP 端到端**

浏览器端的「开始批量体检」用了原生 `confirm()`，自动化点击会被弹窗挡住（Playwright 默认自动 dismiss），
所以端到端改走**真实 HTTP 请求**（同一套 Django 中间件栈：session 认证 → CSRF → perm 装饰器 → 资源组解析 → 建任务 → 通知派发）：

```
GET  /sql_inspect/task_list/            -> 200, 下拉 8 个 option
POST /sql_inspect/api/batch_start/
     group_id=30                         -> 200
     {"status":0,"msg":"已提交 1 个巡检任务",
      "data":{"created":[35],"skipped":[],"count":1}}
```

**C. 任务落库**

```
id=35  source=batch  inst=archery  status=success  score=72
       created_at=2026-10-30 08:40:29.97 → finished_at=08:40:35.18  (duration=5s)
       raccoonx_task_id=8b151f36  inspector_token=archery-35  error_message=''
```

日志对应：

```
tasks.py:329  巡检结果落库 task=35 报告=MySQL巡检报告_API-archery-35_20261030_084030.docx issue=5 (高3 中1 低1 提示0)
tasks.py:337  自算索引建议 task=35 建议=1 跳过=49
tasks.py:350  资源水位采集完成 task=35 metric=181
notify.py:114  资源组没配钉钉 webhook, 跳过群通知 task=35
notify.py:134  用户 archery 没有 ding_user_id, 跳过个人通知
```

**D. 零对外消息（重要）**

134 dev 上 11 个资源组配的都是**真钉钉 webhook**（同一个群，token `ff6bc4…`），
批量/定时巡检完成后会**真的往那个群推消息** —— 那是外部可见动作，不能擅自发。

所以真跑前**临时清空** gid=22 `prod core for 历史库` 的 webhook，跑完**原样恢复**：

```
恢复前: gid=22 webhook='' (原值存 /tmp/_group22_webhook_backup.txt)
恢复后: gid=22 webhook 与原值一致 ✅  (原值长度=114, 现值长度=114)
        全部 11 个非空 webhook token 均为 ff6bc4 ✅
```

加上 admin 账号 `ding_user_id` 为空（个人通知本来就会跳过）→ **整个真跑过程零对外消息**。

> 注：`notify.py:114` 那句「资源组没配钉钉 webhook, 跳过群通知」在修复前后**长得一样**但含义不同 ——
> 修复前是「压根没找到资源组」，修复后是「找到了，但该组没配 webhook」。修好后日志措辞才名副其实。

### 6.4 顺带加固：CSRF token 自给自足

真跑时发现一个**没爆但很脆**的依赖：

- `task_list.html` / `_batch_modal.html` **原本都不渲染 `{% csrf_token %}`** →
  Django 不会在这个页面下发 `csrftoken` cookie
- 批量提交靠 `inspect.js::sqlinsCsrf()` 从 **cookie** 取 token
- 那个 cookie 其实是从**登录页**带下来的（登录页有 `{% csrf_token %}`）——
  真实浏览器登录过所以有，但**这不是本页面的自我保证**
- 实测：已登录状态访问 `/login/` 会**重定向**到 `/index/`，而 `/index/` 不渲染 csrf_token → cookie 拿不到

**修法**：在批量体检弹窗里渲染 `{% csrf_token %}` → 每个访问本页的人都会拿到/刷新 cookie，
提交不再依赖登录态的副作用。

验证（加固后，去掉了"先 GET 登录页取 cookie"那一步）：

```
GET /sql_inspect/task_list/ -> 200 | 直接拿到 csrftoken cookie: True
POST /sql_inspect/api/batch_start/ -> 200 {"created":[36],"count":1}
```

### 6.5 无残留核对

| 项 | 结果 |
|---|---|
| 资源组表 | 19 条，未增未删未改（除临时清空/恢复的 gid=22 webhook） |
| 全部非空 webhook | 11 个，token 全为 `ff6bc4`（原值）✅ |
| `batch` 来源巡检任务 | 2 条 —— 就是本次真跑的证据（id=35 / id=36），均为正常巡检结果，非垃圾数据 |
| 巡检项 enabled | 全库 `enabled=0` 计数 = 0（Phase 2 验收时已核对，本轮未动） |
| 基线期望值 | 未改动（本轮只读） |
| 临时脚本 | 134 `/tmp` 与本地 `scripts/` 一次性探查脚本已清理 |

### 6.6 110 prod

本轮**零改动**（只读路径都没碰）。

---

## 7. 遗留

- 上游 `Instance` 的 `resource_group` 是 M2M，**一个实例可属于多个组**；
  批量体检按组发起时，同一实例在多个组下都会被列出（这是数据模型的真实语义，不是 bug）；
  提交时按 `group_id` 取交集，不会重复建任务（`create_batch_tasks` 里有在跑任务去重）。
- 110 prod 部署 Phase 1.5 / Phase 2 时必须带这次修复，否则批量体检在生产同样不可用。
