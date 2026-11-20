# DDL 跨库同步 —— 增加 Doris 目标库支持

> **日期**：2026-11-20
> **阶段**：Phase 1（代码 + 单测 + 134 dev 端到端演练）
> **设计稿**：`docs/designs/2026-11-20_doris-sync-design.md`
> **演练报告**：`docs/reports/2026-11-20_doris-sync-drill-report.md`
> **机器可读报告**：`docs/reports/2026-11-20_doris-sync-drill-report-{new,old}.json`（已入库）
> **原始控制台日志**：134 dev 本地 `/tmp/_doris_p1e_{new,old}.log`
> （`*.log` 被仓库 `.gitignore` 排除，**不入库**；完整断言明细见演练报告 §4 与 JSON 报告）
> **生产影响**：**无**（本阶段只改 134 dev，生产代码一行未动）

## 1. 需求

跨库同步（DDL-Sync）目前只支持「MySQL → MySQL」。业务侧新增需求：源工单在 MySQL 业务库
过审后，改动要自动同步到 Doris 的 ODS 库。本期放行两类语句：

1. `ALTER TABLE ... ADD COLUMN`（加列）
2. `DELETE FROM ...`（删行）

## 2. 现状与缺口

1. **表名对不上**：Doris 的 ODS 表名是 `ods_<库简称>_<源表名>_<后缀>`
   （如 `ods_accard_accesscard_groupuser_df`），跟 MySQL 源表名完全不同，
   且**库简称不是机械推导**（`agcy` → `hly_etc_agency`），必须显式配置。
2. **语句识别不了**：`ADD COLUMN` 走的是 `_ALTER_PATTERN`（会连带把 DROP/MODIFY 一起同步，
   而 Doris 侧语义不同）；`DELETE` 完全不被识别。
3. **语法不兼容**：MySQL 的 `ALGORITHM=` / `LOCK=` / `ENGINE=` / `ROW_FORMAT=` / `CHARSET=` /
   `FIRST` 在 Doris 上是语法错；`DELETE ... LIMIT` 两边删的行可能不同。
4. **gh-ost 会炸**：镜像工单原本继承源工单的 `enable_gh_ost`，但 gh-ost 是 **MySQL 专用**
   工具（依赖 mysqlbinlog / InnoDB 在线 DDL），在 Doris 上必然失败。
5. **落点无对应表**：ODS 库只覆盖源库 20.1% 的表，源表没有对应 Doris 表时必须跳过，
   不能生成必然失败的镜像工单。

## 3. 修法

### 3.1 数据模型（3 个新字段 + 1 个 migration）

| 模型 | 字段 | 作用 |
|---|---|---|
| `DdlSyncPair` | `target_table_prefix` | 源库在 Doris 的简称（如 `accard`），**Doris 目标库必填** |
| `DdlSyncPair` | `target_table_suffixes` | 后缀**候选集**（默认 `df,di`），算法取真实存在的那张 |
| `DdlSyncTable` | `target_table_name` | 表级覆盖，直接指定目标表名，跳过规则推导 |

三个字段**只对 Doris 目标库生效**，MySQL 目标库留空即可，行为不变。
migration：`sql/extensions/ddl_sync/migrations/0005_ddlsyncpair_target_table_prefix_and_more.py`。

> 后缀字段的语义是**候选集**而不是「每个都同步」——生产 `ods` 库全量核对确认
> 源表 → Doris 表**严格 1:1**（每张源表只对应 `_df` 或 `_di` 其中一个）。

### 3.2 同步主流程（`sql/extensions/ddl_sync/services/sync_trigger.py`）

| 新增函数 | 职责 |
|---|---|
| `_is_doris_pair(pair)` | 目标实例 `db_type == "doris"` 才走新分支（用 `getattr`，单测里的假 pair 不受影响） |
| `_split_top_level(text, sep)` | 顶层逗号切分（括号内/引号内不算） |
| `_is_mysql_only_part(part)` | 判定 MySQL 专有子句 |
| `_extract_doris_statements(sql)` | 只认 `ADD COLUMN` / `DELETE`，其余语句 `skipped` + 写明原因 |
| `_to_doris_add_column(coldef, target)` | 剥 MySQL 专有子句，保留 COMMENT / AFTER / NOT NULL / DEFAULT |
| `_to_doris_delete(rest, target)` | 剥 `LIMIT`（两边「任意 N 行」命中可能不同） |
| `_doris_target_candidates(pair, table)` | 拼候选表名；表级覆盖优先 |
| `_doris_existing_tables(pair, cands)` | 查目标库确认哪些候选**真实存在** |
| `_sync_doris_pair(instance, pair, stmts)` | 名单判定 → 表名映射 → 语法转换 → 建镜像工单 → 写 history |

