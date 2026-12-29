# 上线批次 Phase 6 —— 成员资格放宽到「审批中」的工单

> **日期**：2026-12-29
> **阶段**：Phase 6（规则放宽 + 134 dev 真跑验收；**生产发布仍未授权**）
> **关联**：
> - `docs/designs/2026-12-18_workflow-exec-order-design.md` §4（卡点规则）/ §5.5（加成员规则）
> - `docs/changelogs/2026-12-28_workflow-exec-order-phase5.md`（工单列表页勾选批量加入）
> - `docs/changelogs/2026-12-28_workflow-exec-order-phase2.md`（卡点与可重排区间）
> **决策**（产品负责人 2026-12-29，截图后当轮明确）：「放宽：审核中的也能进批次」+「全清 dev 演练残留」
> **影响范围**：只改 `sql/extensions/release_batch/`（本项目自有 app）；**不改上游文件**，
> 只有 `sql/templates/sqlworkflow.html` 加了一行提示（该文件 Phase 5 已改过，延续 `## CUSTOM-MODIFIED:` 注释风格）。

---

## 1. 症状

用户在 134 dev 的工单列表页勾选了 3 个工单点「批量加入」，弹窗结果是：

```
成功加入 0 个工单，跳过 3 个
· wf#10235 跳过：状态是「等待审核人审核」，只能加入「已审批通过、尚未执行」的工单。
· wf#10237 跳过：……
· wf#10306 跳过：……
```

实查这 3 个工单的状态（134 dev，`sql_workflow` 表）：

| 工单 | 名称 | 状态 | 实例 / 库 | 创建时间 |
|---|---|---|---|---|
| wf#10235 | `[e2e] wf5226 doris modify column` | `workflow_manreviewing` | doris / `archery_e2e_ddl` | 2026-12-10 16:43 |
| wf#10237 | `[e2e] wf5226 doris modify column` | `workflow_manreviewing` | doris / `archery_e2e_ddl` | 2026-12-10 16:43 |
| wf#10306 | `测试` | `workflow_manreviewing` | archery / `appdb` | 2026-12-28 13:49 |

**三个都在「等待审核人审核」** —— 所以被逐个跳过并写明原因。
**跳过提示本身是对的**（Phase 5 设计的「部分成功 + 逐条原因」），**规则本身与产品的实际用法冲突**。

## 2. 根因

规则出处（不是 bug，是当初的设计口径）：

| 位置 | 内容 |
|---|---|
| 设计稿 §5.5 | 可加状态 = 只加**已审批通过、且尚未执行**的工单；已进入 `executing`/`finish`/`exception` 的不接受 |
| `services/reorder.py:62` | `ADDABLE_STATUSES = (WORKFLOW_STATUS_REVIEW_PASS,)` |
| `services/reorder.py:319` | 单条加入：不在 `ADDABLE_STATUSES` 里 → 抛 `BatchOperationError` |
| `services/reorder.py:252-259` | 批量加入：不在集合里 → 记一条 `skipped` + 写明原因 |

**冲突点**：上线批次的业务语义是「**这一批变更一起上线**」，而这条规则要求
**先全部过审才能进批次** ⇒「先把一批工单排进批次 → 等它们陆续过审 → 按顺序执行」
这条主路径**走不通**。审批通常晚于建批次（业务提单 → 逐个审批 → DBA 排上线顺序），
现实里 DBA 想把「还没过审但已经排好上线顺序」的工单先放进批次。

## 3. 修法

### 3.1 成员资格放宽（核心改动）

```python
#: 可以加入批次的工单状态（设计稿 §5.5，2026-12-29 放宽）
#:   - workflow_review_pass   ：已审批通过、尚未执行
#:   - workflow_manreviewing  ：审批中（先把上线顺序排好，等审批通过再执行）
ADDABLE_STATUSES = (WORKFLOW_STATUS_REVIEW_PASS, WORKFLOW_STATUS_MANREVIEWING)
```

- **仍然拒绝**的：`workflow_queuing` / `workflow_timingtask` / `workflow_executing` /
  `workflow_finish` / `workflow_exception` / `workflow_abort`
  （已排队、已执行、已结束、已异常、已终止的工单加进批次没有意义 —— 它们的顺序已经定死）。
- 两条加入路径（单条 / 批量）走**同一份集合**，不会出现口径不一致。

### 3.2 卡点语义：**不变**（这是本轮最容易做错的地方）

放宽的是**成员资格**，不是**顺序约束**。产品负责人拍板时明确「严格卡点照旧」：

