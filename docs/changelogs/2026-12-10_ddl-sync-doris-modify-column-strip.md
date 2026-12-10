# Doris 方言翻译层把 MySQL 的 MODIFY COLUMN 原样发给 Doris，连带拖死同一条 ALTER 里的 5 个新列

> 日期：2026-12-10
> 类型：bugfix（Doris 跨库同步 / 语句翻译层）
> 影响模块：`sql/extensions/ddl_sync/services/sync_trigger.py`
> 关联：`docs/changelogs/2026-11-20_doris-sync-doris-target.md`（Doris 路线设计）、`docs/changelogs/2026-11-27_ddl-sync-doris-varchar-65533.md`（同层的子句剥离先例）
> 触发工单：生产 **#5233**（Doris 跨库同步镜像工单），源工单 **#5226**

---

## 1. 症状

生产工单 **#5233「[镜像] 新产线代理结算需求上线」**（实例 `prod for doris` / 库 `ods`，
2026-12-10 16:17 创建、16:21 结束）执行失败，详情页顶部红条：

```
错误信息: 镜像工单 #5233 status=workflow_exception → DdlSyncHistory 联动切 failed
```

执行记录第 1 行的真实报错：

```
(1105, 'errCode = 2, detailMessage = Can not change from nullable to non-nullable')
```

**后果**：Doris 侧 3 张目标表一共 **12 个新列**没同步过去（详见 §4）。

---

## 2. 根因

### 2.1 翻译层只剥「表选项」，不剥「列级子句」

`sql/extensions/ddl_sync/services/sync_trigger.py::_to_doris_add_column()` 把
`ADD COLUMN` 语句按顶层逗号切成一串片段后，只剥离 **MySQL 专有的表选项**
（`_MYSQL_ONLY_PART_PATTERNS`：`ALGORITHM=` / `LOCK=` / `ENGINE=` / `ROW_FORMAT=` /
`AUTO_INCREMENT=` / `CHARSET=` / `COLLATE=` / `STORAGE=` / `KEY_BLOCK_SIZE=` /
`PARTITION BY` / `TABLESPACE` / `FIRST` / `WITH|WITHOUT SYSTEM VERSIONING`）。

**`MODIFY COLUMN` / `CHANGE COLUMN` / `DROP COLUMN` 不在这个清单里** ⇒ 这类片段
被原样保留并拼进发给 Doris 的 SQL：

```sql
ALTER TABLE `ods_agcy_agency_commission_detail_new_df`
  ADD COLUMN `withdrawable_amount` DECIMAL(16,2) NOT NULL DEFAULT 0.00 COMMENT '可提现金额',
  MODIFY COLUMN `settle_status` tinyint NOT NULL DEFAULT 0 COMMENT '结算状态：...',   -- ← Doris 拒绝
  ADD COLUMN `settle_rule` tinyint NULL DEFAULT 0 COMMENT '结算规则：...',
  ADD COLUMN commission_type INT NOT NULL DEFAULT 0 COMMENT '...',
  ADD COLUMN tier_rule_id BIGINT NULL DEFAULT NULL COMMENT '...',
  ADD COLUMN assess_rule_id  BIGINT NULL DEFAULT NULL COMMENT '...';
```

### 2.2 Doris 拒绝把 value column 改成 NOT NULL

Doris 的一条 ALTER 是**原子**的 ⇒ 一个子句分析失败，**同一条 ALTER 里的所有
`ADD COLUMN` 一起回滚**。这就是「一条 MODIFY 拖死 5 个新列」的机制。

134 dev Doris 4.0.8 实测（临时表，收尾已删干净，脚本 `scripts/_probe_doris_cap_134.py`）：

| 实测项 | 结果 |
|---|---|
| `ADD COLUMN a INT, ADD COLUMN a2 INT` | ✅ 成功 |
| `ADD COLUMN a INT, ADD COLUMN a2 INT AFTER c` | ✅ 成功（Doris 支持 AFTER 列位置） |
| `MODIFY COLUMN b tinyint NULL COMMENT '...'`（去掉 NOT NULL） | ✅ 成功 |
| `ADD COLUMN a5 INT, MODIFY COLUMN b tinyint NOT NULL DEFAULT 0 COMMENT 'x'`（**生产 #5233 原句形态**） | ❌ `Can not change from nullable to non-nullable` |
| `MODIFY COLUMN b tinyint NOT NULL`（列里有 NULL 值） | ❌ 同一条报错 |

