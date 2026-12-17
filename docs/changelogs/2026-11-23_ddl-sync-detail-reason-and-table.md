# 源工单详情页的跨库同步块 —— 跳过原因被吞 / wf#None / 文案不准 / 表名「未识别」

> **日期**：2026-11-23
> **发现场景**：业务方在生产工单 #5113 详情页看到「共触发 4 个镜像工单」，但 4 条全是
>   `wf#None () → /`、状态「跳过 (白名单不含/黑名单含, 不生成镜像工单)」、表「(未识别)」
> **影响面**：**所有源工单详情页的跨库同步块**（19 个 MySQL 库对 + 2 个 Doris 库对，
>   生产已有 58 条 DdlSyncHistory 记录会命中）
> **性质**：**纯展示层缺陷**，不产生错数据、不影响同步判定（白/黑名单判定逻辑一行未动）

## 1. 现象

生产工单 #5113 详情页（`/detail/5113/`）的「📡 DDL 跨库同步 - 已配置」块：

```
本工单已配置跨库同步, 共触发 4 个镜像工单:
  • 镜像工单 wf#None () → /   · 状态 跳过 (白名单不含/黑名单含, 不生成镜像工单) · 表 (未识别)
  • 镜像工单 wf#None () → /   · 状态 跳过 (白名单不含/黑名单含, 不生成镜像工单) · 表 (未识别)
  • 镜像工单 wf#None () → /   · 状态 跳过 (白名单不含/黑名单含, 不生成镜像工单) · 表 (未识别)
  • 镜像工单 wf#None () → /   · 状态 跳过 (白名单不含/黑名单含, 不生成镜像工单) · 表 (未识别)
```

DBA 看到的是 4 条「不认识的东西」，既不知道**为什么**跳过，也不知道涉及**哪张表**。

### 1.1 先澄清：这不是 E6 修复失效

#5113 的原始 SQL（脱敏版）是 **4 条 UPDATE**（不是 DELETE、不是 ALTER）：

```sql
-- 审批编号：202601010000000000003,测试员提交的数据调用、优化;各位好！……望审批人通过为感！
update accesscard_cardaccount set vehicle_id = 900000000000000101 where id = 9000000000000000102;
update accesscard_obuinfo      set vehicle_id = 900000000000000101 where id = 9000000000000000103;
update accesscard_cardaccount set vehicle_id = 900000000000000104 where id = 9000000000000000105;
update accesscard_obuinfo      set vehicle_id = 900000000000000104 where id = 9000000000000000106;
```

Doris 放行矩阵只放行 `ADD COLUMN` + `DELETE`（Phase 1 设计时定的），
**UPDATE 一律 skipped 是符合设计的**。

且这 4 条 history（id=55~58）的 `created_at = 2026-11-23 11:01:11`，
在 E6 修复上线（10:52 重启）**之后** —— 说明这 4 条就是新代码产生的，
新代码对这段 SQL 拆出 4 条语句、kind 全是 `other`，与生产 4 条 history 完全对上。

⇒ **E6 修复是生效的**，本截图暴露的是**另一个层面的缺陷（展示层）**。

## 2. 根因（4 处）

### 2.1 D1 —— 跳过的**真实原因被吞掉**（最严重，误导 DBA）

`sql/templates/detail.html` 渲染状态用的是：

```django
{{ h.get_sync_status_display }}
```

这是 `DdlSyncHistory.SYNC_STATUS_CHOICES` 的**固定中文描述**：
「跳过 (白名单不含/黑名单含, 不生成镜像工单)」。

而这条记录的真实原因在 `h.error_message` 里
（`Doris 侧只同步 ADD COLUMN 与 DELETE, 该语句已跳过`）—— **模板压根没渲染 error_message**。

⇒ DBA 看到「白名单不含/黑名单含」会去查白名单，
但真实原因**根本没走到名单那一步**（这次压根没到）。

### 2.2 D2 —— `wf#None () → /`

`DdlSyncHistory.target_workflow` 是 `on_delete=SET_NULL` 的 FK，
**skipped / failed 时就是 None**（没生成镜像工单）。

模板无条件渲染：

```django
wf#{{ h.target_workflow_id }} ({{ h.target_workflow.workflow_name }})
→ <code>{{ h.target_workflow.instance.instance_name }} / {{ h.target_workflow.db_name }}</code>
```

- `{{ h.target_workflow_id }}` 为 None → 渲染成字符串 **"None"** → `wf#None`
- `{{ h.target_workflow.workflow_name }}` 在 None 时**静默渲染成空串** → `()`
- 同理 `instance.instance_name` → 空 → 目标位置只剩 `/`

