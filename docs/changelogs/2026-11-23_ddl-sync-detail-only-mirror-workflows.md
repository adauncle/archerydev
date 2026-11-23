# 源工单详情页的跨库同步块 —— 只展示真正生成了镜像工单的条目

> **日期**：2026-11-23
> **发现场景**：产品负责人看生产工单 #5113 详情页，发现「📡 DDL 跨库同步 - 已配置」块
>   里列了 4 条「未生成镜像工单 · 状态 [跳过] · 原因 ... · 表 xxx」——
>   4 条**全是跳过的**，一条镜像工单都没有，整块是纯噪音
> **需求原话**：**「原来的逻辑是只有生成镜像工单的才会显示，所以不会触发镜像工单的不需要展示」**
> **性质**：**纯展示层过滤** —— 同步判定、白/黑名单、镜像工单生成逻辑一行未动

## 1. 现象

生产工单 #5113 详情页（`/detail/5113/`）：

```
📡 DDL 跨库同步 - 已配置   [已判定]
本工单已配置跨库同步, 共 4 条同步判定, 其中 0 条已生成镜像工单:
  • 未生成镜像工单 · 状态 [跳过 (...)] · 原因 Doris 侧只同步 ADD COLUMN 与 DELETE, 该语句已跳过 · 表 accesscard_obuinfo
  • 未生成镜像工单 · 状态 [跳过 (...)] · 原因 ... · 表 accesscard_cardaccount
  • 未生成镜像工单 · 状态 [跳过 (...)] · 原因 ... · 表 accesscard_obuinfo
  • 未生成镜像工单 · 状态 [跳过 (...)] · 原因 ... · 表 accesscard_cardaccount
```

这 4 条是 **4 条 UPDATE**（Doris 放行矩阵只放行 ADD COLUMN + DELETE，跳过符合设计），
**没有一条生成了镜像工单** —— 整块信息对 DBA 零价值。

## 2. 根因 —— 不是 E8 引入的，是 view 层一直塞多了

### 2.1 原始设计：这块**只列镜像工单**

`git show 3bedc36:sql/templates/detail.html`（E8 之前）：

```django
{% for h in ddl_sync_as_source %}
<li>
    镜像工单
    <a href="/detail/{{ h.target_workflow_id }}/" target="_blank">
        wf#{{ h.target_workflow_id }} ({{ h.target_workflow.workflow_name }})
    </a>
    → <code>{{ h.target_workflow.instance.instance_name }} / {{ h.target_workflow.db_name }}</code>
    · 状态 ...
    · 表 <code>{{ h.table_name }}</code>
</li>
{% endfor %}
```

**模板无条件渲染 `wf#{{ h.target_workflow_id }}`** —— 没有 else 分支、没有「未生成镜像工单」。
设计前提（2026-09-02 W1-D4 §2.2 / D18）就是：**这个块列的是镜像工单，每行必有镜像工单**。

### 2.2 真正的 bug 在 view 层

`sql/views.py` 把**所有** history 行（含 `skipped` / `target_workflow=None`）都塞进 context：

```python
ddl_sync_as_source = list(
    DdlSyncHistory.objects
    .filter(source_workflow_id=workflow_id)   # ← 没有 exclude(target_workflow_id=None)
    ...
)
```

⇒ 模板拿到一批「本不该在这里」的记录。

### 2.3 E8 是在给这个 bug 打补丁（方向对，但治标）

E8（`docs/changelogs/2026-11-23_ddl-sync-detail-reason-and-table.md`）加了
`{% if h.target_workflow_id %} ... {% else %}未生成镜像工单{% endif %}` 分支，
把 `wf#None () → /` 修成「未生成镜像工单」。

⇒ **E8 修的是「怎么渲染」，E9 修的是「哪些该渲染」**。
E8 那一版对 DBA 仍然是无意义的 4 行噪音 —— 这就是本次要收掉的。

