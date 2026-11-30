# DDL INSTANT 形态门误判：多列 ADD COLUMN 被当成 INPLACE，大表被推进 gh-ost 队列

> 日期：2026-11-30
> 类型：bugfix（分流逻辑）
> 影响模块：`sql/extensions/ddl_gh_ost/services/instant_add_column.py`、`sql/extensions/ddl_gh_ost/services/table_risk.py`、`sql/extensions/ddl_gh_ost/views.py`
> 触发工单：生产 #5156「好慧运上线需要调整的表结构」
> 关联：DBA-bug-47（`docs/changelogs/2026-10-21_dba-bug-47-instant-add-column-native.md`）、DBA-bug-48（风险分档）、DBA-bug-52（CREATE INDEX 误判大表）

---

## 1. 症状

生产工单 **#5156**（实例「物流-好慧运-变更」/ 库 `hly_platform`）审批通过后，业务方反馈：

> 「工单语句都是 add column xx，为什么没有执行按钮」

页面实际状态：

- 工单状态 `workflow_review_pass`（审核通过）
- gh-ost 面板显示 **1 个 task / 1 个执行中**，task #71 状态「排队中」、进度 0%、开始时间 `-`
- 小表原生 ALTER 执行结果 **5 条全是「待执行」**
- 工单页**没有「立即执行」按钮**

提交人（研发组）无执行权限，页面上找不到任何可点的执行入口。

---

## 2. 根因

工单 6 条语句**全部是末尾加列、无 AFTER**（业务方最常见的写法），按产品口径应该走 MySQL 8 online DDL 原生执行、不该进 gh-ost。

实际被判成 gh-ost，是 4 个缺陷叠加的结果。

### 缺陷 1（直接根因）：形态门用「裸逗号」判断多子句

`instant_add_column.py:179`

```python
_MULTI_CLAUSE_RE = re.compile(r",")   # 任何逗号都算「多子句」
```

`:212-213` 用它把一条 ALTER 判成「非纯 ADD COLUMN」→ 风险等级从 `instant` 降级成 `inplace`
→ 再按 INPLACE 阈值 50MB 判定是否走 gh-ost。

三个连带后果：

| 后果 | 说明 |
|---|---|
| **多列 ADD COLUMN 被拦** | 一条 ALTER 加多列（逗号分隔多个 ADD COLUMN）是业务方最常见写法，全部被误判成 inplace |
| **单列也���被拦** | 逗号在**类型定义内部**（`decimal(15,2)` / `enum('a','b')` / `set(...)` / `point(x,y)`）也会命中，跟「多子句」毫无关系 |
| **COMMENT 自由文本误伤** | `:140-176` 的关键字表对整段 body 裸 `search`，COMMENT 里出现 `change` / `drop` / `after` 等词即被误拦 |

### 缺陷 2：INSTANT 短路跳过了门 3（表条件门）

`table_risk.py:339-348` 的 INSTANT 分支只用了**版本门 + 形态门**，没有调用门 3
（`check_table_conditions`：InnoDB / 非 Compressed / 非分区 / 无全文空间索引 / 非临时表）。

而 `views.py:434-436` 的注释写着「`table_risk.evaluate_ddl_risk` 已完整包含 DBA-bug-47 的三重门」——
**注释与实现不符**。完整三重门 `can_use_instant_add_column` 全项目**零调用点**（只在定义处出现）。

⇒ 分区表 / 压缩行格式 / 带全文或空间索引的表，会被误判成 INSTANT 走原生；
MySQL 实际不支持 INSTANT → **静默降级 INPLACE 重写全表**。

### 缺陷 3：`ALGORITHM=INSTANT` 兜底跟着 `route_reason` 走

`views.py:668-677`：只有 `route_reason == "instant"` 时才给原生 ALTER 追加 `ALGORITHM=INSTANT`。