### 2.3 D3 —— 「共触发 N 个镜像工单」与事实不符

N 取的是 `{{ ddl_sync_as_source|length }}` = **history 记录条数**，
不是镜像工单数。#5113 这 4 条全是 skipped、`target_workflow` 全是 None，
**实际镜像工单数 = 0**，页面却说「共触发 4 个镜像工单」。

### 2.4 D4 —— 表名显示「(未识别)」

Doris 分支的 `_extract_doris_statements()` 只对 `ADD COLUMN` / `DELETE` 提取表名，
`UPDATE` / `DROP` / `INSERT` 等一律 `table=""` → history 落库 `"(未识别)"`。

`CREATE INDEX` 之前已经被补过表名（见 `2026-09-17` 的处理，注释里写着
「记成 "(未识别)" 等于没线索」），但 `UPDATE` 这类**没补**。

⇒ #5113 这 4 条明明涉及 2 张明确的表
（`accesscard_cardaccount` / `accesscard_obuinfo`），
而且这两张**都在 pair=22 的 144 张白名单里**、Doris 对应表也都存在，
页面却显示「(未识别)」。

## 3. 修法

### 3.1 D1 —— 渲染真实原因

模板在状态标签后追加 `h.error_message`（有才显示），红色标注。

### 3.2 D2 —— 按 target_workflow 有无分支渲染

```django
{% if h.target_workflow_id %}
    镜像工单 <a ...>wf#{{ h.target_workflow_id }} (...)</a> → <code>实例 / 库</code>
{% else %}
    <span class="text-muted">未生成镜像工单</span>
{% endif %}
```

### 3.3 D3 —— 文案改准 + 状态徽标按实际情况

- 文案：`共 N 条同步判定, 其中 M 条已生成镜像工单`
  （N = history 条数，M = `target_workflow_id` 非空的条数，**由 view 统计后传进 context**）
- 徽标：`联动中` → 全部跳过时改成 `已判定`，alert 由 `warning` 降为 `info`

### 3.4 D4 —— 补表名（两处，共用一套判据）

1. **写时补**（源头）：`_extract_doris_statements()` 的「其它语句」分支，
   对 `UPDATE` / `DROP TABLE` / `INSERT|REPLACE INTO` / `CREATE TABLE` 也提取表名。
   ⚠ **只影响审计展示，不影响同步判定**：这类语句 `supported=False`，
   `_should_sync` 根本不会被调用，白/黑名单判定逻辑一行未动。
2. **渲染时兜底**（历史数据）：历史 history 行的 `table_name` 已经是 `"(未识别)"`，
   存量不改库；view 渲染前用 `h.ddl_text` 在**内存里**重新解析补上
   （补在渲染前的内存里，历史数据不用刷库 —— 跟 E3 审计日志 schema 归一化同一套路）。

解析函数 `_extract_statement_table(statement, loose=False)` 放在
`sync_trigger.py`，**写时用锚定匹配（loose=False）、渲染时用行首搜索（loose=True）**：
历史脏数据里注释被劈坏后中文说明会粘在语句前面（锚定匹配不上），
行首搜索能捞回来。**同一套 regex、两种应用方式，不另写第二份规则。**

## 4. 影响面

- **只改展示层**：`sql/templates/detail.html`（模板）+ `sql/views.py`（context 统计与兜底）
  + `sql/extensions/ddl_sync/services/sync_trigger.py`（补表名，不改判定）
- **同步判定零变化**：白/黑名单判定、`_should_sync`、Doris 放行矩阵全部不动
- **历史数据零改动**：只补内存里的展示值，**不 UPDATE 任何一行 history**
- **既有 history 记录**：生产现有 58 条，其中表名为「(未识别)」的会被渲染时兜底补上

## 5. 验证

### 5.1 单测（134 dev）

新增 `tests/test_ddl_sync_detail_reason_and_table.py`（17 项），全过：

