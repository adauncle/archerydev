# DDL 跨库同步 · Doris 目标库支持（设计稿）

**日期**：2026-11-20
**状态**：设计待审（尚未实施）
**范围**：DDL 跨库同步新增 Doris 作为目标库，支持两类源工单 —— ① `ALTER TABLE ... ADD COLUMN` ② `DELETE` 语句
**关联现状**：`sql/extensions/ddl_sync/`（v0.5.0-alpha 已有 MySQL → MySQL 同步链路）

---

## 1. 一句话方案

在现有跨库同步链路上加一条 **Doris 分支**：识别 `ADD COLUMN` / `DELETE` 两类语句 → 按
`ods_<库简称>_<源表名>_<df|di>` 规则映射出 Doris 目标表 → 转成 Doris 能吃的语法 → 生成镜像工单。

**边界**：① 现有 MySQL → MySQL 同步路径**一行不改**（Doris 只在目标实例 `db_type=doris` 时启用）；
② Doris 侧**只同步 `ods` 这一个库**，目标表与源表**严格 1:1**（一个源表在 `ods` 库里只对应一张表）；
③ Doris 侧只放行 `ADD COLUMN` 与 `DELETE`，其余语句一律跳过并写明原因；
④ 本设计不碰生产库数据，生产库对在 Phase 2 单独授权。

## 2. 现状（生产实测，2026-11-20）

### 2.1 生产 Doris

| 项 | 实测值 |
|---|---|
| 版本 | `doris-4.0.8-rc02-bc8ea1bac6d` |
| FE | `172.20.2.203` / `172.20.2.192` / `172.20.2.193`，MySQL 协议端口 `9030` |
| Archery 实例 | id=39「prod for doris」`172.20.2.203:9030`，`db_type=doris` |
| 库 | `ods`（334 表）/ `ods_test`（3 表）/ `doris_prod`（3 表） |
| 表模型 | UNIQUE KEY 337 张、DUPLICATE KEY 3 张 |

### 2.2 表名规则（拍板）

```
ods_<库简称>_<源表名>_df      ← 全量表
ods_<源库简称>_<源表名>_di    ← 增量表
```

实例：`ods_accard_accesscard_account_agreement_di`、`ods_accard_accesscard_account_label_df`

**库简称 → 源库**（实测 12 个，非机械推导，必须显式配）：

| 简称 | 源库 | 表数 | 简称 | 源库 | 表数 |
|---|---|---|---|---|---|
| `accard` | `hly_accesscard` | 135 | `cert` | `hly_certification` | 6 |
| `user` | `hly_usercenter` | 51 | `adv` | `hly_advertise` | 6 |
| `bill` | `hly_billing` | 29 | `msg` | `hly_message` | 6 |
| `agcy` | `hly_etc_agency` | 20 | `act` | `hly_activity` | 4 |
| `wbar` | `hly_whitebar` | 17 | | | |
| `wms` | `hly_wms` | 12 | | | |
| `factor` | `hly_factoring` | 11 | | | |
| `pay` | `hly_payment` | 11 | | | |

> `agcy` → `hly_etc_agency` 是典型反例（库名去掉 `hly_` 再缩写推不出来），所以简称走配置不走推导。

**映射覆盖率（生产 `ods` 库，334 张表全量核对）**：

| 口径 | 结果 |
|---|---|
| `ods` 库表数 | 334 |
| 可解析为 `ods_<简称>_<表名>_<df\|di>` | **334 / 334（100%）** |
| 反查命中源表（简称→源库 + 中段） | **334 / 334（100%，0 漏）** |
| **源表 → ods 表 张数分布** | **{1: 334} —— 严格 1:1** |
| 同一源表同时有 `_df` + `_di` 两份 | **0 个** |
| 后缀分布 | `_df` 188 张 / `_di` 146 张（每张表只带**一个**后缀，二选一） |

反向看，MySQL `hly_*` 源表共 1664 张，**只有 334 张（20.1%）**在 `ods` 库有对应表 ——
即 Doris 只覆盖了一部分表，所以「目标表不存在」是**常态**，必须当作跳过而不是错误。

> 口径提醒：必须**限定 `ods` 库**并用「简称 → 源库」消歧。反过来只按表名中段匹配会误判出
> 「一个源表对应 2 张」——那是 `ods_test` 库的重名表造成的假象（`ods_test` 里另有 3 张表），
> 实际 `ods` 库内是严格 1:1。

### 2.3 134 dev 演练靶场