#5156 那 5 张小表 `route_reason` 被标成 `inplace` ⇒ **没有追加** ⇒ 裸 ALTER 让 MySQL 自己选算法。
这次碰巧对（MySQL 自己选了 INSTANT），但没有「不满足就当场报 1845/1846」的兜底。

### 缺陷 4（放大器）：提交页「检测到大表自动勾 gh-ost」

`sql/templates/sqlsubmit.html:884-894`（9/18 拍板）：提交页检测到大表就自动勾上「启用 gh-ost」。

缺陷 1/2 让大表误报 → 自动勾 gh-ost → 工单 `enable_gh_ost=True` → 审批通过后 lazy auto-enable
建 gh-ost task → 工单页「立即执行」被 `has_active_ghost_task` 守卫藏掉（`sql/views.py:1359`）。

### 缺陷 5（E2E 新发现，锁表风险最高）：information_schema 统计陈旧 → 大表被当 0 字节小表

**134 dev 端到端真跑时暴露的**（不是推演，是实测）：

| 时机 | TABLE_ROWS | DATA_LENGTH |
|---|---|---|
| 刚灌完 25 万行 | 250000（准） | **16384**（16KB，统计未刷新） |
| `ANALYZE TABLE` 之后 | 245443 | 76136448（72.6MB 真值） |

MySQL 8.0 的 `information_schema.TABLES.DATA_LENGTH` 是**持久化统计**
（`information_schema_stats_expiry` 默认 **86400 秒 = 24 小时**才刷新）。

`fetch_table_size` 拿到 16KB → `size_mb = 0.0` → `evaluate_ddl_risk` 判「远小于 50MB 阈值」
→ **大表走原生 ALTER**（`MODIFY` / `AFTER` / `ADD INDEX` 这类 = 锁写或全表重写）。

本模块开头就写着「查不到就当小表是危险方向, 必须反过来」，
但老代码只防了「查不到**行**」（`None` → 保守走 gh-ost），
**没防「查到行但统计是陈旧的」** → 仍然走危险方向。

⇒ 这是**独立于 #5156 的既有生产风险**：任何刚建表 / 刚灌过数据的表，
在 24 小时统计窗口内走 Archery 提交 DDL，都可能被当成小表直接原生执行。

### 完整因果链

```
多列 ADD COLUMN
  → 裸逗号正则误拦（缺陷 1）
  → 降级 inplace → 85MB ≥ 50MB 阈值
  → 判为「大表」→ 提交页自动勾 gh-ost（缺陷 4）
  → 审批通过后建 gh-ost task #71
  → 「立即执行」被藏（has_active_ghost_task 守卫）
  → 提交人无执行权 → 零执行入口 → 业务方来问人
```

---

## 3. 影响面

### 3.1 走错的工单

- 所有**一条 ALTER 加多列**的工单（业务最常见写法）→ 风险等级被降成 inplace
- 大表（≥50MB）⇒ 进 gh-ost 队列 ⇒ 「立即执行」消失 ⇒ RD 零执行入口
- 小表（<50MB）⇒ 仍走原生，但没追加 `ALGORITHM=INSTANT`（缺陷 3），失去当场报错兜底
- **单列** `ADD COLUMN c decimal(15,2)` 在大表上同样会被推进 gh-ost 队列

### 3.2 #5156 的实际代价（生产实测）

| 项 | 实际值 |
|---|---|
| gh-ost task #71 | 16:37:12 → 16:37:27，**15 秒**，126339 行全量拷贝，cut-over 成功 |
| 5 条小表原生 ALTER | 16:37:12.60 → 16:37:13.27，**总耗时 0.68 秒** |

0.68 秒说明这 5 条 MySQL 实际走的就是 INSTANT 秒级（只是被误标成 `inplace`）。
**修复后同样的语句不会再进 gh-ost 队列**：既省掉大表的影子表 + 12.6 万行全量拷贝 + cut-over 锁表窗口，
也让工单回到「立即执行」按钮路径，业务方自己就能点。