生产 Doris 表 `ods.ods_agcy_agency_commission_detail_new_df` 的 `settle_status`
**NULL 值计数 = 0**（`SELECT COUNT(*) ... WHERE settle_status IS NULL` → 0），
**仍然报同一条错** ⇒ 这不是数据问题，是 Doris 模型能力限制：
Doris 的 value column（Duplicate / Unique / Aggregate 模型的非 key 列）**不支持 NOT NULL**，
这个约束在 Doris 侧**永远同步不过去**。

### 2.3 第二个同源缺陷：非首段的 `ADD INDEX` 也没剥

`_extract_doris_statements()` 判断「这条是不是加列」时只看**整条语句首段**的头词
（`_DORIS_NOT_ADD_COLUMN_HEADS`）。多子句 ALTER 里**后面**的 `ADD INDEX ...`
因此逃过了检查，被原样发给了 Doris。实测 Doris 能解析（134 dev `ADD COLUMN a3 INT, ADD INDEX idx_x (c)` → 成功），
但它建的是 **inverted index**，与 MySQL 的 B-tree 索引语义不同 —— 而这正是该层
既有的跳过口径（`"Doris 的 ADD/CREATE INDEX 建的是 inverted index, 与 MySQL B-tree 索引语义不同, 已跳过"`）。
**代码没有兑现自己的口径。**

---

## 3. 修法（产品负责人 2026-12-10 拍板：方案 A）

> 拍板原文：「方案 A：整段剥掉不发送，其余 ADD COLUMN 照发」
> —— 与该层既有设计口径「Doris 侧只同步 ADD COLUMN 与 DELETE」一致。

### 改动 1：新增列级子句识别 `_doris_unsupported_part()`

识别两类片段并剥掉：

| 类别 | 片段形态 | 剥掉原因 |
|---|---|---|
| 改列 / 删列 | `MODIFY [COLUMN] ...`、`CHANGE [COLUMN] ...`、`DROP [COLUMN] ...`、`ALTER COLUMN ...` | Doris 侧只同步 ADD COLUMN 与 DELETE；且 value column 不支持 NOT NULL |
| 索引 / 约束 | `ADD INDEX/KEY/PRIMARY/UNIQUE/CONSTRAINT/FOREIGN/CHECK/FULLTEXT/SPATIAL ...` | Doris 建的是 inverted index，与 MySQL B-tree 语义不同 |

**防误伤**：列名恰好叫 `modify` / `drop` / `change` / `alter` 的列定义不会被误删 ——
判定要求「关键字后面至少还有 2 个 token」或「第二个 token 是 `COLUMN`」，
`ADD COLUMN \`drop\` INT` 这种（2 个 token）会被保留。

### 改动 2：`_to_doris_add_column()` 剥掉这些片段

新核心函数 `_convert_doris_add_column()` 返回结构化结果
（`sql` / `note` / `dropped_parts`），`_to_doris_add_column()` 保留原有
`(sql, note)` 两元组签名（既有单测与调用方零改动）。

剥掉的片段会写进 `note`（日志）。

### 改动 3：被剥掉的子句要留审计痕迹

`_sync_doris_pair()` 在生成镜像工单 SQL 的同时，为**被剥掉的子句**额外写一条
`DdlSyncHistory`（`sync_status='skipped'`，`error_message` 写明剥掉原因，
`table_name` = 源表名）。

⇒ DBA 在库对的同步历史里能直接看到「这张表的 MODIFY COLUMN 没同步到 Doris」，
   而不是只看到一条 `synced`、以为两边结构完全一致。
（该行 `target_workflow` 为空，**不会**出现在源工单详情页的「已配置」块里 —— 那里只列真正生成了镜像工单的条目。）

### 改动 4：既有逻辑一行不动

- `_extract_doris_statements()` 的语句级分类不动（整条 `MODIFY COLUMN` 语句照旧
  `kind=other / supported=False` +「Doris 侧只同步 ADD COLUMN 与 DELETE, 该 ALTER 语句已跳过」）
- MySQL 专有表选项剥离不动
- `FIRST` 剥离不动
- varchar/char → varchar(65533) 放大不动（2026-11-27 拍板）
- MySQL 历史库路线（pair 不带 Doris 目标实例）**完全不受影响**

---

## 4. 影响面：生产当前的结构不一致

源工单 **#5226 已于 2026-12-10 16:20 执行完成**（MySQL 侧已改）。
镜像工单 #5233 在第 1 条 ALTER 就失败中止 ⇒ **第 2、3 条 ALTER 根本没执行**。

