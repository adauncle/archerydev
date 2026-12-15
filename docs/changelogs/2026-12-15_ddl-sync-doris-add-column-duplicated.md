# Doris 镜像工单：MODIFY+ADD COLUMN 混合 ALTER 被翻译成 "ADD COLUMN ADD COLUMN"

> 日期：2026-12-15
> 类型：fix（回归 —— 2026-12-14 的「MODIFY COLUMN 只同步 comment」改动引入）
> 影响模块：`sql/extensions/ddl_sync/services/sync_trigger.py`（Doris 目标库翻译层）
> 关联：`docs/changelogs/2026-12-14_ddl-sync-doris-modify-comment-only.md`（引入本次回归的改动）、
> `docs/changelogs/2026-12-10_ddl-sync-doris-modify-column-strip.md`（Doris 侧只同步 ADD COLUMN 的口径）、
> `docs/changelogs/2026-11-27_ddl-sync-doris-varchar-65533.md`（varchar 统一放大到 65533）

---

## 1. 症状

生产 Doris 跨库同步镜像工单 **#5275**（`[镜像] 新套餐折扣修改表变更`，源工单 **wf#5218**）执行失败：

```
异常信息: (1105, "errCode = 2, detailMessage = \nno viable alternative at input 'ADD COLUMN ADD'(line 1, pos 70)\n")
联动说明: 镜像工单 #5275 status=workflow_exception → DdlSyncHistory 联动切 failed
```

失败语句（镜像工单里的第 2 条）：

```sql
ALTER TABLE `ods_accard_enterprise_price_discount_item_df`
  ADD COLUMN ADD COLUMN `equity_servicefee_id` BIGINT DEFAULT NULL
  COMMENT '关联权益服务费配置信息ID' AFTER `service_strategy_id`;
```

**`ADD COLUMN` 被写了两遍** ⇒ Doris 解析器在第 2 个 `ADD` 处直接报语法错
（`pos 70` 正好落在第二个 `ADD` 的起始位置）。

同一镜像工单的第 1 条语句（同为 `ADD COLUMN`）**执行成功** ⇒ 不是「ADD COLUMN 全都不行」，
而是**特定形态**的 ALTER 被翻译坏了。

## 2. 根因

### 2.1 触发形态：MODIFY + ADD COLUMN 混合的 ALTER

源工单 wf#5218 的第 2 条语句：

```sql
ALTER TABLE `enterprise_price_discount_item`
  modify COLUMN `service_strategy_id` BIGINT DEFAULT NULL COMMENT '关联服务费策略ID：折扣按策略挂载' AFTER `pay_mode`,
  ADD COLUMN `equity_servicefee_id` BIGINT DEFAULT NULL COMMENT '关联权益服务费配置信息ID' AFTER `service_strategy_id`,
  modify COLUMN `service_fee_discount` VARCHAR(512) DEFAULT NULL COMMENT '服务费折扣JSON ...' AFTER `equity_servicefee_id`,
  ADD KEY `idx_service_strategy_id` (`service_strategy_id`),
  ADD KEY `idx_equity_servicefee_id` (`equity_servicefee_id`)
```

**这条 ALTER 的第一个子句是 `modify`，不是 `ADD`。**

### 2.2 kept 片段里「有没有 ADD COLUMN 前缀」取决于入口 + 位置

翻译层把一条 ALTER 拆成子句（`_split_top_level`）后逐段处理，
能留下的段落进 `kept`，最后统一拼成一条 Doris ALTER：

```python
if kept:
    clause = "ADD COLUMN " + ", ".join(kept)     # ← 无条件加一次前缀
```

各入口给到 `kept` 的片段形态**并不一致**：

| 入口 | 触发条件 | kept 片段里的 `ADD COLUMN` 前缀 |
|---|---|---|
| 分支 1 `_DORIS_ADD_COLUMN_RE` | ALTER 第一个子句就是 `ADD` | 正则的 `colkw` 组只剥掉**第一个** `ADD COLUMN` ⇒ 第 1 段没有、第 2 段起**都还带着** |
| 分支 1b `_DORIS_MODIFY_COLUMN_STMT_RE`（2026-12-14 新增） | ALTER 第一个子句是 `MODIFY` | 片段是**原样文本** ⇒ 每段都带着 |
| 裸 coldef 风格（单测直接传 coldef） | — | 一段都不带 |

而拼装处**无条件**再加一次前缀 ⇒

