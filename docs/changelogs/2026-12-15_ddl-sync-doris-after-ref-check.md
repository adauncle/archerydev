# Doris 镜像工单：ADD COLUMN 的 AFTER 引用检测（引用的列在该子句执行时还不存在）

> 日期：2026-12-15
> 类型：feat（新增检测）+ fix（避免生成 Doris 必拒的语句）
> 影响模块：`sql/extensions/ddl_sync/services/sync_trigger.py`（Doris 目标库翻译层）
> 关联：`docs/changelogs/2026-12-15_ddl-sync-doris-add-column-duplicated.md`（同日修复的 `ADD COLUMN` 拼两遍）、
> `docs/changelogs/2026-12-10_ddl-sync-doris-modify-column-strip.md`（Doris 侧只同步 ADD COLUMN 的口径）、
> `docs/changelogs/2026-12-14_ddl-sync-doris-modify-comment-only.md`（MODIFY COLUMN 只同步 comment）

---

## 1. 症状

产品负责人指出源工单 **wf#5218**（`http://prodarchery.ahggwl.com:9123/detail/5218/`）里有一条 ALTER 存在**子句间的列引用**：

```sql
ALTER TABLE `enterprise_price_discount_item`
  modify COLUMN `service_strategy_id` BIGINT DEFAULT NULL COMMENT '...' AFTER `pay_mode`,
  ADD COLUMN `equity_servicefee_id` BIGINT DEFAULT NULL COMMENT '...' AFTER `service_strategy_id`,
  modify COLUMN `service_fee_discount` VARCHAR(512) DEFAULT NULL COMMENT '...' AFTER `equity_servicefee_id`,
  ADD KEY `idx_service_strategy_id` (`service_strategy_id`),
  ADD KEY `idx_equity_servicefee_id` (`equity_servicefee_id`)
```

第 3 个子句 `modify COLUMN service_fee_discount ... AFTER equity_servicefee_id` 里，
被引用的 `equity_servicefee_id` 是**本语句中才新增**的列 ——
子句按顺序执行时，**执行到这一条它还不存在**。

同一形态也出现在 wf#5218 的第 1 条语句（`pricing_price_discount_item`，纯 ADD COLUMN）：

```sql
ADD COLUMN `service_strategy_id` ... AFTER `pay_mode`,
ADD COLUMN `equity_servicefee_id` ... AFTER `service_strategy_id`,      -- 引用前面才 ADD 的列
ADD COLUMN `service_fee_discount` ... AFTER `equity_servicefee_id`      -- 引用前面才 ADD 的列
```

MySQL 允许这种写法（子句按顺序生效，引用得到），**Doris 不允许**。

## 2. Doris 的实际行为（134 dev 真 Doris 实测，Doris 4.0.8）

测试库 `db_test`，每条用独立测试表，跑完 DROP。

| # | 形态 | Doris 结果 |
|---|---|---|
| T1 | `ADD COLUMN c1 ... AFTER c2, ADD COLUMN c2 ...`（引用**后面**才 ADD 的列） | **拒**：`Column[c2] does not found` |
| T2 | `ADD COLUMN c1 ... AFTER no_such_col`（目标表没有这一列） | **拒**：`Column[no_such_col] does not found` |
| T3 | `ADD COLUMN c1 ...`（不带 AFTER） | **接受**，列追加到末尾 |
| T4 | `ADD COLUMN c1 ... AFTER service_strategy_id`（列已存在） | **接受** |
| T5 | `ADD COLUMN c2 ... AFTER service_strategy_id, ADD COLUMN c1 ... AFTER c2`（引用**前面**才 ADD 的列） | **接受** —— 顺序依赖成立 |
| T6 | `ADD COLUMN pay_mode ...`（列已存在） | **拒**：`Can not add column which already exists in base table: pay_mode` |
| T7 | `MODIFY COLUMN pay_mode ... COMMENT 'x' AFTER no_such_col` | **拒**：`Column[no_such_col] does not exist` |

三条关键结论：

1. **Doris 按顺序应用子句**（T5 通过），所以「引用前面子句才 ADD 的列」是**合法**的 ——
   判据不能用「本语句里有没有这一列」。
2. **引用在执行时还不存在的列 ⇒ 直接拒**（T1 / T2），错误形态是 `Column[x] does not found`。
3. **Doris 的 ALTER 是原子的** —— 被拒时同一条 ALTER 里的其它列**一起回滚**（T1 / T2 的表结构没变），
   即「一个列加不上，整条白发」。

