# Phase 3 —— 把其余 11 个业务库推广到 Doris 同步路线

> **日期**：2026-11-23
> **性质**：**纯配置变更，零代码改动**
>   - `ext_ddl_sync_pair` +11 行（库对配置）
>   - `ext_ddl_sync_table` +161 行（表清单白名单）
>   - `resource_group` +1 行（新审批组）+ `workflow_audit_setting` +1 行（审批流配置）
> **产品负责人拍板**（2026-11-23）：
>   1. 审批组：**新开一个「prod core for Doris」组**（不跟历史库路线混用）
>   2. 清单落地：**脚本直写 161 行白名单**（不用「一键配」逐个点）
>   3. 上线节奏：**先建 11 个但全部 disabled**，产品负责人核对后逐个启用

## 1. 背景

Doris 同步路线（Phase 1~2）目前只在 **2 个业务库**上线：id=22 `doris_ods_hly_accesscard`
（144 白 / 0 黑）、id=23 `doris_ods_hly_billing`（29 白 / 77 黑）。
生产 Doris `ods` 库实际有 **334 张表，横跨 13 个业务库**，其余 11 个库还没配库对。

## 2. 现网盘点（110 prod 只读实测，2026-11-23）

### 2.1 21 个库对全貌

| 项 | 值 |
|---|---|
| MySQL→MySQL 历史库路线 | 19 个（id 1~18, 21），**全部** sync_mode=blacklist |
| → Doris 路线 | 2 个（id 22 accesscard / id 23 billing），也是 blacklist |
| Doris 实例 | id=39 `prod for doris` 172.20.2.203:9030，目标库 `ods` |
| 镜像工单审批组 | 21 个库对**全部**用 group 22「prod core for 历史库」 |

### 2.2 Doris ods 库 334 张表的前缀分布（13 组）

| 简称 | 表数 | 后缀分布 | 对应业务库 | 现状 |
|---|---|---|---|---|
| accard | 144 | df 80 / di 64 | hly_accesscard | ✅ 已配 (id=22) |
| user | 50 | df 30 / di 20 | hly_usercenter | ⬜ 待配 |
| bill | 29 | df 17 / di 12 | hly_billing | ✅ 已配 (id=23) |
| wbar | 27 | df 10 / di 17 | hly_whitebar | ⬜ 待配 |
| agcy | 20 | df 20 | hly_etc_agency | ⬜ 待配 |
| wms | 12 | df 7 / di 5 | hly_wms | ⬜ 待配 |
| pay | 11 | df 6 / di 5 | hly_payment | ⬜ 待配 |
| factor | 11 | df 5 / di 6 | hly_factoring | ⬜ 待配 |
| act | 9 | df 5 / di 4 | hly_activity | ⬜ 待配 |
| msg | 6 | df 2 / di 4 | hly_message | ⬜ 待配 |
| cert | 6 | df 1 / di 5 | hly_certification | ⬜ 待配 |
| adv | 6 | df 2 / di 4 | hly_advertise | ⬜ 待配 |
| plat | 3 | df 3 | hly_platform | ⬜ 待配 |

**待配 11 个库对的白名单合计 = 334 − 144(accard) − 29(bill) = 161 行。**

### 2.3 6 个库不配（Doris ods 库里根本没有对应表）

`hly_flowcenter` / `hly_base_info` / `hly_crontab` / `hly_website` / `hly_doc_model` /
`hly_lockwait_monitor` —— 这些库在 Doris 侧没有 ODS 表，配了库对也同步不了任何东西。
**不建库对，不进黑名单，直接跳过。**

## 3. 白名单口径（已用现网 2 个库对验证）

### 3.1 规则

Doris 的 ODS 表名是 `ods_<库简称>_<源表名>_<后缀>`，源表名要**反解**出来：

```
ods_accard_accesscard_account_di  ->  accesscard_account   (剥掉 ods_accard_ 前缀 + _di 后缀)
```

### 3.2 验证（110 prod 只读）

| 库对 | 白名单行数 | 反解出的源表名 | 两者是否**完全相等** |
|---|---|---|---|
| id=22 `doris_ods_hly_accesscard` | 144 | 144 | ✅ **True** |
| id=23 `doris_ods_hly_billing` | 29 | 29 | ✅ **True** |

⇒ 新 11 个库对用**同一规则**生成，口径与现网两个已配库对完全一致。

### 3.3 黑名单建 0 行