| 项 | 值 |
|---|---|
| Archery 实例 | id=13「doris」，`db_type=doris`，`172.20.2.134:9030`（134 dev 本地 Doris FE） |
| 版本 | `doris-4.0.8-rc02-bc8ea1bac6d`（与生产同版本） |
| 库 | `db_test`（6 表）/ `ods`（1 表）/ `db_restore` / `db_restore3`（各 1 表） |
| 演练目标库 | **`ods`**（与生产同库同名；表名按生产规则命名） |
| MySQL 源实例 | id=2「测试 MySQL 8.0」`127.0.0.1:3306`，含 `hly_accesscard`（11 表） |
| 现有库对 | id=1「accesscard 库对 (134 dev 演练)」MySQL → MySQL，白名单 4 张表 |

## 3. 现有跨库同步机制（复用，不重写）

```
源工单审核通过 (post_save, status=workflow_review_pass)
   └─ workflow_passed_handler
        ├─ 找 enabled 库对 (source_instance + source_db 匹配)
        ├─ _extract_all_alters(sql_content)          ← 只认 ALTER TABLE / CREATE INDEX
        ├─ _should_sync(pair, table)                  ← 黑名单优先 + 必须在白名单
        ├─ _target_table_exists(pair, table)          ← 查目标库 information_schema
        ├─ 拼 kept 语句 → _apply_transform_rule（当前原样返回）
        └─ create_target_workflow()                   ← 镜像工单，走 pair.target_group 审批流
```

**幂等**：`DdlSyncHistory` 按 `(source_workflow, pair)` 去重 + `select_for_update` 串行化，
一个源工单对一个库对最多产出 1 个镜像工单（多张目标表的多条语句放进同一个镜像工单）。

## 4. 要补的缺口

| # | 缺口 | 后果 |
|---|---|---|
| 1 | `_extract_all_alters` 只认 ALTER TABLE / CREATE INDEX | **DELETE 工单完全不被识别** → 连镜像工单都不生成 |
| 2 | 没有表名映射能力 | Doris 表名 ≠ 源表名；`_target_table_exists` 拿源表名查 Doris → 必然查不到 → **静默跳过**（就算补了 #1 也是死的） |
| 3 | SQL 语法没转换 | MySQL 专有子句 Doris 不认；Doris 特有语法 MySQL 没有 |
| 4 | 镜像工单继承源工单 `enable_gh_ost` | Doris 上 gh-ost 必炸（Doris 不是 MySQL 存储引擎） |
| 5 | 没有语句白名单 | Doris 不支持 / 语义不同的语句会被盲目同步过去，执行时才炸 |

## 5. 设计

### 5.1 分支策略

在 `workflow_passed_handler` 里按目标实例类型分叉：

```
if pair.target_instance.db_type == "doris":
    → Doris 分支（§5.3）
else:
    → 现有逻辑（零改动）
```

**MySQL 目标的行为完全不变** —— 这是本设计的第一约束，避免回归现有 19 个生产库对。

### 5.2 数据模型变更（migration `0005`）

`DdlSyncPair` 加 2 个字段：

| 字段 | 类型 | 说明 |
|---|---|---|
| `target_table_prefix` | `CharField(32, blank)` | 库简称，如 `accard`。仅 Doris 目标使用 |
| `target_table_suffixes` | `CharField(64, blank, default="df,di")` | **候选后缀集合**，逗号分隔，默认 `df,di`。<br>注意是「候选」不是「都要」——算法是**挑真实存在的那个**（1:1），见 §5.3 步骤 3 |

`DdlSyncTable` 加 1 个字段：

| 字段 | 类型 | 说明 |
|---|---|---|
| `target_table_name` | `CharField(128, blank)` | 表级覆盖：直接指定这张表对应的 Doris 表名，不走规则推导 |

> 只对 Doris 目标生效；MySQL 目标这两个字段留空即可，行为不变。

### 5.3 Doris 分支流程