改动点：

- `workflow_passed_handler()`：把库对拆成 `doris_pairs` / `mysql_pairs`，
  Doris 库对走 `_sync_doris_pair()`，**MySQL 分支一行未改**（现有 19 个生产库对零影响）。
- `create_target_workflow()`：Doris 目标**强制 `enable_gh_ost=False`**。
- `_split_statements()`：从 `_extract_all_alters` 里抽成共用函数（Doris 分支复用同一套清洗规则，
  避免两处各写一份漂移 —— 9/12 DBA-bug-5a 就是「改了 A 忘了 B」踩的坑）。

### 3.3 放行矩阵

| 源工单语句 | Doris 侧行为 |
|---|---|
| `ADD COLUMN col INT NULL COMMENT '...'` | **同步** |
| `ADD COLUMN col INT, ALGORITHM=INPLACE, LOCK=NONE` | **同步**（剥掉专有子句） |
| `ADD COLUMN col INT FIRST` | **同步**（剥 `FIRST`；Doris 不支持值列放首位） |
| `DELETE FROM t WHERE ...` | **同步**（表名替换） |
| `DELETE FROM t WHERE ... LIMIT n` | **同步**（剥 `LIMIT` + 提示） |
| `ALTER TABLE t DROP COLUMN c` / `MODIFY COLUMN` | skipped（只同步 ADD COLUMN） |
| `ADD INDEX` / `CREATE INDEX` | skipped（**Doris 建的是 inverted index**，≠ MySQL B-tree，语义不同） |
| `DELETE ... USING` / 多表 DELETE | skipped（Doris 不支持） |
| `DELETE ... ORDER BY` | skipped（删的行无法与源库对齐） |
| `UPDATE` / `RENAME` / `CHANGE COLUMN` | skipped |

**不做模型拦截**：Doris 4.0 实测 DUPLICATE KEY 表也支持 DELETE / ADD COLUMN。

### 3.4 表单与模板

- `forms.py`：库对配置页加「Doris 库简称」「Doris 表名后缀候选」两个字段；
  目标实例 `db_type == "doris"` 时**库简称必填**（校验不通过不保存）。
- `pair_form.html`：新增两个字段组。
- `pair_detail.html`：新增「Doris 表名映射」行（仅 `db_type == "doris"` 时显示）。

### 3.5 单测

新增 `tests/test_ddl_sync_doris.py`（43 项）：语句识别 / 语法转换 / 表名映射 /
候选集存在性 / 表级覆盖 / gh-ost 禁用 / handler 端到端。

## 4. 验证（134 dev 真跑）

### 4.1 单测

```
tests/test_ddl_sync_doris.py   43 passed
tests/test_ddl_sync_bug49.py    16 passed   （既有回归）
tests/test_ddl_sync_bug50.py     9 passed   （既有回归）
tests/test_ddl_sync_bug51.py    10 passed   （既有回归）
                             78 passed in 19.48s
```

**全仓回归**（134 dev，`pytest tests/`）：**539 passed / 7 failed in 133.23s**

7 个 failed 全部是钉钉 OA 线的**既有测试夹具 bug**（`ext_group_dingtalk_auditor` 外键 1452），
与本次改动无关 —— 基线为 496 passed / 7 failed，本次 +43 正是新增的 Doris 单测。

### 4.2 端到端演练（U1~U10）

靶场：134 dev 本地 Doris `172.20.2.134:9030` 的 `ods` 库，表名按**生产同构规则**命名。
用真实 `SqlWorkflow` 状态变更触发真实 `post_save` signal → 真实建镜像工单 →
用**平台自己的** `DorisEngine.execute_check`（审核层）+ `DorisEngine.execute_workflow`（执行层）
在 Doris 上真跑。