110 prod 只读核对（`scripts/_probe_doris_missing_cols_110.py`，三张表 DESC 逐列比对）：

| Doris 目标表 | 缺失的新列 | 数量 |
|---|---|---|
| `ods_agcy_agency_commission_detail_new_df` | withdrawable_amount / settle_rule / commission_type / tier_rule_id / assess_rule_id | 5 |
| `ods_agcy_agency_reward_detail_new_df` | withdrawable_amount / settle_rule / deduct_type / again_settle / tier_rule_id / assess_rule_id | 6 |
| `ods_agcy_agency_advance_commission_df` | advance_type | 1 |
| | **合计** | **12** |

**补数方案（产品负责人 2026-12-10 拍板）**：平台修好后，**另提一个 Doris 工单手工补齐这 12 个新列**
（走正常 SQL 提交流程，实例 `prod for doris` / 库 `ods`）。

为什么不能直接重跑 #5233：

1. `can_execute()` 只放行 `workflow_review_pass` / `workflow_timingtask`，
   `workflow_exception` 的工单**没有「立即执行」按钮**（`sql/utils/sql_review.py:27`）
2. 翻译发生在**建镜像工单时**（`_sync_doris_pair()` → `create_target_workflow()`），
   #5233 的 `sql_content` 里**已经烙进了那句坏的 MODIFY** ⇒ 单纯重跑还是同样的错

⇒ 本次修复只保证**后续**新建的镜像工单不再踩这个坑；存量缺口用补数工单闭合。

---

## 5. 验证

> 环境：134 dev（`172.20.2.134`，`/opt/archery/prod`，端口 9003）—— 唯一真跑场地。
> Doris：134 dev 自带 Doris 4.0.8（实例 id=13，172.20.2.134:9030）。
> **全部是真跑，不是 dry-run。**

### 5.1 单测 —— 24/24 通过

新增 `tests/test_ddl_sync_doris_modify_column_strip.py`（24 项）：

| 组 | 覆盖点 |
|---|---|
| A | `_doris_unsupported_part()` —— MODIFY / CHANGE / DROP / ALTER COLUMN / ADD INDEX / ADD UNIQUE / ADD PRIMARY / ADD CONSTRAINT 全部命中；ADD COLUMN 与普通列定义不命中；**列名恰好叫 `modify`/`drop`/`change`/`key` 的防误伤** |
| B | `_convert_doris_add_column()` —— #5233 原句形态（MODIFY 被剥、5 个新列全留）；非首段 ADD INDEX 被剥；既有行为零回归（ALGORITHM/LOCK/CHARSET/FIRST 照剥、varchar 放大照旧、COMMENT/AFTER/NOT NULL/DEFAULT 照留、整条只有 MODIFY 的语句照旧按语句级跳过） |
| C | `_sync_doris_pair()` 端到端 —— 镜像工单 SQL 里没有 MODIFY；**被剥掉的子句单独留一条 skipped 审计**；没剥东西时不许多写审计；DELETE 分支不受影响 |
| D | **MySQL 目标库路线零回归** —— MySQL 库对照样把 `MODIFY COLUMN` 原样同步过去 |

```bash
python scripts/_pytest134.py "tests/test_ddl_sync_doris_modify_column_strip.py" --reuse-db
# 24 passed
```

**既有 ddl_sync 测试零回归**：

```bash
python scripts/_pytest134.py "tests/test_ddl_sync_doris.py tests/test_ddl_sync_doris_varchar_widen.py \
  tests/test_ddl_sync_doris_comment_semicolon.py tests/test_ddl_sync_detail_reason_and_table.py \
  tests/test_ddl_sync_detail_only_mirror_workflows.py tests/test_ddl_sync_bug49.py \
  tests/test_ddl_sync_bug50.py tests/test_ddl_sync_bug51.py tests/test_ddl_sync_one_click_overwrite.py \
  tests/test_ddl_sync_multi_target_pair.py tests/test_ddl_sync_compute_diff_doris.py \
  tests/test_ddl_sync_audit_log_schema.py" --reuse-db
# 198 passed in 43.68s
```

### 5.2 134 dev 端到端 —— 23/23 通过（真连 Doris 真执行）

脚本 `scripts/_e2e_doris_modify_column_134.py`：真连 134 dev 的 Doris，建**与生产同构**的
UNIQUE KEY 模型临时表，把 **#5226 第 3 条 ALTER 的列定义逐字照抄**喂进翻译层，
再**真在 Doris 上执行**生成的 SQL。