- pair 22：144 白 / **0 黑**
- pair 23：29 白 / 77 黑 —— 这 77 条是「源库有、Doris 没有」的表，与白名单**交集 0**。
  现行判定逻辑（见 §4.2）下它们是**冗余**的：白名单已经把同步范围限死了。

⇒ 新 11 个库对**黑名单建 0 行**，与 pair 22 保持一致。

## 4. 同步判定口径（不变）

### 4.1 `_should_sync`（DBA-bug-49，2026-10-27 拍板）

```
1. 在黑名单    -> 不同步   (显式排除，优先级最高)
2. 不在白名单  -> 不同步   (★ 白名单 = 真正的同步范围)
3. 在白名单    -> 同步
```

`pair.sync_mode` 保留但**不再影响判定结果**（blacklist / whitelist 行为一致）——
现网 21 个库对全是 blacklist，但判定走的是上面这套统一逻辑。

### 4.2 为什么新库对必须**先 disabled**

配好白名单但**没启用**时，源工单过审**不会**触发同步 —— 这是产品负责人选的安全姿态：

| 库对状态 | 源工单过审后 | 风险 |
|---|---|---|
| `enabled=False` | **不生成镜像工单**、不写 DdlSyncHistory | 零风险 |
| `enabled=True` | 生成镜像工单 → 目标 Doris 表执行 | 表名/列对不上就会失败 |

⇒ 先建 11 个 disabled 库对 + 161 行清单，产品负责人在页面上逐个核对，
确认无误后**再逐个启用**。

## 5. 新审批组「prod core for Doris」

### 5.1 为什么必须同时配审批流配置

`sql/utils/workflow_audit.py::create_audit()` → `generate_audit_setting()`：

```python
try:
    workflow_audit_setting = WorkflowAuditSetting.objects.get(
        workflow_type=self.workflow_type, group_id=group_id
    )
except WorkflowAuditSetting.DoesNotExist:
    raise AuditException(f"审批类型 {self.workflow_type.label} 未配置审流")
```

⇒ **只建 `resource_group` 不够**：新组必须同时有 `workflow_audit_setting` 行，
否则镜像工单一创建就抛「审批类型 SQL_REVIEW 未配置审流」。

### 5.2 照抄 group 22 的模板

| 项 | group 22「prod core for 历史库」 | 新组「prod core for Doris」 |
|---|---|---|
| `group_parent_id` / `group_level` / `group_sort` / `is_deleted` | 0 / 1 / 1 / 0 | 同 |
| `ding_webhook` | 有值 | 同（同一批人审批，通知走同一个群） |
| `workflow_audit_setting` type=1 (SQL_REVIEW) | `audit_auth_groups='3'` | 同 |
| `workflow_audit_setting` type=2 | `audit_auth_groups='3'` | 同 |
| 成员（`Users.resource_group` M2M） | 20 人 | 同（同一批审批人） |

- 新组 `group_id` = **25**（现网最大 group_id=24）
- `audit_auth_groups='3'` 指向的组 id=3 在现网已不存在（历史遗留），
  但 group 22 一直这么配且审批正常走 —— 新组照抄，不改这个口径。

### 5.3 现有 2 个 Doris 库对要不要改指新组？

**不改。** id=22 / id=23 继续用 group 22，本次只动新建的 11 个库对。
（理由：改现有库对的审批组属于变更已有路由的行为，且会让这 2 个库已产生的
34 个镜像工单的审批链与后续不一致。）

## 6. 实施步骤

### 6.1 脚本（幂等 + 可复核）

三个脚本，各司其职：

| 文件 | 作用 | 写不写库 |
|---|---|---|
| `scripts/_phase3_probe_prefix_map.py` | 110 prod 只读扫描：反推「库简称→源库」映射 + 导出清单素材 | 不写 |
| `scripts/_phase3_gen_manifest.py` | 把清单素材生成成静态清单 `scripts/_phase3_manifest.py` | 不写（只写本地文件） |
| `scripts/_phase3_doris_pairs.py` | **配置脚本**：写库对 / 清单 / 审批组 / 审流配置 | dry-run 不写 / apply 写 |
| `scripts/_phase3_drill_134dev.py` | 134 dev 端到端真跑演练 | 写演练产物，收尾全删 |
| `scripts/_phase3_preflight_110.py` | 110 prod 只读预检：清单 vs 现场逐前缀 md5 对账 | 不写 |

**配置脚本的用法**（`manage.py shell` 没有 argv，模式走环境变量）：