| 卡点强度 | 前置成员里的「审批中」工单 | 结论 |
|---|---|---|
| strict（默认） | **照样挡住**后面的工单 | 不变 —— 前面的还没过审，后面的就不该先上线 |
| permissive | 不挡（只有「正在执行中」的前置才拦） | 不变 —— `workflow_manreviewing` 本来就不在 `_RUNNING_STATUSES` 里 |
| warn | 只提示 | 不变 |

⇒ **strict 下「等前面的审批通过」这件事要能被用户看懂**，所以补了话术（§3.3）。

### 3.3 话术与界面同步

| 位置 | 改前 | 改后 |
|---|---|---|
| 批量加入跳过原因 | 「状态是「X」，只能加入「已审批通过、尚未执行」的工单。」 | 「状态是「X」，只能加入「审批中」或「已审批通过、尚未执行」的工单。」 |
| 单条加入报错 | 「只能加入「已审批通过、尚未执行」的工单；当前 wf#xx 的状态是 X。」 | 「只能加入「审批中」或「已审批通过、尚未执行」的工单；……」 |
| 卡点提示（`gate.py`） | 「前面还有 N 个工单未完成：wf#x；请先完成它们」 | 前置里有还在审批中的成员时，追加一句「其中 wf#x 还在审批中，要等它审批通过并执行完成后才轮到它」 |
| 看板成员行 | 审批中的成员显示「去执行」按钮（点了会被平台挡：工单不在可执行状态） | 审批中的成员显示「审批中」，不给「去执行」按钮 |
| 看板「当前应执行」 | 「当前应执行：wf#x（顺序 n/N）」 | 追加状态说明；下一个成员还在审批中时写明「该工单还在审批中，审批通过后才轮到它执行」 |
| 批次列表「下一个该执行」 | 只显示工单号 + 顺序 | 同上，追加状态说明 |
| 看板空态 | 「把已审批通过的工单加进来」 | 「把审批中或已审批通过的工单加进来」 |
| 工单列表页工具栏 | 无提示 | 「批量加入」旁加一行小字说明可加入的状态 |

### 3.4 改动文件清单

| 文件 | 改动 |
|---|---|
| `sql/extensions/release_batch/services/reorder.py` | `ADDABLE_STATUSES` 放宽 + 两条文案 + docstring |
| `sql/extensions/release_batch/services/gate.py` | `_status_text` 补 `workflow_manreviewing`；strict 话术加审批中提示 |
| `sql/extensions/release_batch/services/board.py` | `member_view` 增加 `waiting_review` 标记 |
| `sql/extensions/release_batch/views.py` | list / detail 上下文增加 `next_status_text` / `next_waiting_review` |
| `sql/extensions/release_batch/templates/release_batch/detail.html` | 审批中成员不给「去执行」；「当前应执行」加状态说明；空态文案 |
| `sql/extensions/release_batch/templates/release_batch/list.html` | 「下一个该执行」加状态说明 |
| `sql/templates/sqlworkflow.html` | 批量加入工具栏加状态说明小字 |

**无 migration**：只改判定逻辑，不改数据模型。

## 4. 影响面

| 项 | 影响 |
|---|---|
| 已有批次的成员 | **零影响** —— 不追溯改任何已有成员；卡点语义不变 |
| 已有库对 / 工单 | 零影响（只动 release_batch app） |
| 「去执行」按钮 | 审批中的成员不再给按钮（点了本来也会被平台挡） |
| 顺序卡点 | **语义不变**（§3.2） |
| 生产环境 | **零改动** —— 本轮只在 134 dev 验收，生产发布未授权 |

## 5. 验证（134 dev 真跑）

> 环境：134 dev（`172.20.2.134`，`/opt/archery/prod`，gunicorn 9003）—— 唯一真跑场地。
> 全部证据来自**真实 HTTP 打运行中的 gunicorn:9003**，不是 in-process 模拟。

### 5.1 单元测试

| 范围 | 结果 |
|---|---|
| 新增 `tests/test_release_batch_member_status.py` | **20 passed** |
| release_batch 全量（7 个测试文件） | **134 passed** |

### 5.2 全仓回归（`pytest tests/`）

**8 failed / 2 skipped**。逐条归因：