## 3. 判据

> **AFTER 引用的列，必须在「该子句执行时」已存在。**

即引用列 ∈ 下面三者之一：

1. **目标 Doris 表已有**的列；
2. **本语句前面**的子句已经 ADD 的列（T5：合法）；
3. 本镜像工单里**前面语句**已经 ADD 的列（同一个源工单的多条 ALTER 顺序执行）。

其余（引用列由**后面**的子句才 ADD，或目标表压根没有）⇒ **非法**，Doris 必拒。

### 3.1 为什么不能只看「语句级顺序」

T1 与 T2 是两类不同的非法：

- T1（引用后面才 ADD 的列）：**纯语句级**就能判定，不需要查库；
- T2（目标表没有这一列）：必须查 Doris 目标表结构才知道。

而 T5 说明「引用前面才 ADD 的列」合法 —— 只做语句级判定会把 T5 误伤成非法。

⇒ **两条规则都要**：语句级判定负责「后面才 ADD」，目标表结构负责「压根没有」。

## 4. 修法

### 4.1 翻译层新增 AFTER 引用检测

`sync_trigger.py` 新增三个辅助函数 + 一个判定函数：

| 函数 | 作用 |
|---|---|
| `_doris_clause_column(part)` | 取裸列定义里的列名 |
| `_doris_after_clause(part)` | 取列定义**末尾**的 `AFTER <列名>`（只认顶层、不在引号/括号里） |
| `_strip_doris_after(part)` | 剥掉末尾的 `AFTER <列名>` |
| `_doris_after_ref_plan(parts, target_table, meta_fetcher)` | 逐个子句判定 AFTER 引用是否合法 |

判定逻辑：

```
ref ∈ 前面子句已 ADD 的列           -> 合法, 保留 AFTER
ref ∈ 目标表已有 / 本工单前面语句已 ADD -> 合法, 保留 AFTER
ref ∈ 后面子句才 ADD 的列           -> 非法 (顺序问题), 剥 AFTER
ref 在目标表里没有                  -> 非法 (列不存在), 剥 AFTER
Doris 查不动 (meta_fetcher 取不到)   -> 不做无法证实的改动, 保留 AFTER
```

### 4.2 违规时的动作：剥掉 AFTER，列照加

**不整条跳过** —— 列必须加上，否则下游缺列；ODS 镜像表的**列顺序**不影响数据正确性。

剥掉 AFTER 后 Doris 把该列追加到末尾（T3 实测接受），
转换说明里写明「哪一列的 AFTER 引用无效、为什么无效」，供 DBA 追溯。

### 4.3 审计留痕

新增 `after_fixed` 结果项，在 `_sync_doris_pair()` 里**单独留一条 history 审计**
（与 2026-12-10 的「被剥掉的列级子句」同一套路）：

```
列 `X` AFTER `Y` —— <原因>
```

⇒ DBA 在镜像工单里看到 `synced` 的同时，也能看到「这一列的列位置与源库不同」。

### 4.4 跨语句的列（同一源工单的多条 ALTER）

同一个源工单的多条 ALTER 会进**同一个镜像工单**、顺序执行，
所以语句 2 可以合法引用语句 1 新增的列。

翻译层逐条转换时，Doris 目标表的结构快照是**转换时刻**的（语句还没执行），
查不到语句 1 刚加的列 —— 会误判成「目标表没有这一列」。

⇒ `_convert_doris_add_column()` 增加 `known_columns` 参数（本次工单里前面语句已 ADD 的列），
转换结果回传 `added_columns`，由 `_sync_doris_pair()` 按目标表累加。

### 4.5 注释同步路径天然安全

2026-12-14 引入的「MODIFY COLUMN 只同步 comment」生成的片段是
`MODIFY COLUMN \`c\` <类型> [DEFAULT ...] COMMENT '...'`
—— **不带 AFTER**（位置语义在「只改注释」时无关紧要），
所以 T7 那条 `Column[x] does not exist` 的坑不会从这条路进来。
本次顺带补一条单测把这个边界钉住。

## 5. 验证

> 环境：134 dev（`172.20.2.134`，`/opt/archery/prod`）—— 唯一真跑场地。
> Doris 实例 id=13（`172.20.2.134:9030`），测试库 `db_test`。

### 5.1 单测

新增 `tests/test_ddl_sync_doris_after_ref.py`（**20 项全绿**），覆盖：