```bash
# 只读: 打印将要写入的完整清单, 一行都不写
PHASE3_MODE=dry-run PHASE3_MANIFEST=/tmp/_phase3_manifest.py \
    venv/bin/python manage.py shell < /tmp/_phase3_doris_pairs.py

# 写入: 新建的 11 个库对一律 enabled=False
PHASE3_MODE=apply  PHASE3_MANIFEST=/tmp/_phase3_manifest.py \
    venv/bin/python manage.py shell < /tmp/_phase3_doris_pairs.py
```

| 环境变量 | 默认 | 说明 |
|---|---|---|
| `PHASE3_MODE` | `dry-run` | `dry-run` / `apply` |
| `PHASE3_MANIFEST` | `scripts/_phase3_manifest.py` | 静态清单路径 |
| `PHASE3_GROUP_NAME` | `prod core for Doris` | 新审批组名 |
| `PHASE3_TEMPLATE_GROUP` | `22` | 模板组 group_id（成员/审流/webhook 照抄它） |
| `PHASE3_CREATED_BY` | `archery` | 建单用户 |
| `PHASE3_SOURCE_INSTANCE_ID` | 自动解析 | 覆盖源实例解析（134 dev 演练用） |
| `PHASE3_STRICT_TARGET` | `0` | `1` = 目标 Doris 表有缺失就中止（生产用） |

幂等：已存在的组 / 库对 / 清单行**不重复创建**，脚本可重复跑（134 dev 已实测跑两次计数不变）。

### 6.1.1 静态清单 vs 现场反解：分工

| | 静态清单 `scripts/_phase3_manifest.py` | 现场反解 |
|---|---|---|
| 回答的问题 | **人审过什么**（谁在什么时候把哪张表加进白名单，可 diff、可回溯） | **现在还是不是这样** |
| 来源 | 110 prod 只读扫描 → 生成 | 每次 apply 前现场拉 Doris ods |
| 漂移时 | —— | 脚本逐行对账后报错（`PHASE3_STRICT_TARGET=1` 直接中止） |

库简称**不可机械推导**（`agcy` → `hly_etc_agency`），必须显式配；
所以静态清单负责「配什么」，现场对账负责「对不对」。

### 6.2 134 dev 演练（真跑）

见 §7。

### 6.3 生产

见 §8。

## 7. 验证（134 dev 端到端真跑 + 生产只读预检）

### 7.1 134 dev 演练：48/48 全绿

`scripts/_phase3_drill_134dev.py` —— 全部走平台**真实**代码路径
（子进程跑真配置脚本 + 真实源工单过审 → 平台自己的 post_save 信号 → 真实镜像工单）。

| 段 | 内容 | 结果 |
|---|---|---|
| S1 | 配置脚本 `dry-run`：正常退出 / 报告 11 库对 161 行 / **库对·清单·组·审流配置 4 项计数全不变** | 5/5 PASS |
| S2 | 配置脚本 `apply`：新建 11 库对（全 `enabled=False`）+ 161 白名单行 + 新组 + 2 条审流配置 | 14/14 PASS |
| S3 | 幂等：再 `apply` 一次，库对/清单/组/审流计数**全不变** | 4/4 PASS |
| S4 | 白名单判定：161 行逐条 `_should_sync=True`；非清单表 =`False` | 2/2 PASS |
| S5 | **disabled 库对** → 真实源工单过审 → **0 镜像工单 + 0 history** | 2/2 PASS |
| S6 | **enabled 库对** → 真实源工单过审 → 生成 1 个镜像工单 + 1 条 history | 6/6 PASS |
| S7 | 审批链：镜像工单 `audit_auth_groups='3'`（非空、等于模板组值）、`group_id` = 新组 | 3/3 PASS |
| S8 | 清单外的表 → 不生成镜像工单，history 记 `skipped`（可追溯） | 2/2 PASS |
| S9 | 清理：工单/镜像/history/库对/清单/组/审流配置 **7 项计数全部回到基线** | 7/7 PASS |
| | **合计** | **48/48 PASS** |

S6 产出的真实镜像工单（源表 `accesscard_account` → Doris `ods_accard_accesscard_account_di`）：

```
ALTER TABLE `ods_accard_accesscard_account_di`
  ADD COLUMN phase3_drill_col INT NOT NULL DEFAULT 0 COMMENT 'phase3 drill';
```

⇒ 目标表名映射正确、源表名无残留、`enable_gh_ost` 强制为 False（Doris 不能用 gh-ost）。

