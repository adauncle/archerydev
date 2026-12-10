# 大表告警显示的阈值与实际判定口径不一致（页面自相矛盾）

> 日期：2026-12-10
> 类型：bugfix（UI 口径 / 提示误导）
> 影响模块：`sql/extensions/ddl_gh_ost/services/table_risk.py`、`sql/extensions/ddl_gh_ost/services/column_diff.py`、`sql/templates/detail.html`、`sql/templates/sqlsubmit.html`、`sql/views.py`
> 关联：`docs/changelogs/2026-10-21_dba-bug-48-risk-tiered-threshold.md`（分档阈值拍板）、`docs/changelogs/2026-10-28_dba-bug-52-create-index-false-big-table-alert.md`

---

## 1. 症状

生产工单 **#5226「新产线代理结算需求上线」**（提交人 dhy，库 `hly_etc_agency`）详情页出现两条红色告警：

```
⚠️ 检测到 agency_commission_detail_new 是大表 DDL
行数 85674 / 数据大小 34.6 MB（阈值: 100000 行 或 100 MB）
```

```
⚠️ 检测到 2 张大表 DDL (共 多条 ALTER)
  agency_commission_detail_new  行数 85674 / 大小 34.6 MB
  agency_reward_detail_new      行数 75750 / 大小 36.6 MB
```

**用户提问：表没有达到大表阈值，为什么还提示是大表？**

因为页面上写的两个阈值（100000 行 / 100 MB）**都没达到** —— 85674 < 100000，34.6 < 100。
页面自己打自己的脸，用户没法判断到底按什么标准判的。

---

## 2. 根因

### 2.1 判定本身是对的

工单 #5226 的第 3 条 ALTER：

```sql
ALTER TABLE `hly_etc_agency`.`agency_commission_detail_new`
  ADD COLUMN `withdrawable_amount` DECIMAL(16,2) NOT NULL DEFAULT 0.00 COMMENT '可提现金额',
  MODIFY COLUMN `settle_status` tinyint NOT NULL DEFAULT 0 COMMENT '结算状态：...',
  ADD COLUMN `settle_rule` tinyint NULL DEFAULT 0 COMMENT '结算规则：...',
  ADD COLUMN commission_type INT NOT NULL DEFAULT 0 COMMENT '...',
  ADD COLUMN tier_rule_id BIGINT NULL DEFAULT NULL COMMENT '...',
  ADD COLUMN assess_rule_id BIGINT NULL DEFAULT NULL COMMENT '...';
```

生产实测（只读探查 `scripts/_probe_wf5226_bigtable.py`）：

| 步骤 | 结果 |
|---|---|
| `classify_alter_operation` | **copy**（含 `MODIFY COLUMN`） |
| `evaluate_ddl_risk` | `use_ghost=true`，`threshold_source=copy`，`threshold_mb=30` |
| 判定依据 | **COPY 类操作，34.6MB ≥ 30MB → 走 gh-ost** |

MySQL 对一条 ALTER 里的所有子句用**同一个算法**（取最严格的那个）：
有 `MODIFY COLUMN` ⇒ 整条 ALTER 走 **ALGORITHM=COPY**，**重建整表并锁写**。
34.6MB 的表走原生会阻塞业务写入 ⇒ **判大表、推 gh-ost 是正确的**。

### 2.2 错的是「显示的阈值」

`sql/extensions/ddl_gh_ost/services/table_risk.py::build_big_table_alert`：

```python
return {
    "table_name": table_name,
    "rows": decision.get("rows") or 0,
    "size_mb": decision.get("size_mb") or 0.0,
    "row_threshold": _setting_int("CUSTOM_BIG_TABLE_ROW_THRESHOLD",
                                  DEFAULT_ROW_THRESHOLD),      # ← 100000 行
    "size_threshold_mb": _setting_int("CUSTOM_BIG_TABLE_SIZE_THRESHOLD_MB",
                                      DEFAULT_SIZE_THRESHOLD_MB),  # ← 100 MB
    ...
}
```

这两个字段取的是 **DBA-bug-48 之前的旧全局阈值**（行数 + 字节双阈值），
而 `evaluate_ddl_risk` 实际用的是 **2026-10-21 拍板的风险分档阈值**：

