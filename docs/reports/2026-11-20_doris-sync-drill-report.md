# Doris 跨库同步 —— 134 dev 端到端演练报告

> **日期**：2026-11-20
> **轮次**：`new`（修复后） / `old`（修复前，A/B 对照）
> **关联 changelog**：`docs/changelogs/2026-11-20_doris-sync-doris-target.md`
> **原始日志**：`2026-11-20_doris-sync-drill-{new,old}.log`
> （`*.log` 被仓库 `.gitignore` 排除，**不入库**；134 dev 本地路径 `/tmp/_doris_p1e_{new,old}.log`）
> **机器可读报告**：`2026-11-20_doris-sync-drill-report-{new,old}.json`（已入库）

## 1. 结论

| 轮次 | 代码 | 断言 | Doris 侧落地 |
|---|---|---|---|
| `old` | git `c61ce0d`（修复前） | **12 / 45** | 列无变化、行无变化 |
| `new` | 本次改动（修复后） | **59 / 59** | 3→6 列、5→3 行 |

修复前对 7 个「应该同步」的用例（U1/U2/U3/U4/U5/U9/U10）**通过数为 0**。

## 2. 靶场

| 项 | 值 |
|---|---|
| 源库 | 134 dev MySQL `127.0.0.1:3306` / `hly_accesscard`（instance id=2） |
| 目标库 | 134 dev 本地 Doris `172.20.2.134:9030` / `ods`（instance id=13，`db_type=doris`） |
| 库对 | id=1「accesscard 库对 (134 dev 演练)」，**临时**切到 Doris 目标，演练后原样恢复 |
| 表名规则 | `ods_<库简称>_<源表名>_<后缀>`，简称 `accard`，后缀候选集 `df,di`（与生产同构） |
| 镜像工单审批组 | `prod core for 历史库`（group_id=22） |

**为什么是"临时切库对"而不是新建**：`DdlSyncPair.unique_together = (source_instance, source_db)`，
134 dev 已有库对 id=1 占着 `(inst=2, hly_accesscard)` → 新建必冲突。设计稿 §6.1 引用了
「现有库对 id=1 的白名单」，故演练复用 id=1，脚本自带备份 + 恢复校验（实测恢复校验 PASS）。

### 2.1 靶表（演练前）

```sql
CREATE TABLE `ods`.`ods_accard_accesscard_groupuser_df` (
  `id` bigint NOT NULL, `group_id` bigint NOT NULL, `user_id` bigint NOT NULL
) ENGINE=OLAP UNIQUE KEY(`id`) DISTRIBUTED BY HASH(`id`) BUCKETS 3
PROPERTIES ("replication_num" = "1");   -- 种子 5 行

CREATE TABLE `ods`.`ods_accard_accesscard_account_di` (
  `id` bigint NOT NULL, `username` varchar(64) NOT NULL,
  `card_no` varchar(32) NOT NULL, `created_at` datetime
) ENGINE=OLAP UNIQUE KEY(`id`) DISTRIBUTED BY HASH(`id`) BUCKETS 3
PROPERTIES ("replication_num" = "1");   -- 种子 3 行
```

`ods_accard_accesscard_black_detail_df` **刻意不建** —— U6 用例依赖「Doris 无对应表」。

## 3. 演练方式

1. 造真实 `SqlWorkflow`（instance=2 / db=`hly_accesscard`）+ `SqlWorkflowContent`
2. 改 `status` → `workflow_review_pass` 触发**真实 `post_save` signal** →
   `workflow_passed_handler` → 名单判定 → 表名映射 → 语法转换 → 建镜像工单 → 写 history
3. 取镜像工单的 `sql_content`，过平台自己的 **`DorisEngine.execute_check`**（审核层）
4. 用平台自己的 **`DorisEngine.execute_workflow`**（执行层）在 Doris 上真跑
5. 回查 Doris 表结构与行数

Archery 元库全程走 `transaction.savepoint_rollback()` → 演练工单 / history 不留残留。

## 4. 用例与结果（修复后）

| 用例 | 源工单 SQL | history | 镜像工单 SQL | Doris 执行 | 落地验证 |
|---|---|---|---|---|---|
| U1 | `ALTER TABLE accesscard_groupuser ADD COLUMN sync_probe_col INT NULL COMMENT '同步演练'` | syncing | `ALTER TABLE \`ods_accard_accesscard_groupuser_df\` ADD COLUMN sync_probe_col INT NULL COMMENT '同步演练';` | ✅ 审核 0 错 / 执行成功 | 新列 `sync_probe_col` 落地 |
| U2 | `ALTER TABLE accesscard_groupuser ADD COLUMN u2_col INT, ALGORITHM=INPLACE, LOCK=NONE` | syncing | `ALTER TABLE \`ods_accard_accesscard_groupuser_df\` ADD COLUMN u2_col INT;` | ✅ | 新列 `u2_col` 落地 |
| U3 | `ALTER TABLE accesscard_groupuser ADD COLUMN u3_col INT FIRST` | syncing | `ALTER TABLE \`ods_accard_accesscard_groupuser_df\` ADD COLUMN u3_col INT;` | ✅ | 新列 `u3_col` 落地 |
| U4 | `DELETE FROM accesscard_groupuser WHERE id = 3` | syncing | `DELETE FROM \`ods_accard_accesscard_groupuser_df\` WHERE id = 3;` | ✅ | id=3 行被删 |
| U5 | `DELETE FROM accesscard_groupuser WHERE id = 5 LIMIT 1` | syncing | `DELETE FROM \`ods_accard_accesscard_groupuser_df\` WHERE id = 5;` | ✅ | id=5 行被删 |
| U6 | `ALTER TABLE accesscard_black_detail ADD COLUMN u6_col INT` | skipped | — | — | 原因「Doris 目标库 ods 无对应表 (候选: ods_accard_accesscard_black_detail_df, ods_accard_accesscard_black_detail_di)」 |
| U7 | `ALTER TABLE accesscard_test_diff ADD COLUMN u7_col INT` | skipped | — | — | 原因「白/黑名单不匹配 (orphan)」 |
| U8 | `CREATE INDEX idx_u8 ON accesscard_groupuser (group_id)` | skipped | — | — | 原因「Doris 的 CREATE INDEX 建的是 inverted index, 与 MySQL B-tree 索引语义不同, 已跳过」；history 记录了表名 `accesscard_groupuser` |
| U9 | `ALTER TABLE accesscard_account ADD COLUMN u9_col INT` | syncing | `ALTER TABLE \`ods_accard_accesscard_account_di\` ADD COLUMN u9_col INT;` | ✅ | 后缀消歧：候选 `df`/`di` 中只有 `di` 存在 → 选 `di`；新列落地 |
| U10 | `ALTER TABLE accesscard_black_detail ADD COLUMN u10_col INT`（配了表级覆盖 `target_table_name`） | syncing | `ALTER TABLE \`ods_accard_accesscard_account_di\` ADD COLUMN u10_col INT;` | ✅ | 表级覆盖生效；新列落地 |