S7 是本轮**最关键**的一项：镜像工单的 `audit_auth_groups` 来自
`WorkflowAuditSetting(group_id=新组, workflow_type=SQL_REVIEW)`。
若新组只建了 `resource_group` 没建审流配置，`create_audit()` 会**静默 fallback 留空**
（`sync_trigger.py` 里是 try/except + warning），页面看着正常但审批链是断的 ——
所以断言的是「**非空且等于模板组值**」，不是「没报错」。

### 7.2 演练过程中发现并修掉的 3 个脚本 bug

| # | 现象 | 根因 | 修法 |
|---|---|---|---|
| 1 | 配置脚本在 134 dev 直接退出：`没有已配的 Doris 库对, 无法推断表名后缀规则` | 脚本靠**已有 Doris 库对**推后缀候选；134 dev 一个 Doris 库对都没有 | 无已配库对时回落到模型默认 `df,di`（`DdlSyncPair.target_table_suffixes` 的 default） |
| 2 | 配置脚本 `apply` 后自检报 11 条「非清单表判定同步（应不同步）」 | **自检条件写反了**：`if not _should_sync(...)` 才报错 —— 判定其实是对的，是断言反了 | 改成 `if _should_sync(...)` 才报错。演练脚本里的同一项判定是正的，两者交叉验证才暴露出来 |
| 3 | 演练收尾 `AttributeError: 'ResourceGroup' object has no attribute 'user_set'` | M2M 反向名是 `users_set`（`Users.resource_group` 的默认 related_name） | 改成 `grp.users_set.clear()` |

另修了一处**假失败**：演练基线原本在「清上次残留」之前取，
把上次崩溃留下的组算进基线 → 收尾对比永远差 1 个组。改成清残留之后再取基线。

### 7.3 生产只读预检（110 prod，2026-11-23）

`scripts/_phase3_preflight_110.py` —— **不传任何文件**，代码经 echo 管道进 `manage.py shell`。

清单是 2026-11-23 从生产 Doris 扫出来的**快照**，写生产前必须确认「现场还是不是这样」。
做法：逐前缀把现场反解出的源表名排序取 md5，跟本地清单算出的 md5 比对。

| 前缀 | 现场表数 | 清单行数 | md5 |
|---|---|---|---|
| user | 50 | 50 | ✅ 一致 |
| wbar | 27 | 27 | ✅ 一致 |
| agcy | 20 | 20 | ✅ 一致 |
| wms | 12 | 12 | ✅ 一致 |
| factor | 11 | 11 | ✅ 一致 |
| pay | 11 | 11 | ✅ 一致 |
| act | 9 | 9 | ✅ 一致 |
| adv | 6 | 6 | ✅ 一致 |
| cert | 6 | 6 | ✅ 一致 |
| msg | 6 | 6 | ✅ 一致 |
| plat | 3 | 3 | ✅ 一致 |
| accard / bill | 144 / 29 | 已配（不在本轮清单内） | 现场白名单 == 反解结果 ✅ |

预检同时复核了：现场 334 张表 / 0 张不符合命名规则 / 后缀候选 `df,di` /
库对总数 21 / Doris 实例 id=39 `prod for doris` 172.20.2.203:9030 / 目标库 `ods` /
pair 22 与 pair 23 的白名单**仍**等于现场反解结果（没被人手改过）。

⇒ **清单与生产现场逐字节一致**，可以进入 apply。

## 8. 110 prod 上线记录

**上线时间**：2026-11-23 · **授权**：产品负责人当轮明确同意
**性质**：**纯配置变更** —— 不改代码、不重启服务、不碰任何业务库表

### 8.1 五步执行记录

| 步 | 动作 | 结果 |
|---|---|---|
| ① | scp `_phase3_doris_pairs.py` + `_phase3_manifest.py` 到 110 prod `/tmp/` | md5 双向校验一致（`55fd6c33…` / `5f69d709…`） |
| ② | `PHASE3_MODE=dry-run PHASE3_STRICT_TARGET=1` 严格预演 | `missing=0 orphan=0 unresolved=0`，**一行没写** |
| ③ | `PHASE3_MODE=apply PHASE3_STRICT_TARGET=1` 写入 | 新建 组 1 / 审流 2 / 库对 11 / 清单 161 / 操作日志 11，自检全过 |
| ④ | 上线后快照 + 逐字段对账 | **32/32 PASS**（见 §8.2） |
| ⑤ | 清理 110 prod `/tmp` 临时文件 | 已清；gunicorn + qcluster 均 `active`；应用代码目录**零改动** |