| 用例 | 源工单 SQL | 结果 |
|---|---|---|
| U1 | `ADD COLUMN sync_probe_col INT NULL COMMENT '同步演练'` | 镜像工单生成 → Doris 执行成功 → 新列落地 |
| U2 | `ADD COLUMN u2_col INT, ALGORITHM=INPLACE, LOCK=NONE` | 专有子句已剥离 → 执行成功 |
| U3 | `ADD COLUMN u3_col INT FIRST` | `FIRST` 已剥离 → 执行成功 |
| U4 | `DELETE FROM accesscard_groupuser WHERE id = 3` | 同步 → 执行成功 → 该行被删 |
| U5 | `DELETE FROM accesscard_groupuser WHERE id = 5 LIMIT 1` | `LIMIT` 已剥离 → 执行成功 → 该行被删 |
| U6 | 改 `accesscard_black_detail`（Doris 无对应表） | **skipped**，原因「Doris 目标库 ods 无对应表」 |
| U7 | 改 `accesscard_test_diff`（黑名单表） | **skipped**，原因「白/黑名单不匹配」 |
| U8 | `CREATE INDEX idx_u8 ON ...` | **skipped**，原因「Doris 建的是 inverted index，语义不同」 |
| U9 | 改 `accesscard_account`（Doris 只有 `_di`） | 后缀消歧生效 → 选中 `ods_accard_accesscard_account_di` |
| U10 | `accesscard_black_detail` 配表级覆盖 | 覆盖生效 → 同步到指定目标表 |

**断言 59/59 全部通过**，Doris 侧落地结果：

| 目标表 | 演练前 | 演练后 |
|---|---|---|
| `ods_accard_accesscard_groupuser_df` | 3 列 / 5 行 | **6 列**（+sync_probe_col、+u2_col、+u3_col）/ **3 行**（id=3、id=5 被删） |
| `ods_accard_accesscard_account_di` | 4 列 / 3 行 | **6 列**（+u9_col、+u10_col）/ 3 行 |

gh-ost 禁用验证：源工单 `enable_gh_ost=True` → 镜像工单 `enable_gh_ost=False`（U1/U4 均验证）。

### 4.3 A/B 对照（修复前 vs 修复后）

同一套用例、同一个库对配置，**只换 `sync_trigger.py` 一个文件**
（修复前 = git `c61ce0d` 版本，md5 `f9a8d70626003078614e1e2bb067f462`）。

| | 修复前 | 修复后 |
|---|---|---|
| 断言通过数 | **12 / 45** | **59 / 59** |
| U1 ADD COLUMN | skipped（`目标历史库 ods.accesscard_groupuser 无此表`） | 生成镜像工单 + Doris 执行成功 |
| U4 / U5 DELETE | **history 无记录**（DELETE 连判定都没进） | 生成镜像工单 + Doris 执行成功 |
| U9 后缀消歧 / U10 表级覆盖 | 无对应能力 | 生效 |
| Doris 侧列 | 3 列（无变化） | 6 列 |
| Doris 侧行 | 5 行（无变化） | 3 行 |

> 修复前的 12 项「通过」里，**3 项是空串假阳性**（U2-strip / U3-strip / U5-strip-limit ——
> 旧版压根没生成镜像工单，SQL 是空串，自然「不含 ALGORITHM/FIRST/LIMIT」），
> 其余 9 项是「跳过类」断言（旧版也跳过了，但 U6/U8 的**原因断言 FAIL** ——
> 旧版写的是「ods 库无此表」而不是「无对应表」/「inverted index 语义不同」）。
> ⇒ **修复前对 7 个「应该同步」的用例，通过数为 0。**

### 4.4 UI 冒烟（库对配置页 / 详情页）

用 Django test client 以 superuser 身份实访 134 dev 的库对页面（新增表单字段必须真的渲染出来）：

| 页面 | 检查 | 结果 |
|---|---|---|
| `/ddl_sync/pair/create/` | HTTP 200 + 含 `target_table_prefix` / `target_table_suffixes` 字段 + 「Doris 库简称」标签 | ✅ |
| `/ddl_sync/pair/1/`（MySQL 目标） | HTTP 200 + **不**显示「Doris 表名映射」行 | ✅ |
| `/ddl_sync/pair/1/`（Doris 目标） | HTTP 200 + 显示「Doris 表名映射」行 + 显示库简称 `accard` 与后缀候选 `df,di` | ✅ |
| `/ddl_sync/pair/1/edit/` | HTTP 200 + 含 `target_table_prefix` 字段 | ✅ |