### 3.3 风险面（修好之后）

大表 ADD COLUMN 将直接走原生 INSTANT，不再有 gh-ost 兜底。这在语义上是正确的
（末尾加列只改数据字典，不动表数据），但必须保住 `ALGORITHM=INSTANT` 强制追加，
否则 MySQL 降级时会静默 INPLACE 重写全表。

---

## 4. 修法

### 改动 1：`instant_add_column.py::check_alter_shape` 重写形态门

- 删除 `_MULTI_CLAUSE_RE`（裸逗号判断）
- 改用**顶层逗号切分**（复用 `column_diff.py:690` 的 `_split_top_level_commas`，忽略括号内 / 引号内逗号）
- **逐子句**独立校验：
  - 子句必须是 `ADD [COLUMN] <列名> <列定义>`；`ADD INDEX/KEY/CONSTRAINT/PRIMARY/UNIQUE/...` 等表级操作关键字直接拒
  - 每个子句都不能带 `AFTER` / `FIRST` / `ALGORITHM` / `LOCK` / `MODIFY` / `CHANGE` / `DROP` / `RENAME` / 分区子句 / 引擎 / 字符集子句
  - 列级约束逐条查：`AUTO_INCREMENT` / `PRIMARY KEY` / `UNIQUE` / `STORED generated` / `INVISIBLE` / 函数默认值
- **关键字扫描前先剥掉字符串字面量**（COMMENT / 默认值里的 `change` / `drop` / `after` 不再误伤）
- `evidence` 里回传 `column_count`，供 summary 展示「N 列」

### 改动 2：`table_risk.py::evaluate_ddl_risk` 补上门 3

- INSTANT 分支调用 `check_table_conditions`（表条件门），不通过则不短路 INSTANT，
  按 INPLACE 阈值继续判定（而不是直接放行）
- `result` 增加 `table_gate` 字段，详情页可见判定明细
- 修掉 `views.py:434-436` 的注释漂移（明确门 3 在 `table_risk` 里）

### 改动 3：`table_risk.py::classify_alter_operation` 逐子句判定

- COPY / INPLACE 关键字改为**逐子句**扫描（剥字符串字面量后），避免整段 body 裸 search
- INSTANT 的 `matched` 带上列数：「纯 ADD COLUMN ×3 (8.0.12+ 走 INSTANT 秒级)」

### 改动 4：`table_risk.py::fetch_table_size` 统计自洽性校验

- 有行但字节数荒谬小（`size_bytes < rows × 16`，16 字节 = InnoDB 单行最小物理开销下界）
  → 判定统计陈旧 → **按查不到处理**（返回 `None`）→ 保守走 gh-ost
- 空表（`rows = 0`）不触发（0 字节是合理的，仍然走原生）
- 校验不过时打 WARNING 日志（表名 / 行数 / 字节数 / 期望下限），便于事后审计

### 不改动的部分

- `AFTER` / `FIRST` 一律不走原生 —— **保持产品口径不变**（8.0.12~8.0.28 静默降级 INPLACE 重写全表）
- `_trigger_native_alters` 不改：`route_reason` 修好后自动变成 `instant`，
  `ALGORITHM=INSTANT` 兜底自动生效
- Doris 跨库同步路线不受影响（`sync_trigger.py` 不依赖本模块）

---

## 5. 验证

### 5.1 单元测试：新增 57 项 + 既有相关 53 项

`tests/test_ddl_instant_shape_gate.py`（新增）覆盖：