### 8.2 上线前后逐字段对账（32/32 PASS）

| 段 | 判据 | 结果 |
|---|---|---|
| A | 计数：库对 21→32 / 组 15→16 / 审流 33→35 / 清单行 1666→1827 / 操作日志 13→24 | 5/5 PASS |
| B | **已有 1666 行清单逐字节未动**（前 1666 行 md5 基线 `0cc447c2b88f2883c94e5ec4f8571742` == 上线后 **完全相同**） | 1/1 PASS |
| C | 已有 21 个库对逐字段一模一样（含白/黑名单行数） | 2/2 PASS |
| D | 已有 15 个组逐字段一模一样 | 2/2 PASS |
| E | 已有 33 条审流配置逐字段一模一样 | 2/2 PASS |
| F | 新增对象字段全对（11 库对全 `enabled=False` / 审批组=25 / 源实例=5 / 目标=Doris 39 + ods / 黑名单 0 行 / 白名单合计 161；新组 20 成员 + ding_webhook；新审流 2 条 `auth_groups='3'`） | 17/17 PASS |
| G | 业务数据未动：同步 history 54 / 工单 5106 / 历史镜像工单 34 —— **全部不变** | 3/3 PASS |

> **B 段是本次最强的证据**：新行是自增 id 追加在后面的，所以「前 1666 行的 md5 一模一样」
> ＝ 旧清单一个字节都没被碰过（不只是行数没变）。
> 快照落盘：`scripts/_phase3_prod_snapshot_baseline.json` / `_phase3_prod_snapshot_verify.json`。

### 8.2.1 真实 HTTP 页面验证（42/42 PASS）

`scripts/_phase3_http_110.py` —— 打**运行中的 gunicorn**（127.0.0.1:9123），
不传文件、会话 cookie 落 /tmp 用完即删。

| 段 | 内容 | 结果 |
|---|---|---|
| 列表页 | HTTP 200；11 个新库对名字全部出现；徽标分布 `ddlsync-badge disabled ×11` / `enabled ×21`；老的 2 个 Doris 库对仍在 | 17/17 PASS |
| 详情页 | 11 个新库对各自 HTTP 200；显示配对名 / **镜像工单审批组 = prod core for Doris** / 白名单表名 / Doris 表名映射区 / `启用状态：禁用` + `启用：否` | 22/22 PASS |
| 老库对 | pair 22 / pair 23 详情页 HTTP 200 且内容正常（`启用：是` 未变） | 2/2 PASS |
| | **合计** | **42/42 PASS** |

> **列表页本来就没有「审批组」列** —— 它的 "prod core" 字样全是**实例名**
> （`prod core for etc变更` / `prod core for history 变更`）。
> 审批组只在**详情页**展示。
> （这条踩坑写在 §9 的「本轮踩坑」里：断言写错时，先把页面原文抓下来看，别急着改产品代码。）

### 8.3 上线后现状

| 对象 | 上线前 | 上线后 |
|---|---|---|
| `ext_ddl_sync_pair` | 21（19 MySQL + 2 Doris） | **32**（19 MySQL + **13 Doris**） |
| `ext_ddl_sync_table` | 1666 | **1827**（+161 白名单） |
| `resource_group` | 15 | **16**（+「prod core for Doris」group_id=25，成员 20 人） |
| `workflow_audit_setting` | 33 | **35**（+group 25 的 type=1/2，`audit_auth_groups='3'`） |
| `DdlSyncAuditLog` | 13 | **24**（+11 条建库对操作日志） |
| `DdlSyncHistory` / `SqlWorkflow` / 镜像工单 | 54 / 5106 / 34 | **54 / 5106 / 34（未变）** |

新增 13 个 Doris 库对：

| 简称 | 源库 | 配对名 | 白名单 | 启用 |
|---|---|---|---|---|
| act | hly_activity | doris_ods_hly_activity | 9 | ❌ disabled |
| adv | hly_advertise | doris_ods_hly_advertise | 6 | ❌ disabled |
| agcy | hly_etc_agency | doris_ods_hly_etc_agency | 20 | ❌ disabled |
| cert | hly_certification | doris_ods_hly_certification | 6 | ❌ disabled |
| factor | hly_factoring | doris_ods_hly_factoring | 11 | ❌ disabled |
| msg | hly_message | doris_ods_hly_message | 6 | ❌ disabled |
| pay | hly_payment | doris_ods_hly_payment | 11 | ❌ disabled |
| plat | hly_platform | doris_ods_hly_platform | 3 | ❌ disabled |
| user | hly_usercenter | doris_ods_hly_usercenter | 50 | ❌ disabled |
| wbar | hly_whitebar | doris_ods_hly_whitebar | 27 | ❌ disabled |
| wms | hly_wms | doris_ods_hly_wms | 12 | ❌ disabled |