| 断言 | 结果 |
|---|---|
| E0.1~E0.2 建临时库 + 临时表（UNIQUE KEY 模型，与生产同构） | ✅ |
| E1.1~E1.2 生成的 SQL **不含 MODIFY / settle_status** | ✅ |
| E1.3 5 个新列全在 SQL 里 | ✅ |
| E1.4~E1.5 被剥的子句报出来了，原因点明「value column 不支持 NOT NULL」 | ✅ |
| **E2.1 ★ 新口径 SQL 在 Doris 上真执行成功** | ✅ |
| **E3.1~E3.2 ★ DESC 确认 5 个新列全部落地，missing=[]** | ✅ |
| E3.3 `settle_status` 仍是可空（**Doris 同步不了 NOT NULL**，与预期一致） | ✅ |
| E4.0 建干净的对照表 | ✅ |
| **E4.1~E4.2 ★ 旧口径 SQL 真执行必须失败，且复现 `Can not change from nullable to non-nullable`** | ✅ |
| **E4.3 ★ 旧口径下 5 个新列一个都没加上（Doris 的 ALTER 是原子的）** | ✅ |
| E6.1~E6.3 Doris 临时表 / 临时库删干净，`SHOW DATABASES` 复核无残留 | ✅ |

DB 侧（工单 / 审计行）在 `transaction.atomic()` 内造，收尾显式 `transaction.set_rollback(True)` 回滚。

### 5.3 A/B 对照 —— 旧代码 13 PASS / 10 FAIL

把 134 dev 的 `sql/extensions/ddl_sync/services/sync_trigger.py` 换回改动前版本
（md5 校验 `86ebc23a51db67ade9a53faba901732f`），跑**同一套**脚本：

| 断言 | 改动后 | 改动前 | 现象 |
|---|---|---|---|
| E1.1 生成的 SQL 不含 MODIFY | ✅ | ❌ | 旧代码把 MODIFY 原样带进 SQL |
| E2.1 ★ 在 Doris 上真执行成功 | ✅ | ❌ | **失败**：`Can not change from nullable to non-nullable` |
| E3.1~E3.2 ★ 5 个新列全部落地 | ✅ | ❌ | **missing = 5 个 —— 这就是生产 #5233 的完整复现** |
| E3.3 settle_status 仍可空 | ✅ | ✅ | 两边一致（Doris 就是不支持） |
| E4.1~E4.3 对照组（手工拼旧口径） | ✅ | ✅ | 两边都复现 ⇒ 对照组本身有效 |
| E5.2~E5.4 error_message / sync_note | ✅ | ❌ | 旧代码 error_message 装的还是联动说明，`sync_note` 空 |

⇒ **改动后 23/23，改动前 13/23**（10 项失败，正是被修的那几条）。
⇒ 换回新代码后复跑，仍是 **23/23**。

### 5.4 全仓回归 —— 零回归

```bash
python scripts/_ssh.py 134 "cd /opt/archery/prod && timeout 3000 venv/bin/python -m pytest tests/ \
  --deselect tests/test_sql_inspect_tasks.py --no-migrations --reuse-db"
# 7 failed, 786 passed, 11 deselected in 171.86s
```

- 改动前基线：**747 passed / 7 failed**
- 改动后：**786 passed / 7 failed**（= 基线 747 + 新增单测 24 + 24）
- 7 个 failed 与改动前**逐条一致**，全部是钉钉 OA 线既有夹具 bug
  （`ext_group_dingtalk_auditor` 外键 1452），与本次改动无关

⇒ **零回归**。

---

## 6. 上线记录

### 6.1 134 dev（已完成）

| 项 | 值 |
|---|---|
| 部署路径 | `/opt/archery/prod` |
| 备份锚点 | `/opt/archery/prod/_bak_doris_modify_column_20261210/`（改动前 3 个文件，`cp -a`） |
| 覆盖文件 | `sql/extensions/ddl_sync/services/sync_trigger.py`、`sql/extensions/ddl_sync/models.py`、`sql/extensions/ddl_sync/migrations/0007_ddlsynchistory_sync_note.py`、`sql/templates/detail.html` |
| 迁移 | `Applying ddl_sync.0007_ddlsynchistory_sync_note... OK`，`showmigrations ddl_sync` 全部 `[X]` |
| md5（部署后） | `0c3636e600290ae5e412e39448c107d3` / `68b0df83a76a9e29208e1af3cd93201c` / `1559d78e84e731764dfac65c5951fbf4` / `5cab4b7b3fc6567341a60e5fb696f9f1` |
| 属主 / 权限 | `archery:archery` 664 |
| 重启 | `archery-prod-gunicorn`（9003）+ `archery-prod-qcluster`，双服务 `active` |

