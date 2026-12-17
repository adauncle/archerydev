# Doris 路线漏识别 DELETE —— 注释里的分号把语句劈坏

> **日期**：2026-11-23
> **发现场景**：生产业务工单 #5111 触发 Doris 库对同步，history 里语句类型记成「(未识别)」，
>   跳过理由写的是「Doris 侧只同步 ADD COLUMN 与 DELETE, 该语句已跳过」—— 但这条语句**就是 DELETE**
> **影响面**：**所有 Doris 目标库的库对**（生产现网 2 个：Doris id=22 / id=23）
> **数据影响**：本轮**结果侥幸正确**（目标表不在白名单里，本就该跳过），
>   但**理由是错的**；若目标表在白名单里，这条 DELETE 会被**静默漏掉** —— 源库删了、Doris 没删

## 1. 现象

生产业务工单 **#5111**（2026-11-20 18:00:22，inst=5 `hly_accesscard`）原始 SQL（个人信息已脱敏）：

```sql
-- 审批编号：202601010000000000001,预存交易密码重置，运营系统工号138****0001测试员测试员提交的数据调用、优化;已咨询研发，无法处理，只能走数据优化审批请审批人批准，谢谢
delete from
  pay_pass_set
where
  id = 9000000000000000301
  AND user_id = 757;
```

Doris 路线产出的 history 记录：

| 字段 | 实际值 |
|---|---|
| `sync_status` | `skipped` |
| `table_name` | **`(未识别)`** |
| `error_message` | `Doris 侧只同步 ADD COLUMN 与 DELETE, 该语句已跳过` |

语句表名没解析出来，被当成「不认识的一坨东西」跳过。

## 2. 根因

`services/sync_trigger.py::_split_statements()` 的清洗**顺序反了**：

```
现状:  先按 ";" 拆  →  再逐行丢注释
正确:  先逐行丢注释  →  再按 ";" 拆
```

#5111 的注释行里有中文分号 `优化;已咨询研发`。按 `;` 拆时，注释被劈成两半：

```
片段 A: "-- 审批编号：...数据调用、优化"      → 整行是注释 → 丢掉
片段 B: "已咨询研发，无法处理，只能走数据优化审批请审批人批准，谢谢
         delete from
           pay_pass_set
         where ..."                            → 注释的后半截变成了 SQL 正文
```

片段 B 的开头是中文说明，`DELETE` 开头的匹配失败 → 表名记成「(未识别)」。

**只要工单的 `--` 注释里带分号**（中文需求说明里极常见，如「进站收费站;通行金额;通行流水号」），
其后的第一条语句就会被劈坏。

## 3. 影响面实测（110 prod 只读评估）

评估脚本：`scripts/_doris_p2_e6_impact.py` / `_doris_p2_e6_impact2.py`
（全量扫 `sql_workflow_content` 5104 条工单，对比「现状顺序」与「正确顺序」的识别结果差异）

### 3.1 全局

| 指标 | 数值 |
|---|---|
| 工单总数 | 5104 |
| 命中触发条件（存在 `--` 注释且注释含分号） | **159 条**（3.1%） |
| MySQL 路线 ALTER 识别结果会变 | **3 条** |
| Doris 路线语句识别结果会变 | **9 条** |
| 走过同步路线的源工单（去重） | 44 条 |

### 3.2 MySQL 路线（选项② 的风险面）

会变的是 wf#4608 / 4612 / 4627，同一张表 `hly_accesscard.accesscard_ztk_abnormal_appeal`：

| 判据 | 结果 |
|---|---|
| 这张表在 MySQL 库对 id=1 的清单里 | **黑名单**命中（白 0 / 黑 1） |
| 修复后会不会真的同步 | **不会** —— `_should_sync` 黑名单优先，直接拦掉 |
| 这 3 条工单的状态 | wf#4608 `workflow_abort`、wf#4612 `workflow_abort`、wf#4627 `workflow_finish`（2026-07-23 已完成） |
| 修复会不会追溯触发 | **不会** —— 清洗函数只在工单审批通过时调用，历史工单不会重跑 |

⇒ **选项②（两条路线一起修）对 MySQL 路线的实际行为影响 = 0。**
原先「19 个库对行为变更、需额外风险评估」的顾虑，实测证伪。

### 3.3 Doris 路线（本次真正的修复目标）

会变的 9 条里，关键的是：

| 工单 | 现状识别 | 修复后识别 |
|---|---|---|
| **#5111** | (无) | `delete from pay_pass_set` ✅ |
| #5040 | `delete from usercenter_protocol_order` | `+ delete from usercenter_protocol_guarantor`（原本漏掉第一条） |
| #4608 / 4612 / 4627 | (无) | `ADD COLUMN accesscard_ztk_abnormal_appeal` |
| #4721 / #4995 / #4999 / #5103 | (无) | 各自的 DELETE |

## 4. 修法

### 4.1 共用清洗函数加参数，**MySQL 路线逐字节不变**