| 风险等级 | 阈值 | 说明 |
|---|---|---|
| COPY（MODIFY/CHANGE） | **30 MB** | 重建整表 + 锁写，最危险 |
| INPLACE（ADD/DROP INDEX、加列带 AFTER） | **50 MB** | 不锁 DML，耗时随字节增长 |
| INSTANT（8.0.12+ 纯末尾加列） | 无视大小 | 秒级原生 |
| legacy（`byte_based_enabled()`=False 时回退） | 100000 行 / 100 MB | 旧口径 |

⇒ **判定用 copy 的 30MB，页面显示 legacy 的 100MB/10万行** ⇒ 自相矛盾。

### 2.3 三处模板都在显示这组错阈值

| 位置 | 场景 |
|---|---|
| `sql/templates/detail.html:625` | 工单详情页单张大表告警（用户截图那个） |
| `sql/templates/sqlsubmit.html:838` | 提交页「字段 diff」弹窗里的大表告警 |
| `sql/templates/sqlsubmit.html:863` | 提交页主 banner 的大表告警 |

### 2.4 顺带：多表告警块的「共 多条 ALTER」

`detail.html:684` 写的是 `{{ alter_count|default:"多" }}`，但 `alter_count`
**从来没进过 detail 视图的 context** ⇒ 永远显示「共 多条 ALTER」（用户截图可见）。

---

## 3. 修法

### 改动 1：告警字典带「实际生效的判定口径」（`table_risk.py`）

- 新增 `threshold_desc`：**人话**描述实际生效的阈值口径，页面直接显示它
  - copy → `COPY 类操作（会重建整表并锁写），阈值 30 MB；本表 34.6 MB ≥ 30 MB`
  - inplace → `INPLACE 类操作（不锁 DML，耗时随表大小增长），阈值 50 MB；本表 x MB ≥ 50 MB`
  - instant → `INSTANT 类操作（8.0.12+ 纯末尾加列，秒级原生，无视表大小）`
  - legacy → `旧阈值口径：100000 行 或 100 MB；本表 x 行 / y MB`
  - degraded（查不到版本/表信息）→ `无法预判（查不到表信息或 MySQL 版本），按保守走 gh-ost`
- `row_threshold` / `size_threshold_mb` 改为**实际生效**的值：
  legacy → 100000 / 100；copy → 0 / 30；inplace → 0 / 50；instant → 0 / 0
  （旧字段不再有「显示错数字」的可能；页面改用 `threshold_desc`，不再拼数字）

### 改动 2：三处模板改显示 `threshold_desc`

`detail.html` / `sqlsubmit.html` ×2 的「（阈值: X 行 或 Y MB）」统一改成
「（判定依据: {{ ... }}）」；`sqlsubmit.html` 的 JS 侧保留老字段兜底
（`bta.threshold_desc || '阈值: ...'`，防老 dict / 缓存）。

### 改动 3：多表告警块每行也带判定依据

`big_tables` 里每一项都带上自己的 `threshold_desc`（不同表可能一条 COPY 一条 INPLACE）。

### 改动 4：`column_diff.py` 的 fallback 分支补 `threshold_desc`

`table_risk` 不可用时的老阈值 fallback 也要有同样的口径描述，否则模板会显示空。

### 改动 5：`alter_count` 进 context

`sql/views.py` 把扫到的 ALTER 条数传进 context，`detail.html:684` 的
「共 多条 ALTER」变成真实条数。

### 不改动的部分

- **判定逻辑完全不动** —— COPY 30MB / INPLACE 50MB / INSTANT 无视大小，
  这是 2026-10-21 拍板的口径，**大表防呆继续有效**
- `evaluate_ddl_risk` / `classify_alter_operation` 不动
- 提交页「检测到大表自动勾 gh-ost」行为不动
- Doris 跨库同步路线不受影响

---

## 4. 验证

> 环境：134 dev（`172.20.2.134`，`/opt/archery/prod`，端口 9003）—— 唯一真跑场地。

### 4.1 单测 —— 13/13 通过

新增 `tests/test_ddl_bigtable_threshold_display.py`（13 项）：

