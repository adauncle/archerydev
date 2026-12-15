# Doris 镜像工单：新增一个目标表**已有**的列（幂等处理）

> 日期：2026-12-15
> 类型：fix（镜像工单生成层缺幂等 → 重触发同步必失败）
> 影响模块：`sql/extensions/ddl_sync/services/sync_trigger.py`（Doris 目标库翻译层）
> 关联：`docs/changelogs/2026-12-15_ddl-sync-doris-after-ref-check.md`（同日做的 AFTER 引用检测）、
> `docs/changelogs/2026-12-15_ddl-sync-doris-add-column-duplicated.md`（同日修复的 `ADD COLUMN` 拼两遍）、
> `docs/changelogs/2026-12-14_ddl-sync-doris-modify-comment-only.md`（只改注释的 MODIFY 路径，本次复用）

---

## 1. 症状

翻译层把源工单的 `ADD COLUMN` 原样翻译给 Doris，**不检查目标表是不是已经有这一列**。

134 dev 真 Doris 4.0.8 实测：

```
ALTER TABLE `t` ADD COLUMN `pay_mode` INT NULL;
=> (1105, "errCode = 2, detailMessage = Can not add column which already exists in base table: pay_mode")
```

Doris 的 ALTER 是**原子**的 ⇒ 这条 ALTER 里的**其它列也一起加不上**。

### 1.1 生产上的具体表现

110 prod 只读核对（`SHOW COLUMNS` + `information_schema`，零写库）：

| 源表 | Doris 目标表 | 列名集合 | 类型差异 |
|---|---|---|---|
| `enterprise_price_discount_item` | `ods_accard_enterprise_price_discount_item_df` | 23 = 23，**完全一致** | 仅 varchar 放大（`varchar(20)` → `varchar(65533)`，2026-11-27 决策的预期结果） |
| `pricing_price_discount_item` | `ods_accard_pricing_price_discount_item_df` | 23 = 23，**完全一致** | 同上 |

⇒ `equity_servicefee_id` **早就在目标表里了**（注释也与源表一致）。

但源工单 wf#5218 的镜像工单 #5275 里仍然有：

```sql
ALTER TABLE `ods_accard_enterprise_price_discount_item_df`
  ADD COLUMN `equity_servicefee_id` BIGINT DEFAULT NULL
  COMMENT '关联权益服务费配置信息ID' AFTER `service_strategy_id`;
```

⇒ **重新触发这次同步会失败**：`Can not add column which already exists in base table: equity_servicefee_id`。

## 2. 根因

镜像表不是「源表结构的影子」，而是**独立演进的实体**：

1. 镜像表可以在源工单过审**之后**才被创建（表级同步 / 人工建表 / 历史遗留）；
2. 同一个源工单**重新触发**同步时，上一轮已经加过的列还在；
3. 同一个镜像工单里**多条语句**也可能重复 ADD 同一列。

翻译层对这些情况**没有任何检查** ⇒ 每次都无条件发 `ADD COLUMN` ⇒ Doris 拒。

## 3. 判据与动作

对每个 `ADD COLUMN` 子句，先看**目标表里是不是已经有这一列**：

| 情况 | 动作 | 理由 |
|---|---|---|
| 目标表**没有**这一列 | 正常 ADD | — |
| 目标表**有**，类型一致 + 注释一致 | **跳过该列** | 幂等：无需变更（重复 ADD 必被 Doris 拒） |
| 目标表**有**，类型一致 + 注释**不一致** | **只同步注释**（复用 2026-12-14 的 comment-only MODIFY 路径） | Doris 支持只改 comment；源工单的意图就是「这一列的注释是 X」 |
| 目标表**有**，**类型不一致** | 跳过该列 + 留痕 | Doris 的类型变更受限（value column 不支持 NOT NULL 等），不自动改 |
| Doris **查不动**目标表结构 | 正常 ADD（不做无法证实的改动） | 查不动证明不了「已有」 |

另外两处「重复 ADD」也一并拦掉（目标表快照是**转换时刻**的，查不到还没执行的语句刚加的列）：