`_split_statements(sql_content, comment_first=False)`：

- `comment_first=False`（默认）—— **保持现状顺序**，MySQL 路线
  （`_extract_all_alters`）调用方式与结果**完全不变**，19 个生产库对零影响
- `comment_first=True` —— 先丢注释行再按 `;` 拆，**Doris 分支启用**

`_extract_doris_statements()` 改为 `_split_statements(sql_content, comment_first=True)`。

新顺序抽成独立函数 `_strip_sql_comment_lines()`，与旧逻辑共用同一套「什么算注释 / 什么算 `use` 前缀」的判据，
**不另写第二份规则** —— 避免「两处各写一份迟早漂移」的老坑
（9/12 DBA-bug-5a 就是改了 A 忘了 B）。

### 4.2 本次实施范围

按**选项①**实施（保守）：只启用 Doris 分支的新顺序，MySQL 路线保持现状。

选项②的数据已测出（见 §3.2，实际行为影响 = 0）；若未来要一并修 MySQL 路线，
只需把 `_extract_all_alters` 的调用改成 `comment_first=True` 并补跑回归（开关已留好）。

> **2026-11-23 产品负责人拍板确认**：选项①（只修 Doris 分支），MySQL 路线不动；并同意推 110 prod 并复验。

### 4.3 已知边界（本次不修，如实记录）

字符串字面量里的分号（如 `WHERE note='a;b'`）**仍会**把语句切开 ——
先拆后丢、先丢后拆都一样会劈。两种拆法在这一点上表现一致，
即本次改动既没引入新的劈开行为，也没假装修好它。单测里有一条专门锁住这个「一致」。

## 5. 验证

### 5.1 单测（134 dev）

新增 `tests/test_ddl_sync_doris_comment_semicolon.py`（16 项），全过：

| 用例 | 覆盖 |
|---|---|
| `test_doris_detects_delete_in_wf5111` | ★ #5111 的 DELETE 认出来了（表名 `pay_pass_set`） |
| `test_doris_detects_both_deletes_in_wf5040` | ★ #5040 的两条 DELETE 都认出来 |
| `test_doris_detects_add_column_in_wf4608` | ★ #4608 的 ADD COLUMN 认出来了 |
| `test_doris_branch_does_not_emit_garbage_statement` | 注释后半截不再变成「伪 SQL」 |
| `test_doris_branch_keeps_plain_sql_working` | 无注释普通 SQL 行为不变 |
| `test_doris_branch_keeps_add_column_plain_working` | 普通 ADD COLUMN 行为不变 |
| `test_mysql_route_default_split_equals_legacy_algorithm` | ★ **不变量**：默认拆法 == 旧算法（9 个样本逐条相等） |
| `test_mysql_route_still_misses_wf4608_alter` | ★ 回归锚点：MySQL 路线**故意**保持现状 |
| `test_mysql_route_still_extracts_normal_alter` | MySQL 路线正常 ALTER 不受影响 |
| `test_mysql_route_call_site_uses_default` | ★ MySQL 路线调用点没传 `comment_first=True` |
| `test_both_orders_agree_on_plain_sql` | 两种拆法一致（无注释） |
| `test_both_orders_agree_when_comment_inside_statement` | 两种拆法一致（语句中间有注释） |
| `test_both_orders_agree_with_use_prefix` | 两种拆法一致（`use` 前缀） |
| `test_both_orders_agree_on_empty` | 空 / None 边界 |
| `test_comment_only_sql_yields_nothing` | 纯注释不产出语句 |
| `test_string_literal_semicolon_known_limit_is_identical_in_both_orders` | ★ 已知边界：字面量分号两种拆法表现一致（不掩盖） |

### 5.2 134 dev 端到端真跑（18/18）

脚本 `scripts/_doris_p2_e6_drill.py`。造**真实** `SqlWorkflow` + `SqlWorkflowContent` +
`WorkflowAudit(PASSED)`，走平台自己的 `post_save` 信号 → `workflow_passed_handler` →
`_sync_doris_pair`，连真实 dev MySQL 源库 + 真实 dev Doris，产出**真实**镜像工单与**真实** history。

**A/B 对照**（同一份 WF5111 形态的 SQL，只换拆法）：

| | 改前（legacy 拆法） | 改后（新拆法） |
|---|---|---|
| history.table_name | **`(未识别)`** | **`accesscard_account`** |
| history.sync_status | `skipped` | `syncing` |
| 镜像工单 | **0 条** | **1 条**（instance=doris，db=ods，gh_ost=False） |
| 镜像工单 SQL | —— | ``DELETE FROM `ods_accard_accesscard_account_di` where id = 999999999999;`` |

改前的表现与生产 hist id=54 **完全一致**（表名 `(未识别)` + 同一条跳过理由），
⇒ 因果链闭合：不是环境问题，是拆法问题。

**MySQL 路线零变化**（同一份 SQL 打到 MySQL 库对）：