- 分支 1：第 1 段由外层补、第 2 段起自带 ⇒ **恰好拼对**（生产镜像工单第 1 条语句就是这样对的）；
- 分支 1b：前面的 `modify` 子句被丢弃，**剩下的第 1 段恰好自带前缀**，
  外层再补一次 ⇒ **`ADD COLUMN ADD COLUMN`**；
- 裸 coldef 多列：只有第 1 段带前缀 ⇒ 第 2 段起**漏掉** `ADD COLUMN`。

### 2.3 同一个前缀还压掉了 varchar 放大规则

`_DORIS_WIDEN_VARCHAR_RE` 要求片段**以列名开头**（`^(列名)\s+(VARCHAR|CHAR)\(n\)`）。
带 `ADD COLUMN` 前缀的片段匹配不上 ⇒ **一条 ALTER 里第 2 个及以后的 varchar 列不会被放大到 65533**。

生产镜像工单第 1 条语句里 `service_fee_discount VARCHAR(512)` 原样发给 Doris 就是这个原因
（而第 1 段的 varchar 会放大）。

这个缺口当时已被发现并写在测试注释里：

> 注: 多子句 ALTER 里 "ADD COLUMN" 前缀重复时, varchar 放大规则 (2026-11-27) 不命中
> —— 放大正则要求「段首是列名」, 这里段首是 "ADD"。
> 那是放大规则的**既有边界**, 与本次修的列级子句无关, 另立任务跟进。

⇒ 本次一并关掉（**风险是实的**：Doris 的 `VARCHAR(M)` 长度是**字节数**，MySQL 是字符数，
`varchar(512)` utf8mb4 最多 2048 字节 ⇒ 不放大到 65533 会截断）。

### 2.4 A/B 对照：确认是 2026-12-14 改动引入的回归

| | 改动前（`809e565^` = `a472a31`） | 改动后（`809e565` = 当前生产版） |
|---|---|---|
| `_DORIS_MODIFY_COLUMN_STMT_RE` | **无** | 有 |
| 分支「1b. MODIFY COLUMN」 | **无** | 有 |
| `_handle_doris_modify_column()` | **无** | 有 |
| 这类 ALTER 的结局 | 整条被判「其它语句」→ **跳过，不生成镜像语句** | 生成镜像语句 → **关键字拼两遍 → 报语法错** |

⇒ 改动前这类 ALTER 是「整条跳过」（Doris 侧啥也不做，但**不会报错**）；
改动后它会生成镜像语句，而关键字被拼了两遍 ⇒ **从「跳过」变成「报语法错」**，是净退化。

## 3. 修法

两处一起改，缺一不可：

### 3.1 片段收口处归一化（剥掉片段自带的 `ADD [COLUMN]`）

```python
part = re.sub(r"^ADD\b\s+(?:COLUMN\b\s+)?", "", part, flags=re.IGNORECASE).strip()
```

落在 `_convert_doris_add_column()` 收集片段的**唯一收口点**，所有入口统一变成**裸列定义**：

- 用 `ADD\b` 而不是 `ADD`：列名恰好叫 `address` / `added_at` 时不会被误剥；
- **必须排在 varchar 放大之前** —— 顺序反了放大正则就匹配不上。

### 3.2 拼装处改为逐个补前缀

```python
clause = "ADD COLUMN " + ", ADD COLUMN ".join(kept)
```

不能继续用 `", ".join(kept)` —— 归一化之后片段都不带前缀了，
那样只有第 1 列带 `ADD COLUMN`，第 2、3 列会漏掉。

### 3.3 三个症状一起消失

| 症状 | 修复前 | 修复后 |
|---|---|---|
| MODIFY 混合 ALTER | `ADD COLUMN ADD COLUMN \`c\` ...`（Doris 语法错） | `ADD COLUMN \`c\` ...` ✅ |
| 纯 ADD COLUMN 多列 | 第 2 段起自带前缀，拼出来**恰好对** | 改成拼装时补，**输出逐字节不变** ✅ |
| 裸 coldef 多列 | 只有第 1 列带 `ADD COLUMN`（Doris 语法错） | 每列都带 ✅ |
| 第 2 个及以后的 varchar 列 | 不放大（`VARCHAR(512)` → 截断风险） | 放大到 `VARCHAR(65533)` ✅ |

修完 wf#5218 第 2 条语句的镜像语句变成：

```sql
ALTER TABLE `ods_accard_enterprise_price_discount_item_df`
  ADD COLUMN `equity_servicefee_id` BIGINT DEFAULT NULL
  COMMENT '关联权益服务费配置信息ID' AFTER `service_strategy_id`;
```