| # | 失败项 | 归因 |
|---|---|---|
| 1~7 | `test_dingtalk_person_notifier.py`（5）+ `test_dingtalk_oa_integration.py`（2） | **既有夹具 bug**，与本轮无关（这两个文件本轮未改动） |
| 8 | `test_probe_403_upstream.py::test_upstream_ddl_sync_403_same_behaviour` | **既有缺陷**，与本轮无关 —— 见 5.3 的文件级 A/B 证明 |

第 8 条的根因：平台 403 错误页渲染链会掐断 MySQL 连接（详见
`docs/changelogs/2026-12-10_ddl-sync-error-message-real-reason.md`）。
**属平台既有缺陷，本轮不修**。

### 5.3 文件级 A/B 对照（证明第 8 条与本轮无关）

把本轮改动的 7 个文件换成 `git show HEAD:` 的改前版本跑一遍，失败一模一样：

```
__RESULT__=SAME_BEHAVIOUR
```

⇒ 改前改后同样失败 ⇒ 与 Phase 6 无关。

### 5.4 端到端真跑（A/B 两侧）

测试数据：造 3 个工单 —— `w1`=审批中、`w2`=已审批通过尚未执行、`w3`=已完成。

| 侧 | 断言 | 结果 |
|---|---|---|
| **改前**（HEAD 版本 `reorder.py` 换上真文件 → 重启 → 真 HTTP） | C1 登录、C2 接口 200、**C3 审批中的工单被跳过**、C4 文案只提「已审批通过」、C5 没进批次、C7 批次只有 1 个成员、C8 落库就是已审批那个 | **PASS=7 FAIL=0** |
| **改后**（换回本轮版本 → 重启 → 真 HTTP） | C1~C17：审批中**被加入**、已审批通过**被加入**、已完成被跳过并写明新文案、落库 2 成员且顺序 = 工单号升序、每条一条 `add_item` 留痕、看板显示「审批中」且**无「去执行」按钮**、「当前应执行」写明还在审批中、列表页标「（审批中）」、卡点提示含「还在审批中」并点出 wf# 号、工单列表页渲染出成员资格说明 | **PASS=17 FAIL=0** |

改前 / 改后**跳过文案**原文对照（A/B 实测，非推测）：

```
改前：状态是「已正常结束」，只能加入「已审批通过、尚未执行」的工单。
改后：状态是「已正常结束」，只能加入「审批中」或「已审批通过、尚未执行」的工单。
```

**残留清零**（A/B 结束后复核）：

| 断言 | 结果 |
|---|---|
| Z1 演练批次残留 = 0 | PASS |
| Z2 演练工单残留 = 0 | PASS |
| Z3 用户的 3 个批次仍在（id=42 / 26 `20261229`、id=13 `阿萨大大`） | PASS |
| Z4 用户的 `wf#10306` 仍在 | PASS |

**A/B 结束后文件已还原**：dev 上 `reorder.py` md5 = `6116c8875c2318b55331996af737673c`（= 本地工作区版本），
7 个文件 md5 全部与本地一致。

## 6. 顺带清理：134 dev 的演练残留

用户 2026-12-29 当轮指示「全清（含误加进批次的那条）」。清理对象全部是**历次演练留下的产物**，
脚本 `scripts/_cleanup_drill_residue_134.py` 三段式（`plan` 只读 → `apply` 执行 → `verify` 复核），
脚本内有两道保险：**名单里的工单名字必须含 `e2e`**，否则中止；用户的工单清单
（`wf#10306`）与批次名（`阿萨大大` / `20261229`）写在保护名单里。

清理清单与结果：

| 对象 | 数量 | 说明 |
|---|---|---|
| 批次成员（误加进用户的批次 id=42「20261229」） | 1 | `wf#10305 rb_link_e2e_wf1` —— Phase 5 演练产物被误加进用户批次 |
| 相关操作留痕 | 1 | 该批次里「把 wf#10305 加入批次」那条 |
| 同步历史（`DdlSyncHistory`） | 18 | Doris 12-10 演练 2 条 + 更早 11~16 那轮 16 条 |
| 操作日志（`DdlSyncAuditLog`） | 5 | 演练库对的配置留痕 |
| 表清单（`DdlSyncTable`） | 11 | 演练库对的同步范围 |
| 演练库对（`DdlSyncPair`） | 1 | 「accesscard 库对 (134 dev 演练)」 |
| 工单内容 / 审批记录 / 工单 | 5 / 1 / 5 | wf#10235、10236、10237、10238（12-10 Doris 演练）、10305（Phase 5 演练） |
| 演练资源组 | 2 | `sqli_e2e_group`、`e2e_inspect_group` |
| 演练账号 | 6 | `sqli_e2e`、`phase01_e2e`、`e2e_ui_probe_user`、`phase03_e2e_user`、`rb_p1_e2e_user`、`rb_link_e2e_user` |
| 演练实例 | 1 | `rb_link_e2e_mysql`（127.0.0.1） |

