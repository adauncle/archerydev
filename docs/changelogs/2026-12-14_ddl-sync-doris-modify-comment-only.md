# DDL 跨库同步（Doris 目标）：MODIFY COLUMN 只同步 comment，不产生无效镜像工单

> 日期：2026-12-14
> 类型：feat（DDL 跨库同步 / Doris 方言翻译）+ bugfix（无效镜像工单）
> 影响模块：`sql/extensions/ddl_sync/services/sync_trigger.py`
> 关联：`docs/changelogs/2026-12-10_ddl-sync-doris-modify-column-strip.md`（MODIFY COLUMN 整段剥离）
> 触发场景：生产 wf#5226 → 镜像工单 wf#5233 的 `MODIFY COLUMN settle_status` 子句

---

## 1. 症状

生产 SQL 工单 wf#5226 的 DDL 里含这一段子句：

```sql
MODIFY COLUMN `settle_status` tinyint NOT NULL DEFAULT 0
  COMMENT '结算状态：0待结算/不可提现 1已结算/可提现 -1不可提现/不结算 2提现中 3已提现'
```

同步到 Doris 时，该子句**整体无法同步**：

- Doris 的 value column 不支持 `NOT NULL` —— 134 dev Doris 4.0.8 实测报错
  `errCode = 2, detailMessage = Can not change from nullable to non-nullable`
- 2026-12-10 的方案 A（整段剥离）把 `MODIFY COLUMN` 整段剥掉不发送，
  于是**注释的变更也被一起丢掉** —— 源库注释改了，Doris 侧永远同步不过去

同时该源工单里除 `MODIFY COLUMN` 外还有 7 个 `ADD COLUMN`，
需要区分「哪些该同步、哪些该丢」，而不是整条语句一刀切。

### 1.1 生产两侧实际状态（110 prod 只读实测）

| | 类型 | nullable | default | comment |
|---|---|---|---|---|
| **源库 MySQL**<br>`hly_etc_agency.agency_commission_detail_new.settle_status` | tinyint | **NO**（已是 NOT NULL） | 0 | `结算状态：0待结算/不可提现 … 3已提现` |
| **Doris**<br>`ods.ods_agcy_agency_commission_detail_new_df.settle_status` | tinyint | YES | None | `结算状态：0待结算/不可提现 … 3已提现` |

⇒ **两侧 comment 完全相同** ⇒ 这个 `MODIFY COLUMN` 实质只做了「null → not null」，
注释没变 ⇒ 按新口径应当**直接过滤、不产生 Doris 变更**。

---

## 2. 根因

翻译层（`_convert_doris_add_column()`）对 `MODIFY COLUMN` 只有一种处理：
**整段识别为「Doris 不支持的列级子句」→ 丢弃**。

它不区分两件本质不同的事：

| 子句实际改了什么 | Doris 能不能做 | 现在的处理 | 应该的处理 |
|---|---|---|---|
| 只把字段改成 `NOT NULL` | ❌ value column 不支持 | 丢弃 ✅ | 丢弃 ✅（不产生任何 Doris 变更） |
| 顺带改了字段注释 | ✅ **支持只改 comment** | 丢弃 ❌（注释变更丢失） | **只同步 comment** |

⇒ 「Doris 不支持 NOT NULL」被错误地扩大成了「Doris 不支持 MODIFY COLUMN」。

---

## 3. 关键实测（134 dev Doris 4.0.8，`ods` 库，每条独立干净表）

### 3.1 Doris 到底支不支持只改 comment

| # | 语句 | Doris 响应 |
|---|---|---|
| F1 | `MODIFY COLUMN c TINYINT DEFAULT "0" COMMENT '新'`（列有默认值） | ✅ OK |
| F2 | `MODIFY COLUMN c DECIMAL(20,4) COMMENT '新'`（列无默认值，省略 DEFAULT） | ✅ OK |
| F3 | `MODIFY COLUMN c DECIMAL(20,4) DEFAULT NULL COMMENT '新'` | ✅ OK |
| F7 | `MODIFY COLUMN c TINYINT COMMENT '新'`（Doris 侧列无默认值） | ✅ OK |
| F8 | `MODIFY COLUMN c VARCHAR(100) COMMENT '新'` | ✅ OK |
| F4 | comment 与当前值**完全相同** | ❌ `Nothing is changed. please check your alter stmt.` |
| F5 | `MODIFY COLUMN c TINYINT NOT NULL DEFAULT "0" COMMENT '新'` | ❌ `Can not change from nullable to non-nullable` |
| E2 | `MODIFY COLUMN c TINYINT COMMENT '新'`（列**有**默认值但省略 DEFAULT） | ❌ `Can not change default value` |