## 3. 修法

### 3.1 view 层过滤（根治）

```python
ddl_sync_as_source = list(
    DdlSyncHistory.objects
    .filter(source_workflow_id=workflow_id)
    .exclude(target_workflow_id=None)      # ← 只留真的生成了镜像工单的
    ...
)
```

**一行 query 改动**，模板自然就只看到镜像工单。

### 3.2 模板

| 项 | E8 之后 | E9 之后 |
|---|---|---|
| 每行渲染 | `{% if h.target_workflow_id %}` 分支 + else「未生成镜像工单」 | **无条件渲染**（每行必有镜像工单） |
| 文案 | `共 N 条同步判定, 其中 M 条已生成镜像工单` | `共触发 N 个镜像工单`（N 现在**确实**是镜像工单数，措辞恢复成 2026-09-02 原样且准确） |
| 徽标 | `联动中` / `已判定` | `联动中` / `已完成` / `异常`（见 §3.3） |
| 0 个镜像工单 | 仍显示整块 | **整块不显示**（`{% if ddl_sync_as_source %}` 守卫天然生效） |

### 3.3 徽标改成三态（原来只有两态，且语义不准）

过滤后块里全是镜像工单，「已判定 / 联动中」这两个词都不再贴切。改为按**镜像工单的真实状态**汇总：

| 汇总条件 | 徽标 | alert |
|---|---|---|
| 任一行 `failed` / `rolled_back` | 异常 | `alert-danger` |
| 任一行 `pending` / `syncing`（且无 failed） | 联动中 | `alert-warning` |
| 全部 `synced` | 已完成 | `alert-success` |

> 徽标状态由 view 算好放进 context（`ddl_sync_block_state`）——
> Django 模板没法做「任一行满足 X」的聚合。

### 3.4 顺带修一个会被这次改动引爆的坑：error_message 的状态守卫

过滤后，块里每一行**都有镜像工单**。而 `DdlSyncHistory.error_message` 字段有历史包袱：

- **D25 已修**（`sync_trigger.py` line 1416）：`synced` 成功联动不再写 error_message；
- **但历史行是 D25 修复（2026-09-03）之前创建的**，里面还留着
  「镜像工单 #132 status=workflow_finish → DdlSyncHistory 联动切 synced」这种**误导性文案**。

E8 的模板是 `{% if h.error_message %}` **无条件渲染**（红色）。这在 E8 之前无所谓（那些行不展示），
但 E9 之后这些**有镜像工单的历史行会被展示出来** → 那段 D25 噪声会以红色「原因」的形式糊在页面上。

⇒ 改成**按 sync_status 守卫**（与镜像工单页 `ddl_sync_as_target` 块的既有写法一致）：

```django
{% if h.error_message and h.sync_status == 'failed' or h.sync_status == 'rolled_back' or h.sync_status == 'skipped' %}
```

> ⚠ Django 模板**不支持** `in (a, b, c)` 元组语法，只能用 `or` 串起来
> （与 `detail.html` line 55 既有注释记录的是同一个坑）。

这条守卫**只影响展示**，不写库、不改任何一行 history。

## 4. 影响面（110 prod 只读实测，2026-11-23）

现网 `DdlSyncHistory` **54 行** = 有镜像工单 **34 行** + 无镜像工单 **20 行**，涉及 **45 个源工单**。

| 源工单情况 | 个数 | E9 之后 |
|---|---|---|
| 有镜像工单 | **29** | 块照常显示，**行为不变** |
| 有镜像 + 有跳过（wf#4886：2 history / 1 镜像） | **1** | 列表从 2 条 → **1 条** |
| 一条镜像工单都没有 | **15** | **整块隐藏** |

**整块隐藏的 15 个源工单**：

```
4789  4790  4822  4842  4863  4864  4896  4971  5069  5070  5080  5081  5083  5111  5113
```