| 组 | 覆盖点 |
|---|---|
| A | COPY 类告警阈值 = 30（不是旧的 100）、行数阈值 = 0；INPLACE 类 = 50；legacy 口径 = 100000 行 / 100 MB；degraded → 「无法预判」 |
| B | ★ 回归护栏：告警显示的阈值 **逐字等于** `evaluate_ddl_risk` 实际用的阈值（逐口径比对）；非 legacy 口径不再出现旧的全局默认 100MB |
| C | 详情页：显示「判定依据: ...实际阈值」、不出现「阈值: 100000 行 或 100 MB」；多表块每行带自己的依据；`alter_count` 是真实条数 |

```bash
python scripts/_pytest134.py "tests/test_ddl_bigtable_threshold_display.py" --reuse-db
# 13 passed in 4.35s
```

### 4.2 134 dev 端到端 —— 23/23 通过（A/B 对照）

脚本 `scripts/_e2e_bigtable_threshold_134.py`：真造两张表（**35.6 MB** 只命中 COPY 30MB、
**59.6 MB** 命中 INPLACE 50MB，`ANALYZE TABLE` 刷新统计）+ 真实例 + 真模板渲染。

**改动后：23/23 通过**

| 断言 | 结果 |
|---|---|
| E1a MODIFY 类判 COPY 并产告警 | ✅ |
| E1b~E1c ★ COPY 类告警阈值 = 30MB / 行数阈值 = 0 | ✅ |
| E1d~E1e ★ 口径描述含「COPY 类操作」「阈值 30 MB」「本表 35.6 MB」，且**不出现**旧的 100MB / 100000 行 | ✅ |
| E2 INPLACE 类在 35.6MB 表上**不告警**（< 50MB） | ✅ |
| E3a~E3c INPLACE 类在 59.6MB 表上告警，阈值 = 50MB | ✅ |
| E4a~E4e ★ 详情页出现「判定依据:」，**不出现**「阈值: 100000 行 或 100 MB」，显示 30MB / 50MB / 实测大小 | ✅ |
| E5a~E5c ★ 多表块显示「共 2 条 ALTER」（不再是「共 多条 ALTER」），`alter_count` = 2 | ✅ |
| E6a~E6c ★ 提交页 `column_diff` 端点返回的 `big_table_alert` 也带 `threshold_desc`，阈值 = 30 | ✅ |
| E7 清理干净（工单归零 + 两张测试表已删） | ✅ |

**改动前（A/B 对照）：3/5 后 fatal —— 矛盾数字被复现**

把 134 dev 的 5 个文件换回改动前版本（md5 校验：`table_risk.py` = `d6d9446e…`、
`detail.html` = `cbbb69d3…`、`sql/views.py` = `b4cbe499…`），跑**同一套**脚本：

| 断言 | 改动前 | 现象 |
|---|---|---|
| E1a 判定判 COPY 并产告警 | ✅ | **判定完全没变**（两版都判大表） |
| E1b 字节阈值 = 30 | ❌ | 实际返回 **100** —— 就是页面上那个不参与判定的旧阈值 |
| E1c 行数阈值 = 0 | ❌ | 实际返回 **100000** |
| E1d 口径描述 | 💥 fatal | 改动前根本没有 `threshold_desc` 字段 |

⇒ 改动前 **3/5**（脚本因缺字段中断），改动后 **23/23**。
⇒ **判定一行没动，改的只有「告诉用户按什么标准判」**。

### 4.3 全仓回归 —— 零回归

```bash
python scripts/_pytest134.py "tests/" --deselect tests/test_sql_inspect_tasks.py --reuse-db
```

- 改动前基线：**734 passed / 7 failed**（741 项）
- 改动后：**747 passed / 7 failed**（754 项）= 基线 741 + 新增单测 13
- 7 个 failed 与改动前**逐条一致**，全部是钉钉 OA 线既有夹具 bug
  （`ext_group_dingtalk_auditor` 外键 1452），与本次改动无关

⇒ **零回归**。

---

## 5. 上线记录

### 5.1 134 dev（已完成）