⇒ 三条硬约束：

1. **只改 comment 是支持的**，但语句里必须带**目标列当前的类型**；
2. **DEFAULT 必须与目标列当前值一致** —— 省略等于「把默认值改成空」→ Doris 拒；
3. **comment 完全相同时 Doris 会拒**（`Nothing is changed`）→ 平台侧必须先判重，不能发过去。

### 3.2 默认值的引号形态（G 组）

| # | 场景 | 结果 |
|---|---|---|
| G1 | 列建为 `DEFAULT 0`（数值），改 comment 时写 `DEFAULT "0"` | ✅ OK |
| G2 | 列建为 `DEFAULT "0"`（字符串），改 comment 时写 `DEFAULT 0` | ✅ OK |
| G3 | 列建为 `DEFAULT "abc"`，改 comment 时写 `DEFAULT "abc"` | ✅ OK |

⇒ Doris 比较默认值时**不区分** `0` 与 `"0"` ⇒ 用双引号包裹 `COLUMN_DEFAULT` 是安全的。

### 3.3 一条 ALTER 里混 ADD COLUMN 与 MODIFY COLUMN

| # | 语句 | Doris 响应 |
|---|---|---|
| A1 | `ALTER TABLE t ADD COLUMN x INT NULL, MODIFY COLUMN c TINYINT DEFAULT "0" COMMENT '新'` | ✅ OK |

⇒ **可以合并成一条 ALTER**（只触发一次 schema change）。

⇒ 但 Doris 的 schema change 是**异步**的：变更期间表状态为 `SCHEMA_CHANGE`，
此时再发任何 ALTER 都会被拒（`state(SCHEMA_CHANGE) is not NORMAL. Do not allow doing ALTER ops`）
⇒ **必须合并成一条**，不能拆成两条语句先后执行。

---

## 4. 修法

### 4.1 判定基准：跟 **源库当前（改动前）comment** 比

判定的是「**这条 ALTER 到底改没改注释**」，所以基准必须是**改动前的注释**，
也就是**源库当前值**（源工单在镜像工单生成时尚未执行，源库还是旧注释）。

> ⚠ 早期版本曾用「Doris 目标列当前 comment」当基准，被 134 dev E2E 证伪并推翻：
> E5（注释没变）反而产生了镜像工单、E6（注释变了）反而没产生 —— 语义整体反了。
> 原因：Doris 侧是「上次同步留下的状态」，跟「本次 ALTER 改没改注释」没有因果关系；
> 只要 Doris 上一次同步已经把注释改成新的，拿 Doris 当基准就会把「改了」判成「没改」。

基准取**源库当前值**后，再叠加一道**目标侧去重**（Doris 侧已经是目标注释就不重复发，
否则 Doris 会拒 `Nothing is changed`）。

### 4.2 分支表

| 判定 | 处理 |
|---|---|
| 源库查不到该列 / 查不动 | **判不了** → 维持 2026-12-10 方案 A（整段剥离），不猜 |
| 子句里没带 `COMMENT` | 丢弃子句 + 留审计（没有可同步的注释变更） |
| 源库当前 comment **==** 工单声明的 comment | 实质只改了 `NOT NULL`，注释没变 → **丢弃子句**，该子句不产生任何 Doris 变更 |
| 源库当前 comment **!=** 工单声明的 comment，且 Doris 侧还不是目标注释 | **只同步 comment** |
| 注释变了，但 Doris 侧已经是目标注释 | 丢弃（Doris 无需变更，避免 `Nothing is changed`） |
| Doris 目标表没有这一列 | 丢弃子句 + 留审计 |

### 4.3 生成的语句

```sql
ALTER TABLE `<目标表>` MODIFY COLUMN `<列>` <Doris 目标列当前类型>
  [DEFAULT "<Doris 目标列当前默认值>"] COMMENT '<新注释>';
```

- 类型取 **Doris 目标列当前类型**（不是源工单里的类型）→ 不触发类型变更；
- DEFAULT 取 **Doris 目标列当前默认值**，有值才带；**绝不输出 `NOT NULL`**；
- 与 `ADD COLUMN` 合并成同一条 ALTER → 只触发一次 schema change。

### 4.4 「不产生 Doris 镜像工单」

整条源语句剥完没有可同步内容时，`kept` 为空 → 既有的 `if not kept: return`
直接生效 ⇒ **不创建镜像工单**，只留一条 `skipped` 审计说明原因。