```
1. 语句识别   _extract_doris_statements(sql_content)
   ├─ ALTER TABLE [db.]t ADD [COLUMN] col ...   → kind="add_column"
   ├─ DELETE FROM t [WHERE ...]                 → kind="delete"
   │   DELETE FROM t USING ...                   → kind="delete"
   │   DELETE t1,t2 FROM t1 JOIN t2 ...          → kind="delete"（多表：取第一张）
   └─ 其它语句 → 不识别（写 skipped history 说明原因）

2. 名单判定   _should_sync(pair, table)          ← 复用现有逻辑，白/黑名单语义不变

3. 目标表映射 _map_doris_targets(pair, table)
   ├─ 表级覆盖 (DdlSyncTable.target_table_name 非空) → 1 个候选
   └─ 否则 ods_{prefix}_{table}_{sfx} for sfx in suffixes   ← 候选集，默认 df,di
      → 连 Doris 查 information_schema.TABLES，只留真实存在的
      → 0 个存在 → skipped（Doris 无对应表，这是常态不是错误）
      → 1 个存在 → 就是它（生产 ods 库实测严格 1:1）
      → >1 个存在 → 全取 + 写提示（防御性；生产当前为 0 例）

4. 语句转换   _to_doris_sql(kind, sql, target_table)
   （见 §5.4 能力矩阵）

5. 生成镜像工单 create_target_workflow(...)
   ├─ enable_gh_ost = False        ← Doris 强制禁用 gh-ost（缺口 #4）
   ├─ instance = pair.target_instance
   ├─ group_id = pair.target_group （D22 规则不变）
   ├─ sql_content = 拼接后的 N 条语句（1:1 下每条源语句对应 1 条 Doris 语句）
   └─ 幂等：沿用 DdlSyncHistory (source_workflow, pair) 去重
```

### 5.4 语句放行矩阵（134 dev Doris 4.0.8 实测）

| 源语句 | Doris 4.0 实测 | 同步动作 |
|---|---|---|
| `ALTER TABLE t ADD COLUMN c INT` | ✅ | **同步**（表名替换） |
| `... ADD COLUMN c INT COMMENT '中文'` | ✅ | **同步** |
| `... ADD COLUMN c INT AFTER col` | ✅ | **同步**（AFTER 保留） |
| `... ADD COLUMN c INT FIRST` | ❌ `Can't add value column as First column` | **同步**（剥离 `FIRST`，列追加到末尾）+ 提示 |
| `... ADD COLUMN c INT, ALGORITHM=INPLACE, LOCK=NONE` | ❌ 语法错 | **同步**（剥离 MySQL 专有子句） |
| `... ADD COLUMN c INT, ENGINE=InnoDB` | ❌ 语法错 | 同上 |
| `... ADD COLUMN c INT, ROW_FORMAT=COMPRESSED` | ❌ 语法错 | 同上 |
| `... ADD COLUMN c INT, DEFAULT CHARSET=utf8mb4` | ❌ 语法错 | 同上 |
| `... ADD c INT`（不带 COLUMN 关键字） | ❌ 语法错 | **同步**（补 `COLUMN` 关键字） |
| `ALTER TABLE t DROP COLUMN c` | ✅ | 跳过（Doris 删列不可逆，默认不同步） |
| `ALTER TABLE t MODIFY COLUMN c ...` | ✅ | 跳过（默认不同步） |
| `ALTER TABLE t ADD INDEX / CREATE INDEX` | ⚠️ 语法接受，但建的是 **inverted index**（≠ MySQL B-tree） | 跳过（语义不同） |
| `ALTER TABLE t DROP INDEX` | ✅ | 跳过 |
| `CHANGE COLUMN` / `RENAME COLUMN` / `ALTER TABLE ... COMMENT` | ❌ 语法错 | 跳过 |
| `DELETE FROM t WHERE ...` | ✅ | **同步**（表名替换） |
| `DELETE FROM t WHERE ... LIMIT n` | ✅ 但删的行**可能与 MySQL 不同**（都是"任意 n 行"） | **同步**（**剥离 LIMIT** + 提示） |
| `DELETE FROM t`（无 WHERE） | Doris 允许 | 由 `DorisEngine.execute_check` 在审核层拦截 |
| `UPDATE` | ✅ | 跳过（本需求只放行 DELETE / ADD COLUMN） |

**剥离清单（MySQL → Doris）**：`ALGORITHM=`、`LOCK=`、`ENGINE=`、`ROW_FORMAT=`、
`AUTO_INCREMENT=`、`DEFAULT CHARSET=` / `CHARACTER SET=` / `COLLATE=`、`STORAGE=`、
`PARTITION BY`、`TABLESPACE`、`FIRST`（列位置）、`DELETE` 的 `LIMIT`。

**保留清单**：`AFTER col`、`NOT NULL` / `NULL`、`DEFAULT`（含 `CURRENT_TIMESTAMP`）、
`COMMENT`（含中文）。

### 5.5 表模型校验（缺口 #5 的收敛结论）

Doris 4.0 实测：**DUPLICATE KEY 表也支持 DELETE 与 ADD COLUMN**（Doris 4.0 的 light delete
能力扩展到了 Duplicate 表）。生产 340 张表里只有 3 张 DUPLICATE，且都在 `doris_prod` 探测库。

⇒ **不设模型拦截**。目标表的 KEY 模型只记录进 `DdlSyncHistory` 便于排查，不参与判定。