| 项 | 值 |
|---|---|
| 部署路径 | `/opt/archery/prod` |
| 备份锚点 | `/opt/archery/prod/_bak_bigtable_threshold_20261210/`（改动前 5 个文件） |
| 覆盖文件 | `sql/extensions/ddl_gh_ost/services/table_risk.py`、`.../column_diff.py`、`sql/templates/detail.html`、`sql/templates/sqlsubmit.html`、`sql/views.py` |
| md5（部署后） | `20758a290fda38dc3ddc228cd30bd5d5` / `c6df56bec1b697760da30c643df37628` / `ed780b7f293f2e3c680f93de7ce598a2` / `3273242774ee063de9177b64837e03b0` / `c76ead983ae4335107a925d8201087cb` |
| 属主 / 权限 | `archery:archery` 664 |
| 重启 | `archery-prod-gunicorn`（9003）+ `archery-prod-qcluster`，双服务 `active` |

### 5.2 110 prod（已发布，2026-12-10 14:40~14:41）

> 产品负责人当轮明确授权「发布到 110 prod」，并确认 **COPY 类 30MB 阈值不动**（判定口径保持）。

| 项 | 值 |
|---|---|
| 部署路径 | `/dbdata/archery_v114_c9236a0` |
| 备份锚点 | `/dbdata/archery_v114_c9236a0/_bak_bigtable_threshold_20261210/`（`cp -a` 保留原属主/权限/时间戳） |
| 覆盖文件 | `sql/extensions/ddl_gh_ost/services/table_risk.py`、`.../column_diff.py`、`sql/templates/detail.html`、`sql/templates/sqlsubmit.html`、`sql/views.py` |
| 部署前 md5（干净基线） | `d6d9446ec7900c74cb87bfec1076fa40` / `74ed25bf8cfa2191ccb68be5f0e958d3` / `cbbb69d35299fd383646759fe936e306` / `b466d4417a6290417c6ef3ebb363960a` / `b4cbe499cafbd2d72cc9089b02ec0a73` |
| 部署后 md5（双向校验一致） | `20758a290fda38dc3ddc228cd30bd5d5` / `c6df56bec1b697760da30c643df37628` / `ed780b7f293f2e3c680f93de7ce598a2` / `3273242774ee063de9177b64837e03b0` / `c76ead983ae4335107a925d8201087cb` |
| 属主 / 权限 | `archery:archery` 664 |
| 重启 | 14:41:33，`archery-v114-gunicorn`（9123，4 workers）+ `archery-v114-qcluster`，双服务 `active` |

**生产复验 18/18 通过**（脚本 `scripts/_bigtable_threshold_prod_verify.py`）：

- **不写生产数据**：临时工单在事务里造，结束前显式 `transaction.set_rollback(True)`；
  回滚后核对 `workflow_name LIKE 'pdv-bt%'` = 0、`table_name LIKE '%agency_commission_detail_new%'` 的临时 task = 0
- **不删任何库表**；**不改任何真实业务表**（只读 `information_schema` 拿表大小）
- **P1 用生产真实工单 #5226 的真实 SQL + 真实实例**：
  `agency_commission_detail_new` → COPY 类 → 告警阈值 **30**（不是旧的 100）、行数阈值 **0**、
  口径描述 `COPY 类操作（MODIFY/CHANGE 会重建整表并锁写阻塞业务），阈值 30 MB；本表 34.6 MB >= 30 MB`，
  且**不含**旧的「100 MB / 100000 行」
- **P2~P4 页面层**：详情页出现「判定依据:」、**不出现**「阈值: 100000 行 或 100 MB」、
  显示「阈值 30 MB」与「34.6 MB」；多表块显示「共 2 条 ALTER」（不再是「共 多条 ALTER」），
  `alter_count` = 2；提交页 `column_diff` 端点返回的 `big_table_alert` 带 `threshold_desc`、阈值 = 30
- **P5** 回滚后临时数据归零 ⇒ 生产数据零变化

**形态门不回归复验**（只读，`scripts/_shape_gate_prod_verify.py`，真实实例「物流-好慧运-变更」MySQL 8.0.43
+ 真实工单 #5156 的 6 条语句）：**6/6 `all_native=true` / `all_instant=true` / `table_gate=true`**。