### 4.5 改动清单

| 位置 | 改动 |
|---|---|
| `_parse_modify_column()` | **新增** —— 解析 `MODIFY [COLUMN]` 子句（列名/类型/可空/默认值/comment） |
| `_source_table_columns()` | **新增** —— 查**源库**表列定义（`information_schema.COLUMNS` 带库表过滤），取「改动前」的注释 |
| `_make_source_column_comment_fetcher()` | **新增** —— 按源表缓存源列注释（一条 ALTER 里多列只查一次源库） |
| `_doris_table_columns()` | **新增** —— 查 Doris 目标表列定义（`information_schema.COLUMNS` 带库表过滤，不全扫） |
| `_make_doris_column_meta_fetcher()` | **新增** —— 按目标表缓存列定义，一条 ALTER 里多列只查一次 |
| `_doris_comment_only_modify()` | **新增** —— 生成「只改 comment」的片段 |
| `_handle_doris_modify_column()` | **新增** —— 分流判定（见 §4.2） |
| `_convert_doris_add_column()` | **改写** —— 新增 `meta_fetcher` / `source_comment_fetcher` 形参；`MODIFY` 子句走分流；`ADD COLUMN` 与 `MODIFY` 合并成一条 ALTER |
| `_to_doris_add_column()` | 兼容入口保留原两元组签名（两个 fetcher 均可选，**不传时行为与改动前完全一致**） |
| `_sync_doris_pair()` | 每个同步对建一次 Doris fetcher + 一次源库 fetcher 并传入 |

### 4.6 零回归保证

`meta_fetcher=None`（默认）时，`MODIFY COLUMN` 仍按 2026-12-10 的方案 A 整段剥离，
既有单测 `tests/test_ddl_sync_doris.py` / `tests/test_ddl_sync_doris_varchar_widen.py`
的断言与调用方式**一行不改**。

`source_comment_fetcher=None`（源库查不动 / 调用方没给）时同样回落到「整段剥离」——
**不猜**，宁可少同步也不产生错误的 Doris 语句。

### 4.7 已知边界（本次不做，写进审计提示 DBA）

- **类型变更**（如 `int` → `bigint`）：本次只同步 comment，类型变更不生效 →
  审计文案里明确写「类型变更未同步」。
- **`CHANGE COLUMN`**（改列名）：Doris 改列名语义不同，仍整段丢弃。
- **源工单里 `ADD COLUMN` 与 `MODIFY COLUMN` 是**两条独立 ALTER** 时，
  Doris 侧会变成两条语句、两次 schema change → 第二次可能撞 `SCHEMA_CHANGE` 状态被拒。
  真实生产案例（wf#5226）是**同一条 ALTER**，已合并。
- **跨 schema 的表名**：判定用的源表取自「库对配的源库名 + 语句里的裸表名」，
  若工单写的是别的 schema 的限定名（`ALTER TABLE \`otherdb\`.\`t1\` ...`），
  查不到该表 → 判不了 → 保守整段剥离（不会误同步, 但注释也同步不过去）。
  与 `_should_sync()` 的既有口径（用裸表名判名单）保持一致。
- **源工单里带库名前缀且该库不在库对配置里**：同上，判不了 → 整段剥离。

---

## 5. 验证

> 环境：134 dev（`172.20.2.134`，`/opt/archery/prod`，端口 9003）—— 唯一真跑场地。
> Doris：134 dev `172.20.2.134:9030`（`ods` 库）。

### 5.1 Doris 能力实测

见 §3（F 组 8 项 + G 组 4 项 + A/E 组 4 项，共 16 项真跑）。

### 5.2 单测

新增 `tests/test_ddl_sync_doris_modify_comment.py`（**42 项**）：

| 组 | 覆盖点 |
|---|---|
| A（7） | `_parse_modify_column()` —— 列名/类型/可空/默认值/comment 解析；转义单引号；无 comment 的子句 |
| B（10） | 分流判定 —— 注释变了 → 只同步注释；注释没变 → 丢弃；Doris 无此列 → 丢弃；Doris 已是目标注释 → 丢弃；无 COMMENT → 丢弃；源库/目标侧判不了 → unknown（维持原行为） |
| C（7） | 生成语句 —— 带 Doris 当前类型与当前默认值；不输出 `NOT NULL`；与 `ADD COLUMN` 合并成一条 ALTER |
| D（5） | 端到端 —— 注释没变且整条只有该子句 ⇒ **不产生镜像工单** + 留 skipped 审计；注释变了 ⇒ 镜像工单里带 comment-only 的 MODIFY；源库判不了 ⇒ 不产生镜像工单 |
| E（4） | **零回归** —— 不传 fetcher 时行为与改动前逐字一致；只传 Doris fetcher 不传源库 fetcher 也一样；MySQL 目标库路线零影响 |
| F（7） | 源库取值 —— `information_schema.COLUMNS` 查注释；查不动 → None；源表查不到 → None；源表在但无该列 → False；按源表缓存只查一次 |
| G（2） | Doris 侧列定义 —— `SHOW COLUMNS` 解析（类型带精度）+ 注释；查不动 → None |