| 块 | 覆盖 | 结果 |
|---|---|---|
| 形态门放行 | 多列 ADD COLUMN（2/3/4 列）/ **单列** `decimal(15,2)` / `enum('a','b')` / `set` / `point(1,2)` / COMMENT 含 `after`·`change`·`drop` / 列名叫 `after`·`first` / 生产 #5156 两条真实 SQL | 17/17 PASS |
| 形态门拦截 | `AFTER` / `FIRST` / 多列中夹 `AFTER` / `AFTER`+COMMENT / `ALGORITHM=` / `LOCK=` / `AUTO_INCREMENT` / `PRIMARY KEY` / `UNIQUE` / `STORED generated` / `INVISIBLE` / 函数默认值 / `ADD INDEX` / `ADD CONSTRAINT` / `ADD PRIMARY KEY` / 非 ALTER | 17/17 PASS |
| 分类器 | 多列 → instant（带列数 ×4）/ 单列 decimal → instant / COMMENT 含 change **不判 COPY** / AFTER → inplace / MODIFY → copy / `CREATE INDEX` → inplace（DBA-bug-52 回归） | 6/6 PASS |
| 风险评估 | 大表多列 → `use_ghost=False` / `threshold_source=instant` / 大表单列 decimal → 原生 / 大表多列**不告警** / 大表 AFTER → 仍 gh-ost / 大表 MODIFY → 仍 gh-ost / 门 3 不过（分区表）→ 降级 INPLACE 且大表仍 gh-ost / 门 3 不过 + 小表 → 仍原生 / 5.7 → COPY 阈值 | 9/9 PASS |
| 统计自洽性 | 25 万行 + 16KB → 判查不到 / ANALYZE 后 72.6MB 正常 / 空表不误判 / 1 行表不误判 / 查不到行 → None / 统计陈旧 → `evaluate_ddl_risk` 保守走 gh-ost | 6/6 PASS |
| 兜底 | `build_instant_alter_sql` 追加 `ALGORITHM=INSTANT` / 已带 ALGORITHM 时原样返回 | 2/2 PASS |

既有相关测试（`test_ddl_risk_bug52` / `test_ddl_ghost_*`）**53 项零回归**。

### 5.2 134 dev 端到端真跑：18/18 PASS

环境：134 dev / MySQL **8.0.22**（instance id=1）—— 正好落在 8.0.12~8.0.28 区间，
既能验证「末尾加列可 INSTANT」，也能验证「AFTER 不能 INSTANT」。

真实造了一张 **72.6MB / 245443 行** 的表（真实阈值，不改配置作弊），
走**真实工单链路**（`SqlWorkflow` + `SqlWorkflowContent` + `_enable_ghost_for_workflow`）。

| # | 断言 | 结果 |
|---|---|---|
| A16 | 统计陈旧时被识别（不把 16KB 当真值） | `fetch_table_size=None` |
| A17 | 统计陈旧 → 保守走 gh-ost（不误判成小表走原生） | `degraded=True` |
| A1 | 测试表 > 50MB | rows=245443 size=72.6MB |
| A2 | **A/B 对照**：老逻辑（裸逗号）判非纯 → 会降级 inplace | `old_shape=False` |
| A3 | **A/B 对照**：新逻辑判 INSTANT 形态 | `纯 ADD COLUMN ×4` |
| A4 | 大表多列 → `use_ghost=False` / `threshold_source=instant` | 表 72.6MB，无视大小 |
| A5 | **工单链路 0 个 DdlGhostTask** ⇒「立即执行」按钮能回来 | `tasks=0` |
| A6 | `small_alters` 含该表且 `route_reason=instant` | 1 条 INSTANT |
| A6b | 执行 SQL 已追加 `ALGORITHM=INSTANT` | ✔ |
| A7 | **真执行成功** | `error=None` |
| A8 | **真执行耗时 0.009 秒**（证明走 INSTANT 秒级，不是 INPLACE 重写） | 0.009s |
| A9 | **DESC 回读 4 个新列都在**（数据无损） | id/pad/sg_a/sg_b/sg_c/sg_d |
| A10 | 单列 `decimal(15,2)` 也走原生 INSTANT | 表 72.6MB |
| A11 | 单列 decimal 真执行 + DESC 回读 `sg_e` 存在 | ✔ |
| A12 | **AFTER 仍走 gh-ost（防呆没被修坏）** | 72.6MB ≥ 50MB |
| A13 | AFTER 工单链路确实建了 1 个 DdlGhostTask（A5 的反向对照） | `tasks=1` |
| A14 | 分区表（门 3 不过）不判 INSTANT → 保守降级 | `table_gate.passed=False` |
| A15 | 清理干净（表 / 工单 / task 归零） | tables=0 wf=0 task=0 |