| 断言 | 结果 |
|---|---|
| DELETE SQL 不建镜像工单（DELETE 不是 ALTER） | ✅ 0 条 |
| 这份 SQL 连 history 都不写 | ✅ 0 条 |
| 正常 ALTER 照常同步（路线没被改坏） | ✅ 镜像工单 1 条 |
| 带分号注释的 ALTER 仍识别不到（选项① 保持现状） | ✅ 镜像工单 0 条 |

**清理**：演练库对 / 清单 / 工单 / history / audit 全部清干净 —— 镜像工单 15 → 15，
history 16 → 16，无 `[e6-drill` 残留。

### 5.3 回归（134 dev）

- **ddl_sync 相关全量**：**144 passed**（原 128 + 新增 16）

### 5.4 全仓回归（134 dev）

- **594 passed / 7 failed / 11 deselected**（`--deselect tests/test_sql_inspect_tasks.py`）
- 7 个 failed 全在 `tests/test_dingtalk_oa_integration.py` 与 `tests/test_dingtalk_person_notifier.py`，
  报错是 `ext_group_dingtalk_auditor` 外键 1452 —— **钉钉 OA 线既有测试夹具 bug**，
  与本次改动无关，与 E3 基线记录的完全同款 7 条
- 数字对账：E3 基线 556 + E5 新增 22 + 本次新增 16 = **594**，完全吻合


## 7. 110 prod 上线记录（2026-11-23）

| 项 | 内容 |
|---|---|
| 授权 | 产品负责人当轮明确点头「推 110 prod 并复验」 |
| 改动文件 | `sql/extensions/ddl_sync/services/sync_trigger.py`（**仅此 1 个**） |
| 数据库迁移 | 无（本次不改 model） |
| 上线前 md5 | `479e8327af72d6fe978c44f63d272a1b` |
| 上线后 md5 | `15394ecbab58aee4f5a3b7750ccc153e`（== 仓库一致） |
| 权限 | `archery:archery` 664（与现网原有保持一致） |
| 服务重启 | `archery-v114-gunicorn` + `archery-v114-qcluster` **两个都重启** → 均 active |
| 回滚锚点 | `_bak_doris_sync_e6_20261123/sync_trigger.py.bak`（md5 == 上线前） |

### 7.1 上线后复验（14/14）

**对照上线前基线**（基线是改动**之前**落盘的 JSON，不是现读现比）：

| 断言 | 结果 |
|---|---|
| 部署文件 md5 与上线前不同（代码确实换掉了） | ✅ |
| DB 计数：库对 21 / Doris 库对 2 / 清单 1666 / history 50 / 审计日志 13 / 镜像工单 34 / 工单 5105 / Doris 镜像工单 0 | ✅ 全部逐项相等 |
| **逐库对明细**（名 / 白 / 黑 / history，21 个库对逐项） | ✅ 全部相等 |
| Doris 分支已能识别 wf#5111 的 DELETE | ✅ `delete pay_pass_set` |
| Doris 分支已能识别 wf#5040 的两条 DELETE | ✅ guarantor + order |
| MySQL 路线识别结果与上线前**逐条相同** | ✅ 都是 `[]` |
| MySQL 路线默认拆法仍等于旧算法 | ✅ |

上线前现场（留证）：改前 Doris 分支把 wf#5111 判成
`('other', '', False)` —— 与生产 hist id=54 完全同款。

### 7.2 服务健康

| 检查 | 结果 |
|---|---|
| `systemctl is-active` gunicorn / qcluster | ✅ active / active |
| 真实 HTTP `GET /` | ✅ 302（跳登录） |
| 真实 HTTP `GET /login/` | ✅ 200 |
| 真实 HTTP `GET /sql/` | ✅ 302（跳登录） |
| 重启后 gunicorn 日志 | ✅ 无 ERROR / Traceback（唯一一条 ERROR 是重启时的 SIGTERM，属正常） |

### 7.3 清理

110 prod 上本轮用到的 4 个临时脚本（`_doris_p2_e6_impact.py` / `_doris_p2_e6_impact2.py` /
`_dump_wf_sql.py` / `_doris_p2_e6_prod_verify.py`）与基线 JSON 已删除；
134 dev 的演练脚本也已删除。回滚锚点目录**保留**。

## 6. 关联文件

- `sql/extensions/ddl_sync/services/sync_trigger.py` —— `_split_statements` 加参数 + `_strip_sql_comment_lines`
- `tests/test_ddl_sync_doris_comment_semicolon.py` —— 新增单测（16 项）
- `scripts/_doris_p2_e6_drill.py` —— 134 dev 端到端真跑演练（含 A/B 对照）
- `scripts/_doris_p2_e6_impact.py` —— 110 prod 只读影响面评估
- `scripts/_doris_p2_e6_impact2.py` —— 110 prod 只读深挖（清单归属 / 工单状态）
- `scripts/_patch_split_statements.py` —— 补丁脚本（二进制精确替换 + 命中数断言 + 编译校验）