| 情况 | 动作 |
|---|---|
| **本镜像工单前面语句**已经 ADD 过这一列 | 跳过（否则同工单内第二条语句又撞「已存在」） |
| **本语句前面的子句**已经 ADD 过这一列 | 跳过（同一条 ALTER 里重复 ADD） |

## 4. 修法

### 4.1 翻译层

`_convert_doris_add_column()` 的片段循环里，在 varchar 放大**之后**做幂等判定
（放大之后才能拿到「最终要发给 Doris 的类型」）：

- 新增 `_doris_declared_type(part)`：取列定义声明的类型（保留括号里的长度/精度）；
- 新增 `_doris_declared_comment(part)`：取列定义声明的注释（没声明返回 `None`）；
- 新增 `_doris_type_equal(a, b)`：类型比较（**只**比小写 + 去空白，
  **保留**括号里的长度/精度 —— 用现成的 `_normalize_type` 会把 `varchar(20)` 和
  `varchar(65533)` 判成同一个，那会掩盖截断风险）；
- 命中「已有该列」时：跳过该列 / 只同步注释，并记进新的结果项 `already_existing`。

### 4.2 跨语句的重复

`_convert_doris_add_column()` 增加 `known_columns` 参数（同 AFTER 检测那轮加的），
`_sync_doris_pair()` 把**前面语句**新增的列累加进去 ⇒ 后面语句不会重复 ADD。

### 4.3 留痕

- 转换说明（note）里写明「哪一列因为目标表已有而被跳过、为什么」；
- `_sync_doris_pair()` 单独留一条 history 审计
  （与「被剥掉的列级子句」「AFTER 引用无效」同一套路）：

```
以下列在 Doris 目标表已存在, 已跳过 (未重复 ADD): 列 `equity_servicefee_id` —— 目标表已有该列且结构一致, 无需变更
```

⇒ DBA 在镜像工单里看到 `synced` 的同时，也能看到「这一列本来就在，没重复加」。

## 5. 验证

> 环境：134 dev（`172.20.2.134`，`/opt/archery/prod`）—— 唯一真跑场地。
> Doris 实例 id=13（`172.20.2.134:9030`），测试库 `db_test`。

### 5.1 单测

新增 `tests/test_ddl_sync_doris_add_existing_column.py`（**14 项全绿**），覆盖：

- 目标表**没有**该列 → 正常 ADD（零回归）；不传 fetcher / 查不动目标表结构 → 同样正常 ADD；
- 目标表**有**该列 + 结构一致 → 跳过该列，SQL 里没有它，原因写进说明与 `already_existing`；
- 目标表**有**该列 + 注释不同 → 只生成 comment-only MODIFY（**不带** ADD，不带 `NOT NULL`）；
- 目标表**有**该列 + 类型不同 → 跳过 + 留痕（不生成任何变更）；
- 源工单**没声明注释** → 不去动目标表已有的注释（不声明 ≠ 声明空）；
- 类型比较**保留长度/精度**（`varchar(20)` ≠ `varchar(65533)`）；
- 本语句前面子句已 ADD 同一列 → 跳过第二处；
- `known_columns`（本工单前面语句已 ADD）→ 跳过；
- 一条语句里「已存在 + 新增」混合 → 只 ADD 新增的那一列；
- 生产原语句（wf#5218 第 1、2 条）→ 目标表已有那些列时**不再生成重复 ADD**；
  目标表还没有时 → 照旧 ADD（零回归）。

另更新 1 条既有断言：
`tests/test_ddl_sync_doris_after_ref.py::test_prod_stmt1_with_meta_fetcher_output_unchanged`
—— 原先假目标表「已有那三列」，在幂等处理下正确行为变成**跳过**（不是「输出逐字节不变」）；
改为假目标表**只**有被引用的 `pay_mode`（那三列是这次要 ADD 的，目标表还没有）
⇒ 输出逐字节不变、AFTER 全保留；「目标表已经有了」的情形由本文件的新单测覆盖。

`tests/ --reuse-db -k ddl_sync`：**323 passed / 0 failed**（上一轮 309 项 + 新增 14 项）。

### 5.2 134 dev 端到端（A/B 对照 + 真 Doris）