- 生产原语句（wf#5218 第 1、2 条）→ 翻译输出**逐字节不变**（零回归）；
  第 1 条再加一个「能查到目标表结构」的变体（判据更严时也不能变）；
- T1 形态（引用后面才 ADD 的列）→ AFTER 被剥掉，列照加，原因写进说明与 `after_fixed`；
- T2 形态（目标表没有这一列，查得到结构时）→ AFTER 被剥掉；
- T4 形态（引用已存在的列）→ AFTER 保留；
- T5 形态（引用前面才 ADD 的列）→ AFTER **保留**（不得误伤）；
- 查不到目标表结构时 → 保留 AFTER（不做无法证实的改动）；不传 fetcher 时同理；
- 跨语句引用（`known_columns`）→ AFTER 保留；`added_columns` 正确回报；
- `COMMENT '取值 AFTER 某个上游字段'` / `DEFAULT 'AFTER'` 这类字样不被当成列位置引用；
- AFTER 不在末尾 → 不当成引用；解析函数与剥除函数的行为；
- 注释同步片段**不带 AFTER**（T7 边界）。

`tests/ --reuse-db -k ddl_sync`：**309 passed / 0 failed**（改动前 289 项 + 新增 20 项）。

### 5.2 134 dev 端到端（A/B 对照 + 真 Doris）

用**生产同款列名**的语句（产品负责人指出的那种形态）过「改动前 / 改动后」两个版本的翻译层，
再把各自生成的语句发给 134 dev 的真 Doris：

```sql
ALTER TABLE `t1`
  ADD COLUMN `service_fee_discount` VARCHAR(512) DEFAULT NULL COMMENT '服务费折扣JSON' AFTER `equity_servicefee_id`,
  ADD COLUMN `equity_servicefee_id` BIGINT DEFAULT NULL COMMENT '关联权益服务费配置信息ID' AFTER `service_strategy_id`
```

| 版本 | 翻译结果 | 打到真 Doris | 表结构 |
|---|---|---|---|
| 改动前 | ``... AFTER `equity_servicefee_id`, ADD COLUMN `equity_servicefee_id` ...`` | **拒绝**：`Column[equity_servicefee_id] does not found` | **一个列都没落地**（只剩 `id, pay_mode, service_strategy_id`）⇒ 原子回滚 |
| 改动后 | ``ADD COLUMN `service_fee_discount` ..., ADD COLUMN `equity_servicefee_id` ... AFTER `service_strategy_id``` （AFTER 已剥） | **接受** | `id, pay_mode, service_strategy_id, equity_servicefee_id, service_fee_discount` ⇒ 两个列都落地 |

⇒ **A/B 对照成立**：改动前被真 Doris 拒且**整条回滚**，改动后被接受且列真的落地。

改动后的转换说明（进 history / 日志）：

```
已忽略无效的 AFTER 列位置引用 (列已同步, 但列顺序与源库不同):
列 `service_fee_discount` AFTER `equity_servicefee_id` —— AFTER 引用的列 `equity_servicefee_id`
是本语句**后面**的子句才新增的 —— Doris 按顺序应用子句, 执行到本子句时该列还不存在
```

### 5.3 全仓回归

见本文件 §7。

## 6. 影响面与已知边界

- 只影响 **Doris 目标库**的翻译层，MySQL 目标库路径完全不受影响；
- 判定用的是**目标表结构 + 本语句/本工单的 ADD 集合**，不依赖源库；
- 「Doris 查不动目标表结构」时**不剥 AFTER**（无法证实非法）——
  宁可保留现状让 Doris 报错，也不做无法证实的改动；
- 列位置与源库不一致**只影响展示顺序**，不影响数据正确性；
- 本次**不改**「新增一个已存在的列」这类幂等问题（见 §8）。

## 7. 全仓回归

`pytest tests/ --reuse-db`：**921 收集 / 914 passed / 7 failed**。

失败的 7 项全部是**改动前就存在**的钉钉 OA 夹具问题，失败集合与基线完全一致
（`tests/test_dingtalk_person_notifier.py` 5 项 + `tests/test_dingtalk_oa_integration.py` 2 项），
与本次改动无关 ⇒ **零回归**。

## 8. 遗留：镜像工单 #5275 的真实状态（2026-12-15 复核）

上一版 changelog 里「需要 DBA 重新触发同步，把 `equity_servicefee_id` 列补上」的说法**不成立**，本次复核纠正：

110 prod 只读核对（`SHOW COLUMNS` + `information_schema`，零写库）：