演练产物（2 张测试表 + 2 张工单 + 1 个 ghost task）**全部清理干净**。

### 5.3 HTTP 层验证：7/7 PASS（页面级）

走 Django test client（完整 WSGI 栈：middleware + view + template）请求真实 `/detail/<id>/` 页面。
前置条件：真实造 72.6MB 大表 + `ANALYZE` 刷新统计（否则预检失败会建 `precheck_failed` task）。

| # | 断言 | 结果 |
|---|---|---|
| H0 | 前置：测试表 > 50MB 且统计新鲜 | 72.6MB |
| **H1** | **多列工单详情页出现「立即执行」按钮**（`value="立即执行"`） | ✔ ← **#5156 问题的直接答案** |
| H2 | 多列工单详情页不出现 gh-ost 面板 | ✔ |
| H2b | 多列工单没有建 ghost task | `tasks=0` |
| H3 | AFTER 工单详情页**无**「立即执行」按钮（防呆没被修坏） | ✔ |
| H4 | AFTER 工单详情页**有** gh-ost 面板 | ✔ |
| H5 | 清理干净（工单 / task / 表归零） | ✔ |

> 断言写法注意：按钮必须用**元素本身**（`value="立即执行"`）来判定，
> 不能用 `id="btnExecuteOnly"` —— 模板 JS 里也有 `$("#btnExecuteOnly")` 引用，用 id 会假阳性。

### 5.4 全仓回归：零回归

134 dev：`pytest tests/ --deselect tests/test_sql_inspect_tasks.py`
（该文件单独跑会卡住，是既有约定）

| 项 | 改动前（Phase 4 基线） | 改动后 | 差值 |
|---|---|---|---|
| passed | 648 | **705** | **+57**（= 本次新增单测数） |
| failed | 7 | 7 | 不变 |
| collected | 666 | 723 | +57 |

7 条失败**全是钉钉 OA 线的既有夹具 bug**，与改动前失败集合逐条一致：

| 失败用例 | 原因 |
|---|---|
| `test_dingtalk_oa_integration.py::test_dingtalk_driver_start_success_writes_running` | `external_id` 断言类型不符 |
| `test_dingtalk_oa_integration.py::test_reconcile_force_fallback_after_3_failures` | `select_related('workflow')` 字段名错误 |
| `test_dingtalk_person_notifier.py` 5 条 | `ext_group_dingtalk_auditor` 外键 1452（`resource_group_id=25` 不存在） |

这 7 条已另立任务（钉钉 OA 线夹具 bug），与本次改动无关。

---

## 6. 上线记录

**上线状态：已发布到 110 prod**（2026-11-30 17:08:59 ~ 17:09:19，产品负责人当轮明确授权）

### 6.1 发布步骤（授权后执行）