（`modify` 子句因注释相对源库当前值**未变**被丢弃、`ADD KEY` 子句因索引语义不同被丢弃 —— 与既有口径一致。）

## 4. 验证

> 环境：134 dev（`172.20.2.134`，`/opt/archery/prod`）—— 唯一真跑场地。
> Doris 实例 id=13（`172.20.2.134:9030`），测试库 `db_test`。

### 4.1 单测

新增 `tests/test_ddl_sync_doris_add_column_dup.py`（**10 项全绿**），输入用的是
**从 110 prod 只读捞下来的生产原语句**：

- 生产原语句（MODIFY + ADD COLUMN + ADD KEY 混合）→ `ADD COLUMN` **只出现一次**，
  且输出逐字节等于 `ALTER TABLE ... ADD COLUMN \`equity_servicefee_id\` ...;`
- 该语句里 `modify` 子句与 `ADD KEY` 子句被丢弃，且写进转换说明供 DBA 追溯；
- 纯 ADD COLUMN 多列 → 输出逐字节不变（非 varchar 的两列逐字节比对）；
- 裸 coldef 多列 → 每列都带 `ADD COLUMN`；
- 第 2 个 varchar 列、混合 ALTER 里的 varchar 列 → 都放大到 65533；
- 列名 `address` / `added_at` 不被误剥。

另更新 1 条既有断言：
`tests/test_ddl_sync_doris_modify_column_strip.py::test_handler_doris_modify_column_stripped`
原先断言 `` `c3` VARCHAR(64) NULL ``（即「放大不命中」的既有边界），
现断言 `` `c3` VARCHAR(65533) NULL `` 并注明这是按 2026-11-27 决策补齐。

`tests/ -k ddl_sync`：**289 passed / 0 failed**。

### 4.2 134 dev 端到端（三版本对照 + 真 Doris）

用**同一份生产原语句**过三个版本的翻译层，再把生成的语句发给 134 dev 的真 Doris：

| 版本 | 翻译结果 | 打到真 Doris |
|---|---|---|
| A0 = `809e565^`（改动前） | **SKIP**：Doris 侧只同步 ADD COLUMN 与 DELETE, 该 ALTER 语句已跳过 | 无语句可发 |
| B = `809e565`（**当前生产版**） | ``ADD COLUMN ADD COLUMN `equity_servicefee_id` ...`` | **拒绝**：`(1105, "errCode = 2, detailMessage = \nno viable alternative at input 'ADD COLUMN ADD'(line 1, pos 51)\n")` ← **复现生产错误** |
| A = HEAD（修复后） | ``ADD COLUMN `equity_servicefee_id` ...`` | **接受**，随后 `SHOW COLUMNS` 复核：`['id', 'service_strategy_id', 'equity_servicefee_id', 'pay_mode']` —— 列真的落地 |

⇒ **A/B 对照成立**：生产版被真 Doris 拒、修复版被真 Doris 接受且列落地。

（`pos 51` 与生产的 `pos 70` 不同，只因测试表名比生产表名短，错误形态完全一致。）

### 4.3 全仓回归

`pytest tests/ --reuse-db`：**901 收集 / 894 passed / 7 failed**。

失败的 7 项全部是**改动前就存在**的钉钉 OA 夹具问题，失败集合与基线完全一致：
`tests/test_dingtalk_person_notifier.py` 5 项（`ext_group_dingtalk_auditor` 外键 1452
`resource_group_id=25` 不存在）+ `tests/test_dingtalk_oa_integration.py` 2 项
（`external_id` 断言 + `select_related` 字段名 `workflow` 不存在）。
⇒ 本次改动**零回归**，新增 10 项全绿。

### 4.4 收尾

- 134 dev 残留清零：Doris 测试表已删、A/B 历史版本文件已删、`__pycache__` 已清；
- `archery-prod-gunicorn` / `archery-prod-qcluster` 已重启，修复在运行中的服务生效。

## 5. 踩坑

1. **同一条 ALTER 的不同子句，翻译入口可以不同** —— 「第一个子句是 ADD」和「第一个子句是 MODIFY」
   走两条正则入口，两边对关键字的预处理**必须一致**，否则拼装时就会重复。
2. **「拼装时无条件加前缀」= 隐含假设「上游一定已剥掉」** —— 这个假设在新增入口时不成立，
   就会静默产出坏 SQL。**收口处归一化**才是稳的。
3. **正则只剥第一个匹配项** —— `_DORIS_ADD_COLUMN_RE` 的 `colkw` 组只吃掉第一个 `ADD COLUMN`，
   后面子句自带的还在；只看第 1 段会得出「纯路径已经归一化」的错误结论。