改动前 = `94f46d2`（已发布到 110 prod 的 AFTER 检测版，无幂等处理）；
改动后 = 工作区。**翻译层要真查 Doris 表结构才会走幂等分支**，所以 A/B 脚本里
用的是按真表结构（`SHOW COLUMNS` 取类型 + `information_schema` 取注释）实现的取值器。

**场景 A：同一条 ALTER 里「已存在的列」+「新列」**

| 版本 | 翻译结果 | 打到真 Doris | 表结构 |
|---|---|---|---|
| 改动前 | ``ADD COLUMN `pay_mode` INT NULL, ADD COLUMN `newcol` BIGINT DEFAULT NULL`` | **拒绝**：`Can not add column which already exists in base table: pay_mode` | **新列也没落地**（只剩 `id, pay_mode`）⇒ 原子回滚 |
| 改动后 | ``ADD COLUMN `newcol` BIGINT DEFAULT NULL``（`pay_mode` 被跳过） | **接受** | `id, pay_mode, newcol` ⇒ 新列落地 |

**场景 B：目标表已有该列，注释不同**

| 版本 | 翻译结果 | 打到真 Doris | 注释（等 schema change 结束） |
|---|---|---|---|
| 改动前 | ``ADD COLUMN `pay_mode` INT NULL COMMENT '新注释'`` | **拒绝**：`Can not add column which already exists...` | `原注释` |
| 改动后 | ``MODIFY COLUMN `pay_mode` int COMMENT '新注释'`` | **接受** | **`新注释`** ✅ |

⇒ **A/B 对照成立**：改动前被真 Doris 拒且**整条回滚**，改动后跳过已存在的列 / 只同步注释。

> 顺带实证一条机制：**Doris 的 schema change 是异步的** ——
> `MODIFY COLUMN ... COMMENT` 返回成功后，表还处于 `SCHEMA_CHANGE` 状态、
> 注释**尚未生效**；此时 `DROP TABLE` 会被拒
> （`The table's state is SCHEMA_CHANGE, cannot be dropped`）。
> ⇒ 断言注释是否生效、以及删测试表，都必须**轮询等待** schema change 结束。

### 5.3 全仓回归

见本文件 §7。

## 6. 影响面与已知边界

- 只影响 **Doris 目标库**的翻译层，MySQL 目标库路径完全不受影响；
- 目标表**查不到**该列 → 正常 ADD（与既有行为一致，零回归）；
- 列名**大小写不一致**时不做匹配（源表与镜像表的列名来自同一份 DDL，大小写天然一致；
  真出现不一致，Doris 会报「已存在」，可从审计里看出来）；
- 「目标表已有该列但**类型不一致**」只留痕、不自动改类型（Doris 的类型变更受限，
  自动改的风险大于收益）；
- 本次**不改** 110 prod 的任何存量数据与工单。

## 7. 全仓回归

`pytest tests/ --reuse-db`：**935 收集 / 928 passed / 7 failed**。

失败的 7 项全部是**改动前就存在**的钉钉 OA 夹具问题，失败集合与基线完全一致
（`tests/test_dingtalk_person_notifier.py` 5 项 + `tests/test_dingtalk_oa_integration.py` 2 项），
与本次改动无关 ⇒ **零回归**。

## 8. 遗留

- 本次只改翻译层，**不改已生成的镜像工单 #5275**（它当前是 `workflow_exception`）；
- 修完之后，**重新触发 wf#5218 的同步是安全的**：三列在目标表都已存在且结构一致
  ⇒ 全部跳过 ⇒ 不产生任何 Doris 变更 ⇒ 镜像工单正常结束（幂等空跑），
  不再撞「已存在」；
- 同源工单 wf#5218 的第 3、4、5 条语句是 `MODIFY COLUMN remark varchar(2048)` ——
  类型变更在 Doris 侧不做（该层只同步 ADD COLUMN 与注释），属既有口径，不在本次范围。

## 9. 110 prod 上线记录