> 其中 13 个是 MySQL 路线的 skipped（表在黑名单里），
> wf#5111 / wf#5113 是 Doris 路线的 skipped（UPDATE 不在放行矩阵内）。

**⚠ 不能按 status 过滤，只能按 `target_workflow_id` 过滤**：
现网有 **3 条 `failed` 状态的镜像工单**（`hly_factoring` 2 条 + `hly_whitebar` 1 条），
它们**必须继续展示** —— 那是同步失败的镜像工单，DBA 必须看见。
按 `sync_status != 'skipped'` 过滤会把它们混进来/漏掉，按 `target_workflow_id` 过滤才准确。

### 4.1 同步判定零变化

- view 只是**少取了几行历史记录**用于展示；
- `DdlSyncHistory` 表**一行未改**（不刷库、不 UPDATE）；
- 白/黑名单判定、`_should_sync`、Doris 放行矩阵、镜像工单生成逻辑 **一行未动**；
- 审计日志 `DdlSyncAuditLog` 不受影响。

## 5. 验证

### 5.1 单测（134 dev）

新增 `tests/test_ddl_sync_detail_only_mirror_workflows.py`，同时修正 E8 测试文件里
**与本次语义直接冲突的 3 个断言**（见 §6）。

| 用例 | 覆盖 |
|---|---|
| `test_view_filters_out_history_without_mirror_workflow` | ★ **真渲染**：3 条 skipped + 1 条镜像工单 → 只渲染镜像工单那条 |
| `test_render_hides_block_when_no_mirror_workflow` | ★ **真渲染**：0 个镜像工单 → 整块不出现 |
| `test_render_shows_failed_mirror_workflow` | ★ **真渲染**：failed 的镜像工单**必须**显示（徽标「异常」） |
| `test_render_synced_row_hides_d25_legacy_noise` | ★ **真渲染**：synced 行的 D25 噪声不渲染成「原因」 |
| `test_render_badge_progress_when_mirror_still_syncing` | ★ **真渲染**：徽标「联动中」+ 文案「共触发 N 个镜像工单」 |
| `test_template_has_no_not_generated_branch` | ★ 模板不再有「未生成镜像工单」else 分支，无条件渲染 wf# 链接 |
| `test_template_wording_is_mirror_workflow_count` | ★ 文案是「共触发 N 个镜像工单」，旧文案已消失 |
| `test_template_badge_has_three_states` | ★ 徽标三态（异常 / 联动中 / 已完成） |
| `test_template_error_message_guarded_by_status` | ★ error_message 按 sync_status 守卫（嵌套 if，夹在取与渲染之间） |
| `test_view_filters_and_computes_block_state` | ★ view 过滤 + 算 ddl_sync_block_state + 表名兜底仍在 |
| `test_template_has_no_assertion_literal` | ★ 模板里不许留断言要查的字面量（HTML 注释会原样输出） |
| `test_sync_logic_untouched` | ★ 同步判定零变化（放行矩阵没动） |

### 5.2 134 dev 端到端真跑

（见 §7，造真实源工单 + 真实 `DdlSyncHistory` + `DdlSyncAuditLog`，用 Django test client
打**真实路由** `/detail/<id>/`，断言渲染出来的 HTML。）

### 5.3 回归（134 dev）

（见 §7）

## 6. 与 E8 的关系（避免两份文档打架）

E8（`docs/changelogs/2026-11-23_ddl-sync-detail-reason-and-table.md`）修的是
「**渲染得对不对**」，E9 修的是「**哪些该渲染**」。

E8 的 3 个断言与 E9 直接冲突，本次同步修正：