### 4.1 gh-ost 强制禁用

U1 / U4 的**源工单** `enable_gh_ost=True`，对应**镜像工单** `enable_gh_ost=False` —— 两项均验证通过。

### 4.2 Doris 侧落地前后

| 目标表 | 演练前 | 演练后 |
|---|---|---|
| `ods_accard_accesscard_groupuser_df` | `['id','group_id','user_id']` / 5 行 | `['id','group_id','user_id','sync_probe_col','u2_col','u3_col']` / **3 行** |
| `ods_accard_accesscard_account_di` | `['id','username','card_no','created_at']` / 3 行 | `['id','username','card_no','created_at','u9_col','u10_col']` / 3 行 |

被删的行精确核对：`SELECT COUNT(*) ... WHERE id IN (3,5)` = 0。
U6/U7/U8 跳过 → Doris 上**没有任何** `u6_col` / `u7_col` 痕迹。

## 5. A/B 对照（修复前）

只换 `sync_trigger.py` 一个文件（修复前 = `git show c61ce0d:...`，md5 `f9a8d70626003078614e1e2bb067f462`），
库对配置、源工单 SQL、靶表、种子数据全部一致。

| 用例 | 修复前 | 修复后 |
|---|---|---|
| U1 ADD COLUMN | skipped：`目标历史库 ods.accesscard_groupuser 无此表 (源库有/历史库无), 跳过同步` | 镜像工单 + Doris 执行成功 |
| U2 | 同上 skipped | 专有子句剥离 + 执行成功 |
| U3 | 同上 skipped | `FIRST` 剥离 + 执行成功 |
| U4 DELETE | **history 无记录** | 镜像工单 + 执行成功 |
| U5 DELETE | **history 无记录** | `LIMIT` 剥离 + 执行成功 |
| U6 | skipped（原因写的是「ods 库无此表」，不是「无对应表」） | skipped，原因写明「无对应表」 |
| U7 | skipped（名单判定，行为一致） | skipped，原因一致 |
| U8 | skipped（原因写的是「ods 库无此表」，不是「inverted index」） | skipped，原因写明「inverted index」 |
| U9 / U10 | 无对应能力（skipped） | 生效 |
| Doris 列数 | 3（无变化） | 6 |
| Doris 行数 | 5（无变化） | 3 |

> **修复前 12 项「通过」的构成**：3 项是**空串假阳性**（U2-strip / U3-strip / U5-strip-limit ——
> 旧版没生成镜像工单，SQL 是空串，自然「不含 ALGORITHM/FIRST/LIMIT」），
> 其余 9 项是「跳过类」断言（旧版也跳过了，但 U6/U8 的**原因断言 FAIL**）。

## 6. 残留与恢复

| 项 | 状态 |
|---|---|
| 库对 id=1 | 已恢复为 `target=inst2 / hly_accesscard_history / prefix='' / suffixes='df,di'`，**恢复校验 PASS** |
| `DdlSyncTable.target_table_name` 覆盖字段 | 已清空（`''`） |
| Archery 元库 | 演练新增 history 条数 = **0**（savepoint rollback） |
| Doris 靶表 | 保留（演练产物，不删表，与「生产不删库表」口径一致） |
| 134 dev 服务 | `archery-prod-gunicorn` / `archery-prod-qcluster` 均 active |
| 110 prod | **全程未触碰** |

## 7. 复现

```bash
# 1) 部署校验（md5 双向 + 迁移状态 + 服务状态）
python scripts/_doris_p1e_check.py

# 2) 单测
python scripts/_pytest134.py "tests/test_ddl_sync_doris.py tests/test_ddl_sync_bug49.py \
  tests/test_ddl_sync_bug50.py tests/test_ddl_sync_bug51.py"

# 3) 演练（134 dev）
python scripts/_deploy.py "G:\...\scripts\_doris_p1e_drill.py" "/tmp/_doris_p1e_drill.py" 172.20.2.134
python scripts/_ssh.py 134 "cd /opt/archery/prod && cat /tmp/_doris_p1e_drill.py | \
  DRILL_TAG=new DRILL_EXEC=1 PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell"

# 4) A/B: 换回修复前版本再跑一遍（跑完必须换回新版并校验 md5）
python scripts/_extract_old_sync_trigger.py
```

环境变量：`DRILL_TAG`（轮次标签，报告文件名带标签）、`DRILL_EXEC=0`（只判定不真跑）。