复核结果：演练工单 / 账号 / 实例 / 资源组 **全部归零**；库对 / 清单 / 历史 / 操作日志 **全部归零**；
用户的 3 个批次（id=13 `阿萨大大`、id=26 / id=42 `20261229`）**都在**，用户自己的工单 `wf#10306` **在**。

> Doris 侧：`archery_e2e_ddl` 演练库在 12-10 那轮就已删（现库清单只剩
> `db_restore` / `db_restore3` / `db_test` / `dwd` / `mysql` / `ods`）⇒ **Doris 侧本来就没有残留**，
> 漏的只是 Archery 侧。

## 7. 关联文件

- `sql/extensions/release_batch/services/{reorder,gate,board}.py`
- `sql/extensions/release_batch/views.py`
- `sql/extensions/release_batch/templates/release_batch/{detail,list}.html`
- `sql/templates/sqlworkflow.html`
- `tests/test_release_batch_member_status.py`（新增，20 项）、`tests/test_release_batch_batchadd.py`、`tests/test_release_batch_reorder.py`
- `docs/designs/2026-12-18_workflow-exec-order-{design.md,design.html,diagram.html,dev-plan.md}`
- `docs/manuals/2026-12-28_release-batch-usage.html`
- `scripts/_cleanup_drill_residue_134.py`、`scripts/_e2e_rb_phase6.py`、`scripts/_e2e_rb_phase6_ab.py`

## 8. 踩坑记录

### 8.1 用 PowerShell `>` 生成「改前版本文件」→ 文件是 UTF-16 → A/B 整轮作废

**现象**：第一次做 A/B 时，「改前」侧换成旧文件后，dev 上 gunicorn 起不来，
所有 HTTP 请求吃 500，`__RESULT__` 全红。

**根因**：Windows PowerShell 5.1 的 `>` 重定向输出是 **UTF-16LE**（带 BOM 和 null 字节）。
生成出来的「旧版 `reorder.py`」里每个字符后面都跟一个 `\x00`，
传到 dev 后 gunicorn 导入该模块直接报：

```
SyntaxError: source code string cannot contain null bytes
```

⇒ 服务起不来 ⇒ 「改前」侧全 500 ⇒ **证据完全作废**（但因为服务起不来这一点很明显，
所以没有把错误结论写进文档）。

**修法**：改用 `scripts/_git_show.py` 二进制写文件生成改前版本，
**落地前先校验**：

```python
d = open(r'scripts/_rb_p6_reorder_before.py','rb').read()
assert d.count(b'\x00') == 0          # 无 null 字节
ast.parse(d.decode('utf-8'))          # 语法可解析
```

**通用规则**：在 Windows 上生成任何要传到 Linux 执行的代码/脚本文件，
**一律用 Python 二进制写**（或 `scripts/_git_show.py`），**不要用 PowerShell 的 `>`**。
取文件内容做核对也必须二进制读，否则读出来的是乱码。

### 8.2 重启服务后不等就绪就发 HTTP 请求 → 吃 500

**现象**：改文件 → `systemctl restart` → 立刻打 HTTP → 500，
误以为是代码有 bug。

**根因**：生产模式 gunicorn 不热加载，重启后需要时间重新起 worker；
就绪前打过去的请求会落到未就绪的 socket 上。

**修法**：重启后必须做**就绪探测**（轮询 `GET /login/` 直到 200）再发业务请求：

```bash
systemctl restart archery-prod-gunicorn archery-prod-qcluster
sleep 18
systemctl is-active archery-prod-gunicorn archery-prod-qcluster
# 再探测就绪
venv/bin/python -c "import requests;print(requests.get('http://127.0.0.1:9003/login/',timeout=8).status_code)"
```

> A/B 脚本里统一封装成「重启 → 轮询就绪 → 才跑 E2E」，就绪探测在第 1 次就通过。

### 8.3 端到端只抠新增的那一段 JS → 漏检

**现象**：单测全过、页面 HTTP 200，但浏览器实拍发现页面脚本整块失效。

**根因**：只对「新增的那段内联 JS」做语法检查，漏掉了同页其它内联段里的语法错误。

**修法**：端到端必须抠出页面里**全部**内联 `<script>` 段，逐段 `node --check`。