### 6.2 110 prod（已发布，2026-12-10 17:15~17:16）

> 产品负责人当轮明确授权「发布 + 一起跑历史行回填」。

| 项 | 值 |
|---|---|
| 部署路径 | `/dbdata/archery_v114_c9236a0` |
| 备份锚点 | `/dbdata/archery_v114_c9236a0/_bak_doris_modify_column_20261210/`（`cp -a` 保留原属主/权限/时间戳） |
| 覆盖文件 | 同 134 dev 的 4 个文件 |
| 部署前 md5（干净基线） | `86ebc23a51db67ade9a53faba901732f` / `f4df1a6a08b8fe9c4b891d916c00fa61` / — / `ed780b7f293f2e3c680f93de7ce598a2` |
| 部署后 md5（双向校验一致） | `0c3636e600290ae5e412e39448c107d3` / `68b0df83a76a9e29208e1af3cd93201c` / `1559d78e84e731764dfac65c5951fbf4` / `5cab4b7b3fc6567341a60e5fb696f9f1` |
| 属主 / 权限 | `archery:archery` 664 |
| 迁移 | `Applying ddl_sync.0007_ddlsynchistory_sync_note... OK`（生产 MySQL 5.7.44 通过） |
| 重启 | 17:16:28，`archery-v114-gunicorn`（9123）+ `archery-v114-qcluster`，双服务 `active` |

**生产复验 26/26 通过**（`scripts/_doris_modify_prod_verify_110.py`，**不写任何生产业务数据**）：

- **P1 翻译层（用生产真实源工单 #5226 的 SQL）**：解析出 5 条可同步的 ADD COLUMN；
  生成的 Doris SQL **不含 MODIFY / settle_status**，5 个新列全在；3 处被剥的子句报出来了，
  原因点明「value column 不支持 NOT NULL」
- **P2 实证**：生产真实镜像工单 **#5233** 的 `sql_content` 里**确实烙着**
  `MODIFY COLUMN \`settle_status\``（旧翻译结果），`execute_result` 里确实是
  `Can not change from nullable to non-nullable` ⇒ 与根因完全对上
- **P3 历史行回填**：#452 / #453 / #454 的 `error_message` = 真实 Doris 报错、
  `sync_note` = 联动说明、`error_message` 里不再有联动说明
- **P4 详情页**：`/detail/5233/` HTTP 200，「错误信息:」后面是真实报错、
  「联动说明:」后面是联动文案，两者不串位
- **P5 零副作用对账**：`DdlSyncHistory` 464 / `SqlWorkflow` 5224 / `DdlSyncAuditLog` 39，
  与部署前基线**逐项一致**

**历史行回填**（脚本 `scripts/_backfill_sync_note_110.py`，**幂等、只 UPDATE、不删行**）：
共命中 **6 行**（不只 #5233 的 3 行，还有 #34 / #35 / #42 三行同样是老文案），
6 行的真实原因全部成功抽出并写入：

| history id | 真实失败原因（回填后） |
|---|---|
| 34 | `列 'factoring_capital_user_pay.rebate_service_base' 已存在.` |
| 35 | `列 'factoring_capital_repayment_schedule.hly_rebate_service_base' 已存在.` |
| 42 | `表 'hly_whitebar.deduct_way_change_record' 不存在.` |
| 452 / 453 / 454 | `异常信息：(1105, 'errCode = 2, detailMessage = Can not change from nullable to non-nullable')` |

回填后复核：`remaining_old_style_failed_rows` = **0**。

**部署后日志**：双服务自 17:16 起 **0 条** error / traceback / exception / critical；
`/login/` 200、`/detail/5233/` 302（未登录跳登录，正常）。

**终局对账**（`scripts/_prod_reconcile_110.py`）：