| 用例 | 覆盖 |
|---|---|
| `test_extract_table_from_update` | ★ UPDATE 表名解析 |
| `test_extract_table_from_update_with_schema` | 带 schema / 反引号 |
| `test_extract_table_from_drop` | DROP TABLE 表名解析 |
| `test_extract_table_from_insert` | INSERT / REPLACE INTO 表名解析 |
| `test_extract_table_from_create` | CREATE TABLE 表名解析 |
| `test_extract_table_returns_empty_for_unknown` | 认不出就返空 |
| `test_loose_mode_recovers_table_from_dirty_history` | ★ loose 模式能从历史脏数据捞回表名 |
| `test_doris_branch_now_fills_table_for_update` | ★ 生产 wf#5113 的 4 条 UPDATE 表名全解析出来 |
| `test_doris_branch_update_still_not_supported` | ★ 同步判定零变化（仍 unsupported） |
| `test_doris_branch_delete_and_add_column_unchanged` | DELETE / ADD COLUMN 行为不变 |
| `test_doris_branch_alter_still_fills_table` | ALTER 表名提取没被改坏 |
| `test_mysql_route_alter_extraction_unchanged` | MySQL 路线一行未动 |
| `test_template_renders_real_reason` | ★ D1：模板必须渲染 error_message |
| `test_template_no_longer_branches_on_target_workflow` | ★ D2：模板不再按 target_workflow 分支（**E9 改**） |
| `test_template_counts_mirror_workflows_only` | ★ D3：文案是「共触发 N 个镜像工单」（**E9 改**） |
| `test_template_has_no_assertion_literal` | ★ 模板里不许留 `wf#None` / `(未识别)` 字面量（见 §5.4 踩坑） |
| `test_view_filters_mirror_workflows_and_falls_back_table_name` | view 要过滤 + 做渲染前兜底（**E9 改**） |

> **E9 修订说明（2026-11-23）**：上表里标「E9 改」的 3 个用例被改名并改了断言 ——
> E9 把跨库同步块改成**只展示真的生成了镜像工单的条目**，过滤在 view 层做，
> 模板里每行必有镜像工单 ⇒ D2 的「按 target_workflow 分支」和
> D3 的「区分两种计数」都不再成立（详见
> `docs/changelogs/2026-11-23_ddl-sync-detail-only-mirror-workflows.md` §6）。
> **E8 的 D1（渲染真实原因）/ D4（表名兜底）/ 同步判定零变化 三部分全部保留有效**。

### 5.2 134 dev 端到端真跑（25/25）

脚本 `scripts/_doris_p2_e8_drill.py`。造**真实**源工单 + `SqlWorkflowContent` +
`WorkflowAudit` + `DdlSyncHistory`，用 Django test client 打**真实路由** `/detail/<id>/`，
断言**渲染出来的 HTML**。

**场景 A —— 4 条全 skipped（生产 wf#5113 的形态，`target_workflow=None`）**

渲染结果：

```
📡 DDL 跨库同步 - 已配置   [已判定]
本工单已配置跨库同步, 共 4 条同步判定, 其中 0 条已生成镜像工单:
  • 未生成镜像工单 · 状态 [跳过 (...)]
      · 原因 Doris 侧只同步 ADD COLUMN 与 DELETE, 该语句已跳过
      · 表 accesscard_x
  • ... (共 4 条)
```

| 断言 | 结果 |
|---|---|
| 详情页 HTTP 200 | ✅ |
| 渲染出真实跳过原因（D1） | ✅ |
| 整页不再出现 `wf#None`（D2） | ✅ |
| 显示「未生成镜像工单」（D2） | ✅ |
| 文案是「条同步判定」+「条已生成镜像工单」（D3） | ✅ |
| 旧的错误文案「共触发 N 个镜像工单」已消失（D3） | ✅ |
| 徽标是「已判定」而不是「联动中」（D3） | ✅ |
| 表名不再显示「(未识别)」，是真实表名（D4） | ✅ |
| 计数正确 —— 4 条判定 / 0 条镜像工单 | ✅ |

**场景 B —— 1 条 syncing（有镜像工单）**

```
📡 DDL 跨库同步 - 已配置   [联动中]
本工单已配置跨库同步, 共 2 条同步判定, 其中 1 条已生成镜像工单:
  • 未生成镜像工单 · 状态 [跳过 (...)] · 原因 Doris 侧只同步 ... · 表 accesscard_obuinfo
  • 镜像工单 wf#10154 ([镜像] ...) → doris / ods · 状态 [同步中 (...)] · 表 accesscard_cardaccount
```

| 断言 | 结果 |
|---|---|
| 有镜像工单时显示 `wf#` 链接 | ✅ |
| 显示目标实例 / 库 | ✅ |
| 整页不再出现 `wf#None` | ✅ |
| 计数正确 —— 2 条判定 / 1 条镜像工单 | ✅ |
| 徽标是「联动中」 | ✅ |
| 跳过那条也显示真实原因 + 「未生成镜像工单」 | ✅ |
| 历史「(未识别)」行被渲染前兜底补成真实表名 | ✅ |

**同步判定零变化**（S3）：UPDATE 仍 `unsupported`、跳过原因不变、`kind` 仍是 `other`。