```bash
# 1) 备份现有文件到回滚锚点
python scripts\_ssh.py 110 "cd /dbdata/archery_v114_c9236a0 && mkdir -p _bak_shape_gate_20261130 && cp sql/extensions/ddl_gh_ost/services/instant_add_column.py sql/extensions/ddl_gh_ost/services/table_risk.py sql/extensions/ddl_gh_ost/views.py _bak_shape_gate_20261130/"

# 2) scp 3 个文件（md5 双向校验）
python scripts\_deploy.py "<本地>\sql\extensions\ddl_gh_ost\services\instant_add_column.py" "/dbdata/archery_v114_c9236a0/sql/extensions/ddl_gh_ost/services/instant_add_column.py" 172.20.2.110
python scripts\_deploy.py "<本地>\sql\extensions\ddl_gh_ost\services\table_risk.py" "/dbdata/archery_v114_c9236a0/sql/extensions/ddl_gh_ost/services/table_risk.py" 172.20.2.110
python scripts\_deploy.py "<本地>\sql\extensions\ddl_gh_ost\views.py" "/dbdata/archery_v114_c9236a0/sql/extensions/ddl_gh_ost/views.py" 172.20.2.110

# 3) 属主 + 权限 + 重启（两个服务必须同时重启）
python scripts\_ssh.py 110 "cd /dbdata/archery_v114_c9236a0 && chown archery:archery sql/extensions/ddl_gh_ost/services/instant_add_column.py sql/extensions/ddl_gh_ost/services/table_risk.py sql/extensions/ddl_gh_ost/views.py && chmod 664 sql/extensions/ddl_gh_ost/services/instant_add_column.py sql/extensions/ddl_gh_ost/services/table_risk.py sql/extensions/ddl_gh_ost/views.py && systemctl restart archery-v114-gunicorn && systemctl restart archery-v114-qcluster && sleep 15 && systemctl is-active archery-v114-gunicorn archery-v114-qcluster"

# 4) 复验：生产上跑形态门对照（纯文本函数, 不连库, 不写数据）
python scripts\_probe_run.py 110 scripts\_probe_shape_gate.py 300
```

### 6.2 回滚命令

```bash
python scripts\_ssh.py 110 "cd /dbdata/archery_v114_c9236a0 && cp _bak_shape_gate_20261130/instant_add_column.py sql/extensions/ddl_gh_ost/services/instant_add_column.py && cp _bak_shape_gate_20261130/table_risk.py sql/extensions/ddl_gh_ost/services/table_risk.py && cp _bak_shape_gate_20261130/views.py sql/extensions/ddl_gh_ost/views.py && chown archery:archery sql/extensions/ddl_gh_ost/services/instant_add_column.py sql/extensions/ddl_gh_ost/services/table_risk.py sql/extensions/ddl_gh_ost/views.py && chmod 664 sql/extensions/ddl_gh_ost/services/instant_add_column.py sql/extensions/ddl_gh_ost/services/table_risk.py sql/extensions/ddl_gh_ost/views.py && systemctl restart archery-v114-gunicorn && systemctl restart archery-v114-qcluster && sleep 15 && systemctl is-active archery-v114-gunicorn archery-v114-qcluster"
```

### 6.3 发布后风险点

1. **大表 ADD COLUMN 从 gh-ost 改走原生 INSTANT** —— 这是本次修复的目的，也是行为变化最大的一点。
   执行时 MySQL 会按 `ALGORITHM=INSTANT` 跑（形态门判定 → `route_reason=instant` → 自动追加），
   不满足条件会当场报 1845/1846，不会静默锁表。
2. **统计陈旧的大表会被保守判成 gh-ost**（缺陷 5 修法）—— 会出现"明明是末尾加列却要建影子表"，
   属于**安全方向**的误报，可接受。
3. **门 3 补齐后分区表 / 压缩表不再误判 INSTANT** —— 会多走 gh-ost，属于安全方向。
4. 门 3 的 60 秒 TTL 缓存只影响性能，不影响判定方向。

### 6.4 实际上线记录

| 项 | 值 |
|---|---|
| 发布时刻 | 2026-11-30 **17:08:59** ~ **17:09:19**（CST） |
| 代码目录 | `/dbdata/archery_v114_c9236a0` |
| 回滚锚点 | `_bak_shape_gate_20261130/`（3 个文件，备份 md5 与上线前线上文件逐字节一致） |
| 重启服务 | `archery-v114-gunicorn` + `archery-v114-qcluster`（**两个必须同时**），重启后双 active |
| 文件属主/权限 | `archery:archery` 664 ✔ |