| 项 | 部署前 | 部署后 | 结论 |
|---|---|---|---|
| `SqlWorkflow` 总数 | 5224 | 5225 | ✅ +1 = 补数工单 #5238 |
| `SqlWorkflowContent` 总数 | 5224 | 5225 | ✅ 一致 |
| `DdlSyncHistory` 总数 | 464 | 464 | ✅ 一致（回填只 UPDATE） |
| `DdlSyncAuditLog` 总数 | 39 | 39 | ✅ 一致 |
| `DdlSyncPair` 总数 | 32 | 32 | ✅ 一致 |
| 补数工单数 | 0 | **1**（#5238） | ✅ 没重复提 |

**回滚命令**（如需回退）：

```bash
cd /dbdata/archery_v114_c9236a0
cp -a _bak_doris_modify_column_20261210/sql/extensions/ddl_sync/services/sync_trigger.py sql/extensions/ddl_sync/services/sync_trigger.py
cp -a _bak_doris_modify_column_20261210/sql/extensions/ddl_sync/models.py sql/extensions/ddl_sync/models.py
cp -a _bak_doris_modify_column_20261210/sql/templates/detail.html sql/templates/detail.html
venv/bin/python manage.py migrate ddl_sync 0006   # 反向迁移掉 0007
systemctl restart archery-v114-gunicorn && systemctl restart archery-v114-qcluster
```

### 6.3 Doris 侧 12 个新列补数工单（已提单，等 DBA 审核执行）

| 项 | 值 |
|---|---|
| 工单号 | **#5238**（`[补数] wf#5226 跨库同步补齐 Doris 侧 12 个新列`） |
| 创建时间 | 2026-12-10 17:22:00 |
| 目标实例 / 库 | `prod for doris`（172.20.2.203:9030，type=master）/ `ods` |
| 审批组 | `prod core for Doris`（group_id=25），审批流已生成 1 个节点（`audit_auth_groups='3'`） |
| 状态 | `workflow_manreviewing` —— **只提单，不代审、不代执行** |
| SQL | 3 条 ALTER / 12 个 ADD COLUMN；**不含** `MODIFY COLUMN`、**不含** `ADD INDEX` |

补数 SQL 已先在 **134 dev Doris** 上用同构临时表**真跑验证 12/12 通过**
（3 条 ALTER 全部执行成功、12 个新列全部落地、`AFTER commission_id` 通过，临时库收尾删净）。

**已知且接受的两边不一致**（跨库同步既有口径，不是缺陷）：

- `settle_status` 的 **NOT NULL 约束**同步不过去 —— Doris 的 value column 不支持 NOT NULL
- 源工单的 `ADD INDEX idx_settle_config_create` 不同步 —— Doris 建的是 inverted index，
  与 MySQL B-tree 索引语义不同

---

## 7. 踩坑

1. **「不支持的子句」不能靠整条语句跳过** —— 整条跳过会连带丢掉同一条 ALTER 里
   本来能成功的 `ADD COLUMN`。⇒ 要**按片段剥**，不要按语句丢。
2. **Doris 的 ALTER 是原子的** —— 一个子句失败，整条 ALTER 的所有子句一起回滚。
   ⇒ 翻译层发出去的每一个片段都必须自己站得住。
3. **翻译发生在建镜像工单时，不是执行时** —— 翻译层的修复**救不了已存在的镜像工单**
   （它的 `sql_content` 里烙着旧的翻译结果）⇒ 存量缺口只能另提工单补。
4. **Doris value column 不支持 NOT NULL** —— 且**跟有没有 NULL 值无关**
   （生产实测 NULL 计数 = 0 仍然拒）⇒ 不要寄希望于「先把 NULL 洗掉再改」。
5. **Doris 的 `SHOW ALTER TABLE COLUMN` 不带库前缀** —— 带 `ods.` 前缀报 `mismatched input`。
6. **Doris 的 `UPDATE` 只支持 Unique 模型** —— Duplicate 模型报
   `Only unique table could be updated.`（134 dev 造数时踩到）。
7. **2026-11-27 的 varchar 放大规则有既有边界**（本次顺手发现，**不在本次修复范围**）：
   `_widen_varchar_to_doris_max()` 的正则要求「**段首**是列名」，
   而多子句 ALTER 里每段都重复写了 `ADD COLUMN`（段首是 `ADD`）⇒ 放大不命中，
   `ADD COLUMN \`c3\` VARCHAR(64)` 原样发给 Doris（Doris 的 VARCHAR 上限是 65533，
   64 本身合法，只是**没被放大**）。
   影响面：`#5233` 的 5 个新列里没有 varchar/char（DECIMAL / tinyint / INT / BIGINT），
   **本次不受影响**。⇒ 另立任务修「段首 ADD COLUMN 前缀归一化」。