### 8.4 下一步（待产品负责人核对后逐个启用）

11 个库对**全部 disabled**，源工单过审时**不会**生成任何镜像工单。
产品负责人在「DDL 跨库同步」页面逐个核对清单后启用即可；
启用一个即生效一个，**不需要再次改代码或重启服务**。

启用顺序建议：从表数量少、变更面小的先启（plat 3 → adv/cert/msg 6 → act 9 → …），
每启一个观察一轮业务 DDL 的镜像工单产出是否正常，再启下一个。

### 8.5 回滚方式

全部是新增对象，回滚 = 删新增的部分，已有的 21 个库对 / 15 个组 / 33 条审流 / 1666 行清单
**一行都没动过**（§8.2 B~E 段已用 md5 + 逐字段证明），删掉新增的即可完全复原。

### 8.6 本轮踩坑（都是脚本/断言问题，**产品代码零改动**）

| # | 现象 | 根因 | 修法 |
|---|---|---|---|
| 1 | HTTP 验证脚本卡死 5 分钟无输出 | `HOST="root@172.20.2.110"` 又拼了一次 `root@%s` → `root@root@172.20.2.110`，ssh 一直重试 DNS | `HOST` 只写 IP，"root@" 由一处拼 |
| 2 | 断言「列表页含新审批组」失败 | 列表页**没有审批组列**，"prod core" 全是实例名 | 先抓页面原文看上下文，再改断言 —— 别急着改产品代码 |
| 3 | 断言「列表页 11 个禁用徽标」失败 | 列表页徽标 class 是 `ddlsync-badge disabled`（空格），详情页是 `ddlsync-badge-disabled`（连字符），两套命名 | 断言前先 `grep -o 'ddlsync-badge[ -][a-z-]+' \| sort \| uniq -c` 看真实 class |
| 4 | 对账断言「新库对白名单行数」失败 | **我的期望值写漏了一个 6**（adv/cert/msg 各 6 行，共三个 6），数据本身正确（合计 161） | 断言里同时校验行数**和合计数** |

另：验证用的会话 cookie 与 `django_session` 行已按「本轮创建时间窗口」精确清理
（9 行），`/tmp` 临时文件已删；其余历史会话未动。



## 9. 关联文件

- `scripts/_phase3_doris_pairs.py` —— **配置脚本**（dry-run / apply，幂等）
- `scripts/_phase3_manifest.py` —— **静态清单**（11 库对 + 161 行白名单，纯数据，可评审）
- `scripts/_phase3_gen_manifest.py` —— 静态清单生成器（从清单素材生成）
- `scripts/_phase3_probe_prefix_map.py` —— 110 prod 只读：反推「库简称→源库」映射
- `scripts/_phase3_drill_134dev.py` —— 134 dev 端到端真跑演练（48 项断言）
- `scripts/_phase3_preflight_110.py` —— 110 prod 只读预检（逐前缀 md5 对账）
- `scripts/_phase3_prod_snapshot.py` —— 110 prod 只读：上线前/后**基线快照**（含全量清单行 md5）
- `scripts/_phase3_prod_recon.py` —— 上线前后快照**逐字段对账**（32 项判据）
- `scripts/_phase3_prod_snapshot_baseline.json` / `_phase3_prod_snapshot_verify.json` —— 快照存档
- `scripts/_phase3_probe_pairs.py` / `_phase3_probe_groups.py` / `_phase3_probe_whitelist_rule.py` /
  `_phase3_probe_approval.py` / `_phase3_probe_members.py` / `_phase3_probe_134dev.py` /
  `_phase3_probe_134dev_tables.py` —— 只读勘查脚本
- `sql/utils/workflow_audit.py` —— `generate_audit_setting()`（新组必须配审批流配置的依据）
- `sql/extensions/ddl_sync/services/sync_trigger.py` —— `_should_sync`（白名单 = 同步范围）、
  `create_target_workflow`（Doris 强制 `enable_gh_ost=False`；审流缺失时**静默**留空）
- `sql/extensions/ddl_sync/models.py` —— `DdlSyncPair` / `DdlSyncTable`
- `sql/models.py` —— `ResourceGroup` / `WorkflowAuditSetting`