`tests/ -k ddl_sync`：**279 passed**（基线 266，本轮 +13）。

### 5.3 134 dev 端到端 + A/B 对照

E2E 真连 134 dev 的 Doris 4.0.8（`ods` 库）+ MySQL 8.0.22（`archery` 库），
**源表真建**（`e2e_modify_comment_t1`，`settle_status` 注释 = 改动前的值）——
判定基准改成源库当前注释后，源表必须真实存在才有意义。

**A 侧（改动后：源库侧判据）：34 PASS / 0 FAIL**

| 用例 | 结果 |
|---|---|
| E0 准备（源表 + Doris 表真建，源列注释 = 改动前值） | PASS |
| E1 注释没变 → 生成空 SQL + 审计原因写明「COMMENT 未变更」 | PASS |
| E2 注释变了 → 只生成 MODIFY（带 Doris 现值类型、绝不带 `NOT NULL`） | PASS |
| E3 ★ 生成的语句**真在 Doris 上执行成功** + DESC 确认 comment 真落地 | PASS |
| E4 ★ 「ADD COLUMN + 只改注释」合并成一条 ALTER，**真在 Doris 执行**，新列与注释同时落地 | PASS |
| E5 ★ 注释没变 → **不产生镜像工单** + 留 skipped 审计 | PASS |
| E6 ★ 注释变了 → 产生镜像工单（SQL 只含 MODIFY），**镜像 SQL 真在 Doris 跑通** + 审计 syncing | PASS |
| E7 清理（源表 / Doris 表 / 工单 / 审计 / 库对 / 白名单 / 组）+ 残留复查 | PASS |

**B 侧（改动前那版：用 Doris 目标列当前 comment 当判据，跑同一套脚本）**

| 用例 | B 侧 | A 侧 |
|---|---|---|
| E1 注释没变 → 空 SQL | PASS | PASS |
| E2 注释变了 → 只同步注释 | PASS | PASS |
| E3 / E4 真在 Doris 执行 | PASS | PASS |
| **E5.1 注释没变 → 不产生镜像工单** | **FAIL**（反而产生了镜像工单 #10249） | PASS |
| **E5.2 留 skipped 审计** | **FAIL**（审计状态是 `syncing`） | PASS |
| **E5.3 审计原因写明 COMMENT 未变更** | **FAIL** | PASS |
| E6 注释变了 → 产生镜像工单 | PASS | PASS |

⇒ **因果坐实**：B 侧在「注释没变」时照样建了 Doris 镜像工单（语义反转），
A 侧改成按源库当前（改动前）注释判定后，该场景被正确过滤成 0 镜像工单。

### 5.4 生产形态复核（110 prod 只读）

生产 wf#5226 的 `MODIFY COLUMN settle_status` 里声明的注释与源库当前注释**完全相同**
（两侧都是「结算状态：…3已提现」）⇒ 属于「注释没变，只是 null → not null」这一类
⇒ 按新口径**不产生 Doris 镜像工单**（改动前是剥掉子句保留其余 ADD COLUMN；
若工单里只有这一个子句，改动前也会因剥空而不建工单，行为一致）。

### 5.5 全仓回归

改动前基线 **812 passed / 7 failed** ⇒ 改动后 **865 passed / 7 failed**
（本轮 +13 单测），7 个 failed 与改动前**逐条一致**（钉钉 OA 线既有夹具 FK 1452）。
同一子集（排除本特性新测试文件）在改动前后都是 **823 passed / 7 failed** ⇒ 零回归。

### 5.6 110 prod 上线记录（2026-12-14 12:33，产品负责人当轮授权）