**上线后 md5（与本地一致）**：

| 文件 | md5 |
|---|---|
| `sql/extensions/ddl_gh_ost/services/instant_add_column.py` | `9cab4a07c866f39d7d1b2751f7d915b8` |
| `sql/extensions/ddl_gh_ost/services/table_risk.py` | `d6d9446ec7900c74cb87bfec1076fa40` |
| `sql/extensions/ddl_gh_ost/views.py` | `637939c6aa2ba5bb0be5e0ec580fe07e` |

### 6.5 生产复验：用真实工单数据跑判定（只读）

拿生产工单 **#5156** 的 6 条语句 + 生产真实实例「物流-好慧运-变更」（MySQL **8.0.43**）
跑 `evaluate_ddl_risk`，**6 条全部判为走原生 INSTANT**：

| 表 | 列数 | 表大小 | 修复前 | 修复后 |
|---|---|---|---|---|
| `waybill_info` | 4 | 85.2MB | gh-ost（进队列） | **原生 INSTANT** |
| `waybill_pay` | 2 | 44.1MB | 原生(inplace 误标) | **原生 INSTANT** |
| `order_info` | 3 | 8.4MB | 原生(inplace 误标) | **原生 INSTANT** |
| `import_data` | 5 | 28.6MB | 原生(inplace 误标) | **原生 INSTANT** |
| `team_car_queue` | 2 | 0.0MB | 原生(inplace 误标) | **原生 INSTANT** |
| `waybill_pay_record` | 2 | 5.9MB | 原生(inplace 误标) | **原生 INSTANT** |

`all_native=true` / `all_instant=true`，门 3 全部通过。
⇒ 这条工单**如果现在重新提交**，会直接出现在「立即执行」按钮下，不会再进 gh-ost 队列。

### 6.6 零副作用证明（部署前后快照逐字段一致）

| 指标 | 部署前（17:07） | 部署后（17:09） |
|---|---|---|
| SqlWorkflow 总数 | 5151 | 5151 |
| DdlGhostTask 总数 | 70 | 70 |
| queued / active task | 0 / 0 | 0 / 0 |
| DdlSyncHistory | 100 | 100 |
| DdlSyncAuditLog | 39 | 39 |
| 最新工单 | id=5159 @ 16:22:00 | id=5159 @ 16:22:00 |
| 最新 ghost task | id=73 @ 16:17:48 success | id=73 @ 16:17:48 success |
| 工单 #5156 | workflow_finish，5 条原生全 success | workflow_finish，5 条原生全 success |

- 部署后 gunicorn journal（17:08:59 起）**无 error / traceback / exception**
- `/tmp` **无残留**
- 回滚锚点 `_bak_shape_gate_20261130/` 保留

---

## 7. 踩坑

1. **`re.search(",")` 不能用来判断「多子句」** —— 逗号可能出现在类型定义内部（`decimal(15,2)`）、
   COMMENT 文本里、或多个合法 ADD COLUMN 之间。必须用顶层逗号切分。
2. **「一条 ALTER 只能加一列」不是 MySQL 的限制** —— DBA-bug-47 把这个当成了形态门前提，
   但 8.0.12+ 支持一条语句加多个末尾列（受 `innodb_instant_add_cols` 默认 64 约束）。
   设计前提比产品口径更窄 ⇒ 业务最常见的写法全部走错分支。
3. **注释里写「注释与实现不符」是要紧的信号** —— `views.py` 声称 `evaluate_ddl_risk` 包含三重门，
   实际门 3 根本没接上，`can_use_instant_add_column` 零调用。注释不能替代断言。
4. **裸 `search` 关键字表会被 COMMENT 误伤** —— 扫关键字前必须先剥字符串字面量。
5. **修好风险等级后，`ALGORITHM=INSTANT` 兜底会跟着自动生效** —— 判定和兜底是绑在
   `route_reason` 上的，修判定即修兜底，不用改执行层。