> 授权：产品负责人当轮在选项里明确选了「做，作为独立改动（含发布）」。
> 目标：`/dbdata/archery_v114_c9236a0`（v1.14.0 + 6 MR patch，Django 4.2.30，MySQL 5.7.44）。
> 服务：`archery-v114-gunicorn.service`（9123）/ `archery-v114-qcluster.service`。

### 9.1 发布前体检

线上 `sync_trigger.py` 的 md5 = `81a50748cfda27797a5bd01145ef86b4`
= 同日发布的「AFTER 引用检测」版 ⇒ 线上没有本仓库之外的独有改动，
**整文件覆盖完全等价于只落本次修复**。

### 9.2 备份锚点

`/dbdata/archery_v114_c9236a0/_bak_doris_add_existing_20261215/sql/extensions/ddl_sync/services/sync_trigger.py`
（md5 `81a50748cfda27797a5bd01145ef86b4`；回滚 = 拷回原位 + 重启两个服务）。

### 9.3 推送与校验

- 1 个文件 scp 推送，**双向 md5 MATCH**：发布前 `81a50748…` → 发布后 `fa95c801…`
- 属主还原 `archery:archery`，权限 664（与原文件一致）
- `py_compile` 通过

### 9.4 重启与发布后核验

- `archery-v114-gunicorn` **20:25:07** 重启 → active；`archery-v114-qcluster` **20:25:07** 重启 → active
  —— 一并重启的原因：`sync_trigger.py` 里注册了 `post_save` 信号监听器
  （`workflow_passed` -> 触发跨库同步），qcluster 进程也持有这份模块，
  两个进程必须跑同一份代码
- journal：过滤掉 gunicorn 正常关停日志（`Worker ... was sent SIGTERM!`）后**0 报错**；
  qcluster 同样 0 报错
- 发布后 md5 复查 = `fa95c801…`（一致）
- 公网 `prodarchery.ahggwl.com:9123`：`/` / `/ddl_sync/` / `/gh_ost/admin_list/` 全部 302

### 9.5 重启前只读干跑（零写库）

用**生产原语句** + **真实 Doris 目标表结构**（`SHOW COLUMNS` + `information_schema`）
过 110 prod 上的翻译层：

| 输入 | 结果 |
|---|---|
| 生产语句 1（`pricing_price_discount_item`，纯 ADD COLUMN 三列） | **不生成任何语句** ⇒ 幂等空跑；三列都已在目标表 ✅ |
| 生产语句 2（`enterprise_price_discount_item`，MODIFY+ADD 混合） | **不生成任何语句** ⇒ 幂等空跑；`equity_servicefee_id` 已在目标表 ✅ |
| 目标表**没有**的新列 | 照旧生成 `ADD COLUMN` ✅ |
| 写库 | **0 次 INSERT/UPDATE/DELETE**（全程 SELECT + 纯函数翻译） |

⇒ **重新触发 wf#5218 的同步现在是安全的**：全部列都已存在 ⇒ 空跑 ⇒ 不产生任何 Doris 变更。

### 9.6 顺带暴露的一处存量漂移（已留痕，未自动改）

干跑里 `pricing` 目标表 `ods_accard_pricing_price_discount_item_df` 的
`service_fee_discount` 类型是 **`varchar(512)`**，而翻译层按 2026-11-27 决策会放大成
`varchar(65533)` ⇒ 判定为「类型不一致」⇒ 跳过 + 留痕。

- 成因：这列是**老翻译层**（放大规则还没生效时）落的，宽度停在 512；
- 影响：Doris 的 `VARCHAR(M)` 是**字节数**，MySQL 的 `varchar(512)` 是字符数
  （utf8mb4 最多 2048 字节）⇒ 该列存在**截断风险**；
- `enterprise` 目标表的那一列已经是 `varchar(65533)` ✅（不受影响）；
- 本次**不自动改**（对已有列做类型变更的风险大于收益），已在镜像工单的审计里留痕，
  需 DBA 评估后手工处理。

### 9.7 未做的事（按红线）

- 110 prod **不真跑镜像同步**（110 只 dry-run 留证据），真实业务库不碰；
- 未触发任何工单 / 审计写入，未改镜像工单 #5275 的任何数据；
- 未对任何 Doris 已有列做类型变更。