| 项 | 值 |
|---|---|
| 备份锚点 | `/dbdata/archery_v114_c9236a0/_bak_doris_modify_comment_20261214/sql/extensions/ddl_sync/services/sync_trigger.py` |
| 备份 md5 | `0c3636e600290ae5e412e39448c107d3`（= 改动前版本） |
| 发布前 md5 | `0c3636e600290ae5e412e39448c107d3` |
| 发布后 md5 | `c9a37644fd9ad3a6ebafb1a21641548c`（md5 双向校验一致） |
| 属主 / 权限 | `archery:archery` / `664` |
| 重启 | `archery-v114-gunicorn` + `archery-v114-qcluster`，12:33:21 同时重启，均 `active` |
| journal | gunicorn 0 报错、qcluster 0 报错 |
| HTTP | 9123 `/accounts/login/` → 302（健康） |

**发布前核对**：线上 `sync_trigger.py` 与仓库 HEAD 版本**逐字节一致**（diff 0 处）
⇒ 无生产独有补丁，可直接覆盖。

**生产只读 dry-run 验证**（不建镜像工单 / 不写审计 / 不执行任何 DDL）：

| 用例 | 结果 |
|---|---|
| 真实库对 `doris_ods_hly_etc_agency`（pair 26）+ 真实源工单 wf#5226 的 SQL | 语句识别 5 条 add_column |
| 源库当前（改动前）`agency_commission_detail_new.settle_status` | 注释 = `结算状态：…3已提现`，与工单声明**相同** |
| Doris 目标列现值 `ods_agcy_agency_commission_detail_new_df` | tinyint / 无默认值 / 注释同上 |
| 注释没变 → `MODIFY COLUMN` 子句 | **被剔除**，生成 SQL 只含 5 个 `ADD COLUMN`，**不含 MODIFY** |
| 剔除原因 | 「本次 COMMENT 未变更（源库当前注释与工单声明一致）-> 该子句不产生 Doris 变更」 |
| 假设注释改了（只在内存构造，不落库不执行） | 生成 `MODIFY COLUMN \`settle_status\` tinyint COMMENT '<新注释>'` —— 带 Doris 现值类型、**不含 NOT NULL**、无 DEFAULT（Doris 侧本就没有默认值） |
| dry-run 写库检查 | SqlWorkflow 5244 → 5244、DdlSyncHistory 5625 → 5625 ⇒ **未写库** |

⇒ 生产这条 wf#5226 属于「注释没变、只是 null → not null」这一类
⇒ 新口径下**不产生 Doris 镜像工单**（整条剥空 → kept 为空 → 不建工单，与改动前一致）。

> dry-run 脚本把每条语句都指向 `agency_commission_detail_new` 对应的目标表做对比，
> 方便看翻译结果；**逐表目标表映射**（`_doris_target_candidates` / `_doris_existing_tables`）
> 本次**一行未改**，生产行为不受影响。

---

## 6. 踩坑

1. **「Doris 不支持 NOT NULL」≠「Doris 不支持 MODIFY COLUMN」** —— 前者只否掉列级约束，
   后者才是语法层面的不支持。**先做能力实测再决定翻译策略**，别从一次报错推广成整类不支持。
2. **Doris 的 `MODIFY COLUMN` 是异步 schema change** —— 变更期间表状态是 `SCHEMA_CHANGE`，
   期间任何 ALTER 都被拒 ⇒ 能合并成一条就合并，否则 DBA 会看到莫名其妙的失败。
3. **省略 DEFAULT 等于「改默认值」** —— Doris 报 `Can not change default value`，
   不是语法错，很容易误判成「Doris 不支持 MODIFY」⇒ 生成语句必须带目标列当前的默认值。
4. **`COLUMN_DEFAULT` 丢了引号形态** —— information_schema 返回的是裸值 `0`，
   但 G1/G2 实测 Doris 不区分 `0` 与 `"0"` ⇒ 统一用双引号包裹即可。
5. **判定基准要用「改动前的值」，不是「上次同步留下的值」** —— 判定的是「这条 ALTER 改没改注释」，
   基准必须是改动前的注释（源库当前值，源工单尚未执行）；
   拿「Doris 侧当前注释」当基准会把语义判反（E5/E6 反向失败，见 §5.3），
   因为 Doris 侧是上一次同步的残留状态，与本次 ALTER 没有因果关系。
6. **`Nothing is changed` 是个有用的信号** —— Doris 会自己判重并拒收，
   说明平台侧**必须**先判重，否则 DBA 会看到「什么都没改但失败了」的工单。
7. **目标侧去重不能省** —— 判定基准在源侧，但发不发语句还要看目标侧：
   Doris 侧已经是目标注释时必须跳过，否则 Doris 抛 `Nothing is changed` 让镜像工单失败。