| E8 原断言 | E9 之后 | 原因 |
|---|---|---|
| `test_template_branches_on_target_workflow`（要求模板有 if/else 分支） | 改为要求**没有** else 分支 | 分支本身就是 E9 要去掉的东西 |
| `test_template_counts_mirror_workflows_separately`（要求文案区分两种计数） | 改为要求文案是「共触发 N 个镜像工单」 | 过滤后 N 就是镜像工单数，不必再区分 |
| `test_view_provides_mirror_count_and_table_fallback`（要求 view 提供 `ddl_sync_mirror_count`） | 改为要求 view 过滤 + 表名兜底仍在 | `ddl_sync_mirror_count` 已被 `ddl_sync_block_state` 取代 |

E8 的 **D1（渲染真实原因）/ D4（表名兜底）/ 同步判定零变化** 三部分**全部保留有效**，
只是 D1 的渲染条件收紧成「按 sync_status 守卫」（§3.4）。

## 7. 实施与验证记录

### 7.1 改动文件

| 文件 | 改动 | 行尾 |
|---|---|---|
| `sql/views.py` | `ddl_sync_as_source` 加 `.exclude(target_workflow_id=None)`；`ddl_sync_mirror_count` → `ddl_sync_block_state`（三态汇总） | LF |
| `sql/templates/detail.html` | 去 else 分支 / 文案 / 徽标三态 / error_message 状态守卫 | CRLF |
| `tests/test_ddl_sync_detail_only_mirror_workflows.py` | 新增 12 项 | LF |
| `tests/test_ddl_sync_detail_reason_and_table.py` | 与新语义冲突的 3 个断言同步修正 | LF |

> 两个源文件行尾不同（views.py=LF / detail.html=CRLF），补丁脚本**分别二进制处理**，
> 改完复核行尾没被静默转换（`detail.html CRLF=2101 bareLF=0`）。

### 7.2 单测（134 dev）

| 用例组 | 结果 |
|---|---|
| **E9 新增** `tests/test_ddl_sync_detail_only_mirror_workflows.py`（12 项） | ✅ **12 passed** |
| **E8 改后** `tests/test_ddl_sync_detail_reason_and_table.py`（17 项） | ✅ **17 passed** |
| **ddl_sync 全量** | ✅ **173 passed**（原 161 + E9 新增 12） |

E9 的 12 项里有 **5 项是真渲染**（Django test client 打真实路由 `/detail/<id>/`，
断言渲染出来的 HTML），不是源码级字符串检查：

| 用例 | 覆盖 |
|---|---|
| `test_view_filters_out_history_without_mirror_workflow` | ★ 3 条 skipped + 1 条镜像工单 → 只渲染镜像工单那条 |
| `test_render_hides_block_when_no_mirror_workflow` | ★ 0 个镜像工单 → 整块不出现 |
| `test_render_shows_failed_mirror_workflow` | ★ failed 的镜像工单**必须**展示 |
| `test_render_synced_row_hides_d25_legacy_noise` | ★ synced 行的 D25 噪声不渲染成「原因」 |
| `test_render_badge_progress_when_mirror_still_syncing` | ★ 徽标「联动中」 |

### 7.3 134 dev 端到端真跑（30/30）

脚本 `scripts/_doris_p2_e9_drill.py`。造**真实**源工单 + 镜像工单 + `SqlWorkflowContent`
+ `WorkflowAudit` + `DdlSyncHistory`，用 Django test client 打**真实路由** `/detail/<id>/`，
断言渲染出来的 HTML。