14/14 全部通过。Doris 目标的检查在事务内临时切换库对完成，**结束回滚**，库对配置未被改动。

> 注：Django test client 默认用 `testserver` 主机名，生产 `ALLOWED_HOSTS` 不含它 → 400，
> 脚本内需 `settings.ALLOWED_HOSTS += ["testserver"]`。

### 4.5 演练的做法与残留

- **库对配置**：设计稿 §6.1 写的是「新建库对」，但 `DdlSyncPair.unique_together =
  (source_instance, source_db)` —— 134 dev 已有库对 id=1 占着 `(inst=2, hly_accesscard)`，
  新建必冲突；设计稿 §6.1 又引用了「现有库对 id=1 的白名单」。
  ⇒ 演练改为**临时把 id=1 切到 Doris 目标，演练后原样恢复**
  （脚本自带备份 + 恢复校验，实测恢复校验 PASS，`DdlSyncTable` 覆盖字段已清空）。
- **Archery 元库**：演练工单 / history 全部走 `savepoint_rollback`，演练后新增 history 条数 = **0**。
- **Doris 侧**：靶表按演练产物重建后**保留**（不删表，与「生产不删库表」口径一致，演练目标可复现）。
- **生产**：110 prod 全程未触碰。

## 5. 影响面

| 项 | 影响 |
|---|---|
| 现有 MySQL → MySQL 库对 | **零影响**（Doris 分支仅在 `target_instance.db_type == "doris"` 时启用） |
| 现有镜像工单 | 不回溯、不重算 |
| `db_type=doris` 的实例 | 走 `DorisEngine`；`get_long_transaction` / `trxandlocks` 抛 `AttributeError`（Doris 无这两个视图），巡检页对该实例不可用；`server_version` 跑 `show frontends`（已验证可用） |
| `_di` 表删行 | 等于抹掉一条历史增量 —— 后缀是候选集，算法取真实存在的那张 |

## 6. 后续阶段

| 阶段 | 内容 | 状态 |
|---|---|---|
| Phase 2 | 110 prod 建 1 个试点库对（`hly_accesscard` → `ods`，前缀 `accard`）+ 只读验证 + 1 个真实工单跑通 | **待产品负责人授权** |
| Phase 3 | 推广其余 12 个库 | **待产品负责人授权** |

## 7. 复现脚本

| 脚本 | 作用 |
|---|---|
| `scripts/_doris_p1e_drill.py` | 134 dev 端到端演练（U1~U10 + 真跑 + A/B），配 `DRILL_TAG` / `DRILL_EXEC` 环境变量 |
| `scripts/_doris_p1e_check.py` | 134 dev 部署 md5 双向校验 + 迁移状态 + 服务状态 |
| `scripts/_doris_p1e_probe.py` | 134 dev 现状探查（实例 / 库对 / 源表 / Doris 表清单） |
| `scripts/_doris_p1e_schema.py` | 取源表结构（造 Doris 靶表用） |
| `scripts/_extract_old_sync_trigger.py` | 提取修复前版本（`git show c61ce0d:...`）供 A/B 部署 |
| `scripts/_fetch_drill_evidence.py` | 拉演练日志 / JSON 报告回本地存档 |

```bash
# 演练 (134 dev)
cd /opt/archery/prod && cat /tmp/_doris_p1e_drill.py | \
  DRILL_TAG=new DRILL_EXEC=1 PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell

# 单测
python scripts/_pytest134.py "tests/test_ddl_sync_doris.py tests/test_ddl_sync_bug49.py \
  tests/test_ddl_sync_bug50.py tests/test_ddl_sync_bug51.py"
```

## 8. 关联文件

- `sql/extensions/ddl_sync/models.py` / `forms.py` / `services/sync_trigger.py`
- `sql/extensions/ddl_sync/templates/ddl_sync/pair_form.html` / `pair_detail.html`
- `sql/extensions/ddl_sync/migrations/0005_ddlsyncpair_target_table_prefix_and_more.py`
- `tests/test_ddl_sync_doris.py`
- `docs/designs/2026-11-20_doris-sync-design.md`
- `docs/reports/2026-11-20_doris-sync-drill-report.md`