**零副作用对账**（部署前后逐字段对比）：

| 项 | 部署前 | 部署后 | 结论 |
|---|---|---|---|
| `SqlWorkflow` 总数 | 5216 | 5216 | ✅ 一致 |
| `DdlGhostTask` 总数 | 74 | 74 | ✅ 一致 |
| ghost 状态分布 | queued 0 / running 0 / cut_over 0 / precheck_failed 1 / success 57 / failed 7 / cancelled 6 | 完全相同 | ✅ 一致 |
| `DdlSyncHistory` | 439 | 439 | ✅ 一致 |
| `DdlSyncAuditLog` | 39 | 39 | ✅ 一致 |
| 最新工单 | id 5228 @14:28:38 | id 5228 @14:28:38 | ✅ 一致 |
| 最新 ghost task | id 80 @12-03 precheck_failed | 同上 | ✅ 一致 |
| wf#5156 `native_alter_results` | 5 条全 success | 5 条全 success | ✅ 一致 |

**部署后日志**：双服务自 14:40 起 **0 条** error / traceback / exception / critical；
`/login/` 200、`/detail/5226/` 302（未登录跳登录，正常）。

**回滚命令**（如需回退）：

```bash
cd /dbdata/archery_v114_c9236a0
cp -a _bak_bigtable_threshold_20261210/sql/extensions/ddl_gh_ost/services/table_risk.py sql/extensions/ddl_gh_ost/services/table_risk.py
cp -a _bak_bigtable_threshold_20261210/sql/extensions/ddl_gh_ost/services/column_diff.py sql/extensions/ddl_gh_ost/services/column_diff.py
cp -a _bak_bigtable_threshold_20261210/sql/templates/detail.html sql/templates/detail.html
cp -a _bak_bigtable_threshold_20261210/sql/templates/sqlsubmit.html sql/templates/sqlsubmit.html
cp -a _bak_bigtable_threshold_20261210/sql/views.py sql/views.py
systemctl restart archery-v114-gunicorn && systemctl restart archery-v114-qcluster
```

### 5.3 附带发现（不在本次修复范围，仅记录）

110 prod 上唯一的 `precheck_failed` task 是 **#80**（2026-12-03 创建，库 `hly_accesscard`，
表 `tb_consumetally_settle_info`），失败原因：**「表是分区表，gh-ost 不支持」**。
对应工单 #5180「#23496 拉卡拉分账需求上线DDL2」已是 `workflow_finish`（业务方已自行走普通路径处理完），
**不构成死锁**。

> 这条印证了 11-30 上线的「precheck_failed 死锁修复」在生产是真实会发生的场景
> （分区表 → gh-ost 预检必失败）。修复后这类工单仍有「立即执行」按钮 + 明确原因提示。

---

## 6. 踩坑

1. **「判定用的数」和「显示用的数」必须同源** —— 判定换成风险分档阈值后，
   显示字段没跟着换，页面就在骗人。⇒ 阈值口径一改，**显示层必须一起改**，
   而且显示要用人话（`threshold_desc`），不要让前端拼数字。
2. **口径类字段别用「全局配置常量」兜底** —— `row_threshold` 写成全局配置，
   在分档阈值下就成了「一个不参与判定的数字」，比没有还糟。
3. **模板里的 `|default:"多"` 是自欺** —— context 里根本没这个 key 时，
   永远走 default，问题被永久掩盖。⇒ 断言要查 context 真的有这个 key。
4. **`manage.py shell` 里 `response.context` 是 None** —— Django test client 的
   `response.context` 依赖 `setup_test_environment()`（pytest 的 `django_test_environment`
   fixture 会自动调），但 `manage.py shell` **不会**。
   ⇒ 跑在 `manage.py shell` 里的验证脚本要手动
   `from django.test.utils import setup_test_environment; setup_test_environment()`，
   否则 `resp.context.get(...)` 直接 `AttributeError: 'NoneType'`。
5. **改「显示口径」时，判定侧的字段也别留旧值** —— 只改模板会让下一个消费
   `row_threshold` 的人继续看到错数字。⇒ 阈值字段本身也改成实际生效的值，
   页面只显示人话描述。