4. **「跳过」和「报错」不是一回事** —— 改动前这类 ALTER 整条跳过（业务上等于没同步，
   但至少不炸）；改动后变成生成坏语句报语法错，**从静默退化变成显式失败**。
   ⇒ 评估一个翻译层改动的影响面时，要把「原来会走哪条分支」一起算进去。
5. **正则里的可选组要按词边界写** —— `ADD\b` 而不是 `ADD`，
   否则列名 `address` / `added_at` 会被当成关键字剥掉。
6. **Doris 的 VARCHAR 长度是字节数，MySQL 是字符数** —— `varchar(512)` utf8mb4 最多 2048 字节，
   直接落 Doris `VARCHAR(512)`（512 字节）会截断 ⇒ 必须放大到 65533。

## 6. 遗留

- 本次修复只改翻译层，**不改已生成的镜像工单 #5275**。
  该工单当前是 `workflow_exception`，需要 DBA 在平台上**重新触发同步**
  （或手工重跑该条 ALTER）才能把 `ods_accard_enterprise_price_discount_item_df`
  的 `equity_servicefee_id` 列补上。
- 同源工单 wf#5218 的第 1 条语句已成功同步（`ods_accard_pricing_price_discount_item_df`
  的 3 个列都加上了），无需重做。

## 7. 110 prod 上线记录

> 授权：产品负责人当轮明确同意「发布到 110 prod」。
> 目标：`/dbdata/archery_v114_c9236a0`（v1.14.0 + 6 MR patch，Django 4.2.30，MySQL 5.7.44）。
> 服务：`archery-v114-gunicorn.service`（9123）/ `archery-v114-qcluster.service`。

### 7.1 发布前体检

线上 `sync_trigger.py` 的 md5 = `c9a37644fd9ad3a6ebafb1a21641548c`
= 本地修复前的版本（= 2026-12-14 发布上去的 B 版）⇒ 线上没有本仓库之外的独有改动，
**整文件覆盖完全等价于只落本次修复**。

### 7.2 备份锚点

`/dbdata/archery_v114_c9236a0/_bak_doris_add_column_dup_20261215/sql/extensions/ddl_sync/services/sync_trigger.py`
（md5 `c9a37644fd9ad3a6ebafb1a21641548c`；回滚 = 拷回原位 + 重启两个服务）。

### 7.3 推送与校验

- 1 个文件 scp 推送，**双向 md5 MATCH**：发布前 `c9a37644…` → 发布后 `7695e1e8…`
- 属主还原 `archery:archery`，权限 664（与原文件一致）
- `py_compile` 通过

### 7.4 重启与发布后核验

- `archery-v114-gunicorn` **19:52:13** 重启 → active；`archery-v114-qcluster` **19:52:26** 重启 → active
  —— 一并重启的原因：`sync_trigger.py` 里注册了 `post_save` 信号监听器
  （`workflow_passed` -> 触发跨库同步），qcluster 进程也持有这份模块，
  两个进程必须跑同一份代码
- journal：过滤掉 gunicorn 正常关停日志（`Worker ... was sent SIGTERM!`）后**0 报错**；
  重启后真实业务流量正常处理（`POST /api/v1/sqlquery/execute/ 200`）
- 发布后 md5 复查 = `7695e1e8…`（一致）
- 内网 127.0.0.1 与公网 `prodarchery.ahggwl.com:9123`：`/` / `/gh_ost/admin_list/` /
  `/gh_ost/rebuild/progress/pending/` 全部 302

### 7.5 重启前只读干跑（零写库）

用**生产原语句**过 110 prod 上的翻译层：

| 输入 | 结果 |
|---|---|
| 语句 2（MODIFY 混合） | ``ADD COLUMN `equity_servicefee_id` ...`` —— `ADD COLUMN` **只出现 1 次**，逐字节等于期望值 ✅ |
| 语句 1（纯 ADD COLUMN 多列） | 3 个 `ADD COLUMN`；第 3 个 varchar 列已放大到 `VARCHAR(65533)` ✅ |
| 镜像工单 #5275 已存的 SQL | 仍是拼坏的那条（本脚本只读不改，**需 DBA 重新触发同步**） |
| 写库 | **0 次 INSERT/UPDATE/DELETE**（全程只做纯函数翻译 + SELECT） |

### 7.6 未做的事（按红线）

- 110 prod **不真跑镜像同步**（110 只 dry-run 留证据），真实业务库不碰；
- 未改镜像工单 #5275 的任何数据，未触发任何工单 / 审计写入。