| 场景 | 断言 | 结果 |
|---|---|---|
| **A** 4 条全 skipped（生产 wf#5113 形态） | 详情页 HTTP 200 | ✅ |
| | **整块不显示**（一条镜像工单都没有） | ✅ 渲染结果里根本没有这块 alert |
| | 跳过原因不渲染 / 不出现 `wf#None` | ✅ |
| **B** 1 条 syncing（有镜像工单）+ 1 条 skipped | 块显示了 + 镜像工单链接 + 目标实例/库 | ✅ |
| | **跳过的那条不展示** / 跳过原因不渲染 | ✅ |
| | 文案「共触发 **1** 个镜像工单」+ 徽标「联动中」 | ✅ |
| **C** failed 的镜像工单 | 显示 + 表名 + **失败原因** + 徽标「**异常**」 | ✅ |
| **D** synced 的镜像工单（error_message 带 D25 前的噪声） | 显示 + **噪声没渲染成「原因」** + 徽标「**已完成**」 | ✅ |
| **E** 抽查其它 3 个工单页 | 都 HTTP 200（没被改坏） | ✅ |
| **F** 同步判定零变化 | UPDATE 仍 unsupported / 跳过原因没变 / kind 仍是 other | ✅ |
| **G** 清理演练产物 | 工单已删 / history 回到基线 16 / 工单数回到基线 128 | ✅ |

**通过 30 / 30**

场景 A 的渲染结果（整块不存在）：

```
(块不存在 —— 整块没渲染)
```

场景 B 的渲染结果（只有镜像工单那条）：

```html
<div class="alert alert-warning" style="margin-top: 10px;">
<strong>📡 DDL 跨库同步 - 已配置</strong>
&nbsp; <span class="label label-warning">联动中</span>
本工单已配置跨库同步, 共触发 <strong>1</strong> 个镜像工单:
  镜像工单 wf#10157 ([镜像] [e9-drill-B] 有镜像工单)
  → 测试 MySQL 8.0 / archery_history
  · 状态 [同步中 (镜像工单已生成, 还没执行)]
  · 表 accesscard_cardaccount
</div>
```

### 7.4 回归（134 dev）

- **ddl_sync 相关全量**：**173 passed**
- **全仓**：见 §7.5

### 7.5 全仓回归（134 dev）

- **623 passed / 7 failed / 11 deselected**（`--deselect tests/test_sql_inspect_tasks.py`）
- 7 个 failed 全在 `tests/test_dingtalk_oa_integration.py` 与 `tests/test_dingtalk_person_notifier.py`，
  报错是 `ext_group_dingtalk_auditor` 外键 1452 —— **钉钉 OA 线既有测试夹具 bug**，
  与本次改动无关，与 E6 / E8 基线记录的完全同款 7 条
- 数字对账：E8 基线 611 + 本次新增 12 = **623**，完全吻合

## 8. 110 prod 上线记录（2026-11-23）

| 项 | 内容 |
|---|---|
| 授权 | 产品负责人当轮明确点头「确认推 110 prod 并复验」 |
| 改动文件 | `sql/views.py` / `sql/templates/detail.html`（**2 个**） |
| 数据库迁移 | 无（本次不改 model） |
| 上线前 md5 | `views.py bed52fc0e637…` / `detail.html 89816972de7f…` |
| 上线后 md5 | `views.py 81340117e79e…` / `detail.html edbaab88b90c…`（== 仓库一致） |
| 备份锚点 | `_bak_doris_sync_e9_20261123/`（上线前原文件，md5 == 上线前基线） |
| 权限 | `archery:archery` 664（与现网原有保持一致） |
| 服务重启 | `archery-v114-gunicorn` + `archery-v114-qcluster` **两个都重启** → 均 active |
| 回滚方式 | 从 `_bak_doris_sync_e9_20261123/` 覆盖回 2 个文件 → 重启两个服务 |

### 8.1 上线后复验（20/20）

对照**上线前落盘的基线** `/tmp/_e9_baseline.json`（不是现读现比）：

| 断言 | 结果 |
|---|---|
| 文件 md5 已变化（2 个文件逐个） | ✅ |
| DB 计数：库对 21 / Doris 库对 2 / 清单 1666 / history 54 / 审计日志 13 / 镜像工单 34 / 工单 5106 / Doris 镜像工单 0 | ✅ 全部逐项相等 |
| **逐库对明细**（名 / 白 / 黑 / history，21 个库对逐项） | ✅ 全部相等 |
| E9: 一条镜像工单都没有的源工单 → **整块不出现**（wf#4789） | ✅ 上线前块在 → 上线后块不在 |
| E9: 混合工单 → 块出现 + 计数是镜像工单数 1（wf#4886） | ✅ |
| E9: failed 镜像工单 → 显示且徽标「异常」（wf#4966） | ✅ |
| E9: 多镜像工单 → 计数 4（wf#4821） | ✅ |
| E9: 4 个代表性工单整页不出现 `wf#None` / 「未生成镜像工单」/「(未识别)」 | ✅ 各 0 命中 |