## 6. 134 dev 演练方案

### 6.1 靶子

在 134 dev Doris 的 **`ods` 库**（与生产同库同名）建一张与源库白名单表对应的表，
表名按生产规则（`ods_<简称>_<源表名>_<后缀>`）命名，保证演练与生产同构：

```sql
CREATE TABLE ods.ods_accard_accesscard_groupuser_df (
  `id` bigint NOT NULL,
  ...
) ENGINE=OLAP
UNIQUE KEY(`id`)
DISTRIBUTED BY HASH(`id`) BUCKETS 3;
```

对应源表 `hly_accesscard.accesscard_groupuser`（已在现有库对 id=1 的白名单里）。

新建库对（134 dev）：

> **【2026-11-20 演练修正】** 本节原写「新建库对」，但 `DdlSyncPair.unique_together =
> (source_instance, source_db)` —— 134 dev 已有库对 id=1 占着 `(inst=2, hly_accesscard)`，
> 新建必冲突；本节下方又引用了「现有库对 id=1 的白名单」，两处自相矛盾。
> **实况**：演练改为**临时把库对 id=1 切到 Doris 目标，演练后原样恢复**
> （脚本自带备份 + 恢复校验，实测恢复校验 PASS）。
> 详见 `docs/changelogs/2026-11-20_doris-sync-doris-target.md` §4.5。
>
> **【2026-11-20 二次修正 —— 生产撞同一约束】** 生产建试点库对时报
> 「含 业务库实例 和 业务库名 的 DDL 跨库同步库对 已经存在」—— **同一个根因**，
> 不是偶发。最终解法不是绕开，而是**改模型**：唯一键从 `(source_instance, source_db)`
> 改到 **`name`（配对名）**，让「一个业务库挂多条路线」成为一等公民。
> ⇒ 现有 19 个库对**一行不动**，Doris 路线是**新增的独立一条**
> （配对名 `doris_ods_hly_accesscard`，独立白名单 / 独立 history / 独立镜像工单）。
> 详见 `docs/changelogs/2026-11-20_doris-sync-multi-target-pair.md`。
>
> 字段语义补充：`target_table_suffixes` 是**候选集**（`df,di`），算法是**挑真实存在的那一个**
> （生产 ods 库实测源表与 Doris 表严格 1:1），不是「每个都同步」；
> `target_table_prefix` 简称**非机械推导**（`agcy` → `hly_etc_agency`），必须显式配。

| 字段 | 值 |
|---|---|
| name | `accesscard → Doris (134 dev 演练)` |
| source_instance | id=2（测试 MySQL 8.0） |
| source_db | `hly_accesscard` |
| target_instance | id=13（doris） |
| target_db | `ods`（与生产一致） |
| target_group | `prod core for 历史库` |
| target_table_prefix | `accard` |
| target_table_suffixes | `df,di`（候选集，实际取存在的那个） |

### 6.2 用例

| 编号 | 源工单 SQL | 期望 |
|---|---|---|
| U1 | `ALTER TABLE hly_accesscard.accesscard_groupuser ADD COLUMN sync_probe_col INT NULL COMMENT '同步演练'` | 镜像工单生成；Doris `ods_accard_accesscard_groupuser_df` 出现 `sync_probe_col` |
| U2 | `ALTER TABLE ... ADD COLUMN x INT, ALGORITHM=INPLACE, LOCK=NONE` | 转换后剥掉专有子句，Doris 执行成功 |
| U3 | `ALTER TABLE ... ADD COLUMN x INT FIRST` | 转换后剥掉 `FIRST`，Doris 执行成功（追加到末尾） |
| U4 | `DELETE FROM hly_accesscard.accesscard_groupuser WHERE id = <某行>` | 镜像工单生成；Doris 目标表行数 −1 |
| U5 | `DELETE FROM ... WHERE id = 1 LIMIT 1` | 转换后 `LIMIT` 被剥离；提示写进 history |
| U6 | 源工单改一张 Doris 没有对应的表 | **skipped**，history 写明「Doris 无对应表」，不生成镜像工单 |
| U7 | 源工单改黑名单里的表 | skipped（名单判定不变） |
| U8 | `CREATE INDEX idx_x ON ...` | skipped，原因写明「Doris 的索引是 inverted index，语义不同」 |

### 6.3 A/B 对照

同一批源工单，在**修复前**（无 Doris 分支）与**修复后**各跑一遍：