**清理**：演练工单 / content / audit / history / 库对全清干净 ——
history 16 → 16，工单 128 → 128。

### 5.3 回归（134 dev）

- **ddl_sync 相关全量**：**161 passed**（原 144 + 新增 17）
- **全仓**：见 §5.6

### 5.4 实战踩坑 —— HTML 注释会原样输出到页面

修 D2 时在模板里加了一行注释：

```django
<!-- 2) target_workflow 为 None 时不渲染 'wf#None () -> /' -->
```

**HTML 注释会原样进渲染结果** —— 于是渲染出来的页面里出现了 4 处 `wf#None`
（标题、页头、模板注释、JS 变量），
断言「整页不再出现 `wf#None`」反而**被自己的注释绊住**，
第一次演练报 2 个 FAIL（假阴性）。

定位办法：把 `wf#None` 在整页 HTML 里的出现位置逐个打出来看上下文
（`scripts/_e8_probe_wf_none.py`），一眼就能看出是注释和工单名，不是渲染逻辑。

修法：注释改写成不含该字面量；并补一条单测
`test_template_has_no_assertion_literal` 锁住 —— **HTML 注释不是隐形的**，
写注释时别把断言要查的字符串原样写进去。

**同一个坑当天踩了两次**：修 D2 时注释里写了 `wf#None`，
修 D4 时又写了 `(未识别)` —— 第二次让 110 prod 的真实 HTTP 复验**又报一次假阴性**。
⇒ 单测从「只查 `wf#None`」扩成「**所有断言要查的字面量都查一遍**」，
模板里只要出现断言要查的串就报错。

### 5.5 实战踩坑 —— `set -o pipefail` + `grep -q` = **假阴性**

写远端 HTTP 断言脚本时用了这个形状：

```bash
set -uo pipefail
printf '%s' "$BODY" | grep -qF "$needle"
```

**这行永远判「没找到」**：

- `grep -q` 找到第一个匹配就**立刻退出** → 上游 `printf` 收到 **SIGPIPE (141)**
- `pipefail` 下 pipeline 的退出码取最右边的非零，于是变成 **141** 而不是 grep 的 0
- 「页面里有没有 X」的断言**恒为「没有」**

现场表现：本机 locale = `en_US.UTF-8`、页面完全正常，
但 6 个「应当出现」的断言全判 MISS。
（同一次排查还叠加了「文件名用中文 + `wc -c` 读字节数」两个干扰项，
最后靠 `grep -o` 把命中上下文逐个打出来才定位到 —— **先看命中的上下文，再看计数**。）

修法：`curl` 已经把 body 落到文件了，**直接 grep 文件**，不用管道：

```bash
grep -qF "$needle" "$BODY_FILE"      # ✅
```

⇒ 断言脚本里凡是「查文件内容」，一律用**文件直查**，不要 `printf | grep`。
（另：`grep -cF` 计数时要用 `|| echo 0` 兜住「无匹配返回 1」的退出码。）

### 5.6 全仓回归（134 dev）

- **611 passed / 7 failed / 11 deselected**（`--deselect tests/test_sql_inspect_tasks.py`）
- 7 个 failed 全在 `tests/test_dingtalk_oa_integration.py` 与 `tests/test_dingtalk_person_notifier.py`，
  报错是 `ext_group_dingtalk_auditor` 外键 1452 —— **钉钉 OA 线既有测试夹具 bug**，
  与本次改动无关，与 E6 基线记录的完全同款 7 条
- 数字对账：E6 基线 594 + 本次新增 17 = **611**，完全吻合

## 6. 110 prod 上线记录（2026-11-23）

| 项 | 内容 |
|---|---|
| 授权 | 产品负责人当轮明确点头「推 110 prod 并复验」 |
| 改动文件 | `sql/templates/detail.html` / `sql/views.py` / `sql/extensions/ddl_sync/services/sync_trigger.py`（**3 个**） |
| 数据库迁移 | 无（本次不改 model） |
| 备份锚点 | `_bak_doris_sync_e8_20261123/sql/`（上线前原文件，md5 == 上线前基线） |
| 权限 | `archery:archery` 664（与现网原有保持一致） |
| 服务重启 | `archery-v114-gunicorn` + `archery-v114-qcluster` **两个都重启** → 均 active |
| 回滚方式 | 从 `_bak_doris_sync_e8_20261123/` 覆盖回 3 个文件 → 重启两个服务 |

### 6.1 文件 md5 前后对照