| 源表 | Doris 目标表 | 列名集合 | 类型差异 |
|---|---|---|---|
| `enterprise_price_discount_item` | `ods_accard_enterprise_price_discount_item_df` | 23 = 23，**完全一致** | 仅 varchar 放大（`varchar(20)` → `varchar(65533)`，2026-11-27 决策的预期结果） |
| `pricing_price_discount_item` | `ods_accard_pricing_price_discount_item_df` | 23 = 23，**完全一致** | 同上 |

⇒ **`equity_servicefee_id` 列早就在目标表里了**（注释也与源表一致），**不需要重新触发同步补列**。

而且**重新触发会失败**：翻译出的 `ADD COLUMN \`equity_servicefee_id\` ...` 会撞上 T6 ——
`Can not add column which already exists in base table: equity_servicefee_id`，
Doris 的 ALTER 又是原子的 ⇒ 整条镜像工单失败。

⇒ 「新增一个已存在的列」的**幂等处理**（目标表已有该列就跳过它）是另一个独立缺口，
本次**不做**（超出「加一个 AFTER 检测」的范围），单独立项。

## 9. 110 prod 上线记录

> 授权：产品负责人当轮明确同意「发布到 110 prod」。
> 目标：`/dbdata/archery_v114_c9236a0`（v1.14.0 + 6 MR patch，Django 4.2.30，MySQL 5.7.44）。
> 服务：`archery-v114-gunicorn.service`（9123）/ `archery-v114-qcluster.service`。

### 9.1 发布前体检

线上 `sync_trigger.py` 的 md5 = `7695e1e80bf9e18f4b0f712c89356f73`
= 同日发布的「ADD COLUMN 拼两遍」修复版 ⇒ 线上没有本仓库之外的独有改动，
**整文件覆盖完全等价于只落本次修复**。

### 9.2 备份锚点

`/dbdata/archery_v114_c9236a0/_bak_doris_after_ref_20261215/sql/extensions/ddl_sync/services/sync_trigger.py`
（md5 `7695e1e80bf9e18f4b0f712c89356f73`；回滚 = 拷回原位 + 重启两个服务）。

### 9.3 推送与校验

- 1 个文件 scp 推送，**双向 md5 MATCH**：发布前 `7695e1e8…` → 发布后 `81a50748…`
- 属主还原 `archery:archery`，权限 664（与原文件一致）
- `py_compile` 通过

### 9.4 重启与发布后核验

- `archery-v114-gunicorn` **20:13:59** 重启 → active；`archery-v114-qcluster` **20:13:59** 重启 → active
  —— 一并重启的原因：`sync_trigger.py` 里注册了 `post_save` 信号监听器
  （`workflow_passed` -> 触发跨库同步），qcluster 进程也持有这份模块，
  两个进程必须跑同一份代码
- journal：过滤掉 gunicorn 正常关停日志（`Worker ... was sent SIGTERM!`）后**0 报错**；
  qcluster 同样 0 报错
- 发布后 md5 复查 = `81a50748…`（一致）
- 公网 `prodarchery.ahggwl.com:9123`：`/` / `/gh_ost/admin_list/` / `/ddl_sync/` /
  `/gh_ost/rebuild/progress/pending/` 全部 302

### 9.5 重启前只读干跑（零写库）

用**生产原语句**过 110 prod 上的翻译层：

| 输入 | 结果 |
|---|---|
| 语句 1（纯 ADD COLUMN 多列） | 3 个 `ADD COLUMN`；AFTER 全部保留（引用的是**前面**才 ADD 的列 -> 合法）；第 3 个 varchar 列已放大到 `VARCHAR(65533)` ✅ |
| 语句 2（MODIFY 混合） | `ADD COLUMN` 只出现 1 次；AFTER `service_strategy_id` 保留 ✅ |
| 顺序违规形态（AFTER 引用**后面**才 ADD 的列） | AFTER 被剥掉，原因写进说明与 `after_fixed` ✅ |
| 写库 | **0 次 INSERT/UPDATE/DELETE**（全程只做纯函数翻译 + SELECT） |

### 9.6 未做的事（按红线）

- 110 prod **不真跑镜像同步**（110 只 dry-run 留证据），真实业务库不碰；
- 未触发任何工单 / 审计写入，未改镜像工单 #5275 的任何数据；
- §8 提到的「新增一个已存在的列」幂等处理**未包含在本次发布里**（另立一轮做）。