| | 修复前 | 修复后 |
|---|---|---|
| U1 ADD COLUMN | 不生成镜像工单（目标表名查不到 → 跳过） | 生成 + Doris 执行成功 |
| U4 DELETE | 不生成镜像工单（DELETE 不被识别） | 生成 + Doris 执行成功 |

## 7. 分阶段实施

| 阶段 | 内容 | 生产影响 |
|---|---|---|
| **Phase 1** | 代码（映射配置 / DELETE 识别 / SQL 转换 / gh-ost 禁用）+ 单测 + 134 dev 演练（U1~U8）+ changelog + commit | 无 |
| **Phase 2** | 110 prod 建 1 个试点库对（`hly_accesscard` → `ods`，前缀 `accard`）+ 只读验证 + 1 个真实工单跑通 | **需单独授权** |
| **Phase 3** | 推广其余 12 个库 | **需单独授权** |

## 8. 风险与遗留

1. **`_di` 增量表删行 = 抹掉一条历史增量** —— 后缀是「候选集」，算法取真实存在的那张（生产 1:1，
   一张源表只对应 `_df` 或 `_di` 其中一个）。删哪张就同步哪张：源表是 `_di` 表时，
   DELETE 同步过去等于抹掉一条历史增量。库对级可配候选集，必要时可收窄。
2. **DELETE 的 `LIMIT` 语义不对齐** —— 两边都是"任意 n 行"，删掉的行可能不同；
   方案是剥离 `LIMIT` 并在 history 提示，让 DBA 自行判断该用精确条件。
3. **Doris 的 ADD COLUMN 是异步 schema change** —— DDL 返回成功不代表列立即可查，
   镜像工单「执行成功」只代表语句提交成功。
4. **映射失效** —— Doris 表被改名/删除 → 映射推不出来 → skipped（不会误同步，但会漏）。
   表级覆盖字段可解这种特例。
5. **存量库对不回溯** —— 现有 19 个 MySQL → MySQL 库对不受影响；历史镜像工单不重算。
6. **`db_type=doris` 的副作用** —— 实例改成 `doris` 后走 `DorisEngine`，
   `get_long_transaction` / `trxandlocks` 会抛 `AttributeError`（Doris 没有这两个视图），
   巡检页面对该实例不可用；`server_version` 会跑 `show frontends`（已验证可用）。

## 9. 附录：可复现脚本

| 脚本 | 作用 |
|---|---|
| `scripts/dev_verify/_doris_sync_stat.py` | 参数化现状统计（Doris 实例 + MySQL 源实例）：库/表/模型/简称映射/覆盖率 |
| `scripts/dev_verify/_doris_dev_list.py` | 134 dev 的 Doris 与 MySQL 全量清单 + 库对详情 |
| `scripts/dev_verify/_doris_cap_probe.py` | Doris 语句能力矩阵（ADD COLUMN / 索引 / 列操作） |
| `scripts/dev_verify/_doris_cap_probe2.py` | 补测：`DELETE + LIMIT` 语义 / `DROP COLUMN` / DUPLICATE 表行为 |
| `scripts/_doris_p1e_drill.py` | **Phase 1 演练**：U1~U10 + 平台审核层/执行层真跑 + A/B 对照（配 `DRILL_TAG` / `DRILL_EXEC`）|
| `scripts/_doris_p2_route_drill.py` | **双路线演练**：同一个业务库挂 MySQL 历史库 + Doris ODS 两条路线，验证一个源工单产出 2 个镜像工单且语句范围不串味 |

跑法：

```bash
# 现状统计 (DORIS_INST_ID / SRC_INST_ID 可切 prod / dev)
cd /opt/archery/prod && DORIS_INST_ID=13 SRC_INST_ID=2 \
  cat /tmp/_doris_sync_stat.py | DORIS_INST_ID=13 SRC_INST_ID=2 \
  PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell

# 能力矩阵
cd /opt/archery/prod && venv/bin/python /tmp/_doris_cap_probe.py
```

## 10. 关联文件

- `sql/extensions/ddl_sync/services/sync_trigger.py` —— 同步主流程（§5.3 改这里）
- `sql/extensions/ddl_sync/models.py` —— `DdlSyncPair` / `DdlSyncTable`（§5.2 加字段）
- `sql/extensions/ddl_sync/forms.py` —— 库对配置表单（加两个字段 + 校验）
- `sql/extensions/ddl_sync/templates/ddl_sync/pair_form.html` —— 表单模板
- `sql/engines/doris.py` —— `DorisEngine`（镜像工单的审核/执行走它）
- `tests/test_ddl_sync_bug49.py` / `bug50` / `bug51` —— 现有同步链路的回归测试（Phase 1 必须全绿）