| 文件 | 上线前 | 上线后 | == 仓库 |
|---|---|---|---|
| `sql/views.py` | `fee7762c0669…` | `bed52fc0e637…` | ✅ |
| `sql/templates/detail.html` | `88690862d54d…` | `89816972de7f…` | ✅ |
| `sync_trigger.py` | `15394ecbab58…` | `dad44b10fb88…` | ✅ |

> 上线前 3 个文件的 md5 与现网**逐个一致** ⇒ 整 file 覆盖安全（不是部分覆盖）。
> 上线后现网 3 个文件 md5 与仓库**逐个一致**（2026-11-23 收尾时复核）。

### 6.2 上线后复验（22/22）

对照**上线前落盘的基线** `/tmp/_e8_baseline.json`（不是现读现比）：

| 断言 | 结果 |
|---|---|
| 文件 md5 已变化（3 个文件逐个） | ✅ |
| DB 计数：库对 21 / Doris 库对 2 / 清单 1666 / history 54 / 审计日志 13 / 镜像工单 34 / 工单 5106 / Doris 镜像工单 0 | ✅ 全部逐项相等 |
| **逐库对明细**（名 / 白 / 黑 / history，21 个库对逐项） | ✅ 全部相等 |
| 渲染层 9 项（D1~D4 + 新文案 + 真实表名 + 旧文案消失） | ✅ 全过 |

> 复验脚本 `scripts/_doris_p2_e8_prod_verify.py` **全程只读**：只做 SELECT + 渲染页面 + 调纯函数，不写库。
> 收尾时**再次重跑**，仍是 22/22。

### 6.3 真实 HTTP（打运行中的 gunicorn，12/12）

不是 Django test client，是**真的打** `http://127.0.0.1:9123/detail/5113/`：

| 断言 | 结果 |
|---|---|
| HTTP 状态 / 页面字节数 | ✅ 200 / 102065 字节 |
| 新文案「条同步判定」「条已生成镜像工单」 | ✅ |
| 显示「未生成镜像工单」(D2) | ✅ |
| 显示真实跳过原因 (D1) | ✅ |
| 显示真实表名 accesscard_cardaccount / accesscard_obuinfo (D4) | ✅ |
| 整页不再出现 `wf#None` (D2) | ✅ 0 次 |
| 旧文案「共触发」已消失 (D3) | ✅ 0 次 |
| 不再显示「(未识别)」(D4) | ✅ 0 次 |
| 抽查 /detail/5104/ /5103/ /5102/ 未被改坏 | ✅ 三个都 HTTP 200 |

> 验证脚本 `scripts/_e8_http_final.py`：**不往 110 prod 传任何文件**，
> 远端命令整条内联（curl 落 /tmp 临时文件 → grep 文件直查 → 用完即删）。

### 6.4 服务健康

| 检查 | 结果 |
|---|---|
| `systemctl is-active` gunicorn / qcluster | ✅ active / active |
| gunicorn 启动时刻 vs 模板文件落地时刻 | ✅ 11:27:16 > 11:27:13（**重启在文件落地之后**，运行中的进程服务的就是新版模板） |
| 现网 3 个文件 md5 vs 仓库 | ✅ 逐个一致 |

### 6.5 清理

110 prod `/tmp` 下本轮的临时脚本与 session cookie 已删除（只删自己产生的非数据残留）；
回滚锚点目录 `_bak_doris_sync_e8_20261123/` **保留**。

## 7. 关联文件

- `sql/templates/detail.html` —— 4 处展示修
- `sql/views.py` —— `ddl_sync_mirror_count` 统计 + 渲染前表名兜底
- `sql/extensions/ddl_sync/services/sync_trigger.py` —— `_extract_statement_table` + 写时补表名
- `tests/test_ddl_sync_detail_reason_and_table.py` —— 新增单测（17 项）
- `scripts/_doris_p2_e8_drill.py` —— 134 dev 端到端真跑演练（真实页面渲染）
- `scripts/_e8_probe_wf_none.py` —— 定位 `wf#None` 出现位置的探针
- `scripts/_patch_e8_detail.py` —— 补丁脚本（二进制精确替换 + 命中数断言 + 编译校验）
- `scripts/_doris_p2_e8_prod_verify.py` —— 110 prod 只读复验（22/22，对照上线前基线）
- `scripts/_e8_http_final.py` —— 110 prod 真实 HTTP 验证（12/12，远端命令内联不传文件）
- `scripts/_e8_changelog_bytes.py` —— changelog 行字节级排查脚本（Edit 匹配失败时用）
- `docs/changelogs/2026-11-23_ddl-sync-doris-comment-semicolon.md` —— E6（漏识别 DELETE）修复