> 复验脚本 `scripts/_doris_p2_e9_prod_verify.py` **全程只读**：只做 SELECT + 渲染页面。
> 代表性工单由脚本**自动挑**（按「全 skipped / 混合 / failed / 多镜像」四类特征），
> 不写死工单号。

### 8.2 真实 HTTP（打运行中的 gunicorn，12/12）

不是 Django test client，是**真的打** `http://127.0.0.1:9123/detail/<id>/`：

| 断言 | 结果 |
|---|---|
| wf#5113（4 条全 skipped）→ **整块不出现** | ✅ 0 命中（页面 98954 字节） |
| wf#4886 → 文案「共触发 **1** 个镜像工单」+ 镜像工单链接 `wf#4894` + 徽标「联动中」 | ✅（页面 105766 字节） |
| wf#4821 → 文案「共触发 **4** 个镜像工单」 | ✅（页面 104467 字节） |
| wf#5113 / wf#4886 整页不出现「未生成镜像工单」/ `wf#None` | ✅ 各 0 命中 |
| 抽查 /detail/5104/ 5103/ 5102/ 未被改坏 | ✅ 三个都 HTTP 200 |

> 验证脚本 `scripts/_e9_http_final.py`：**不往 110 prod 传任何文件**，
> 远端命令整条内联（curl 落 /tmp 临时文件 → grep 文件直查 → 用完即删）。

### 8.3 服务健康

| 检查 | 结果 |
|---|---|
| `systemctl is-active` gunicorn / qcluster | ✅ active / active |
| gunicorn 启动时刻 vs 文件落地时刻 | ✅ 13:45:32 > 13:45:21（**重启在文件落地之后**） |
| 重启后 gunicorn 日志 | ✅ 无 Traceback（唯一 3 条 ERROR 是重启时的 SIGTERM，属正常） |
| 现网 2 个文件 md5 vs 仓库 | ✅ 逐个一致 |

### 8.4 清理

110 prod `/tmp` 下本轮的 3 个临时脚本 + session cookie + 基线 JSON 已删除
（只删自己产生的非数据残留）；回滚锚点 `_bak_doris_sync_e9_20261123/` **保留**。

## 9. 关联文件

- `sql/views.py` —— `ddl_sync_as_source` 过滤 + `ddl_sync_block_state` 汇总
- `sql/templates/detail.html` —— 去 else 分支 / 文案 / 徽标三态 / error_message 守卫
- `tests/test_ddl_sync_detail_only_mirror_workflows.py` —— E9 新增单测
- `tests/test_ddl_sync_detail_reason_and_table.py` —— E8 里与新语义冲突的 3 个断言同步修正
- `scripts/_doris_p2_e9_impact.py` —— 110 prod 只读影响面量化
- `scripts/_doris_p2_e9_prod_verify.py` —— 110 prod 只读复验（20/20，对照上线前基线）
- `scripts/_e9_http_final.py` —— 110 prod 真实 HTTP 验证（12/12，远端命令内联不传文件）
- `scripts/_doris_p2_e9_drill.py` —— 134 dev 端到端真跑演练（30/30，5 个场景）
- `scripts/_patch_e9_detail.py` —— 二进制精确替换补丁（命中数断言 + 行尾复核）
- `docs/changelogs/2026-11-23_ddl-sync-detail-reason-and-table.md` —— E8（渲染层 4 处展示修）
