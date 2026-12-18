# 碎片回收完成后碎片率不更新 —— I_S 的 24 小时缓存 + MySQL 8.0 的 persistent stats 两层都没打通

> 日期：2026-12-17
> 类型：fix（用户当场反馈的问题）
> 影响模块：`sql/extensions/ddl_gh_ost/views.py`（`rebuild_list`）、`sql/extensions/ddl_gh_ost/services/rebuild.py`（新增 `refresh_stats_after_rebuild`）、`sql/extensions/ddl_gh_ost/services/poller.py`（终态收尾）、`archery/settings.py`（新增开关）
> 关联：`docs/changelogs/2026-12-17_gh-ost-rebuild-select-pagination-sort.md`（分页+排序）、`docs/changelogs/2026-12-17_gh-ost-rebuild-list-tablespace-compat.md`、`docs/changelogs/2026-12-17_gh-ost-rebuild-list-unsigned-underflow-1690.md`（同一天同一批发布）

---

## 1. 症状

用户在 110 prod 上选中多个表执行碎片回收，**回收全部成功**，但**重新拉取列表后碎片率一点没变**，
看起来像"白干了一场"。

排查结论先放前面：**回收本身是真成功的**（`ext_ddl_ghost_task` 里 12 条 rebuild 任务全 success，
`Create_time` 就是 cut-over 那一刻），**是列表读到的数字没跟上**。

## 2. 根因：两层缓存，第二层是主角

碎片率的算法是 `free = ibd_file_size − DATA_LENGTH − INDEX_LENGTH`，其中：

| 量 | 来源 | 是不是"实时" |
|---|---|---|
| `ibd_file_size` | `INFORMATION_SCHEMA.INNODB_TABLESPACES.FILE_SIZE` | **是**（磁盘实际文件大小） |
| `DATA_LENGTH` / `INDEX_LENGTH` | `INFORMATION_SCHEMA.TABLES` | **不是**（统计信息） |

统计信息这一侧有**两层**缓存，两层都不通，列表就永远显示回收前的数字：

### 第 1 层：`INFORMATION_SCHEMA` 自己的 24 小时缓存

`information_schema_stats_expiry` 默认 **86400 秒（24 小时）**：

```
110 prod instance 5 (172.20.2.9:6446, MySQL 8.0.22):
  @@information_schema_stats_expiry = 86400
```

不设这个变量，列表读的是 24 小时内第一次读到的统计值，之后怎么回收都不变。

### 第 2 层：MySQL 8.0 的 **persistent stats** 不一定跟着换名刷新

MySQL 8.0 的 I_S 统计取自 **persistent stats**（`mysql.innodb_table_stats`），
而 gh-ost 的 cut-over 是**原子换名**：

```
RENAME TABLE `t` TO `_t_del`, `_t_gho` TO `t`;
```

换名后：

- 新表对象继承的是**影子表 `_t_gho` 的统计**；
- 影子表是 gh-ost 建出来瞬间的空表 ⇒ `DATA_LENGTH ≈ 16KB`；
- **碎片回收不改行数** ⇒ InnoDB auto-recalc（触发条件是行数变化 > 10%）**不会因为回收而触发**；
  ⇒ 统计可能一直是旧值。

于是列表算出 `free = 9MB(新 ibd) − 16KB(旧统计) ≈ 9MB` ⇒ **碎片率 ≈ 99.8%**，虚高。

> **这一层在 prod 那批大表上没显形**（大表 + gh-ost 复制跑几分钟 ⇒ 复制过程中影子表被反复打开，
> auto-recalc 触发过，统计已是刷新过的值；12-18 补刷 38 张表实测 27 张逐位未变印证了这点）。
> 它在**小表 / 快复制**场景下确定显形（134 dev 端到端实测：列表 99.8% vs 真值 83.2%）。
> ⇒ 第 1 层治"读到旧值"，第 2 层治"读到不完整的值"，**两层都要补**。

> 注：5.7 上这条路走的是"活数据重算"，所以 5.7 表现好、8.0 表现差。
> **prod 的回收目标 instance 5 打的是 MySQL 8.0.22**（实测确认），不是 5.7。

## 3. 修法：两层各打一层

### 第 1 层：列表读的时候绕过 I_S 的 24 小时缓存

`views.rebuild_list` 连上目标库后立刻：

```python
try:
    with conn.cursor() as _stat_cur:
        _stat_cur.execute("SET SESSION information_schema_stats_expiry = 0")
except Exception:  # 5.7 没这个变量也能忽略（5.7 有, 但行为不变）
    pass
```

- `= 0` = 每次都重新取统计，不吃 24 小时缓存；
- **会话级**变量，只影响本连接，**不改服务器配置**；
- 5.7 也能执行（5.7 有这个变量），行为不受影响。

### 第 2 层：回收成功后主动刷新这张表的统计

新增 `services/rebuild.py::refresh_stats_after_rebuild(task, instance)`，
在 poller 的**终态收尾**里调用（`poller._finalize_task`，仅 `task_type == "rebuild"` 且 `success`）：

```sql
ANALYZE TABLE `db`.`tbl`
```

- 位置放在**钉钉通知之后、队列推进之前**：
  - 通知不受 ANALYZE 耗时影响（大表 ANALYZE 可能几分钟）；
  - 队列推进在 ANALYZE 之后 ⇒ 下一个任务的 cut-over 不会撞上 ANALYZE 持有的 MDL。
- **失败不影响任务终态**：回收已经成功，统计刷新失败只写进 `task.progress_message`，
  不把 success 改成 failed。
- 开关：`CUSTOM_GH_OST_REBUILD_ANALYZE_AFTER`（默认开，环境变量可关）。

## 4. 验证（134 dev 端到端真跑）

探针：`scripts/_probe_134_e2e_rebuild_frag_stats.py`
（造碎片表 → 用**产品自己的** gh-ost 命令行真跑回收 → 走**产品的** `rebuild_list` 视图读碎片率
→ 调用**产品的** `refresh_stats_after_rebuild` → 再读）

| 阶段 | `.ibd` | 实时口径 `DATA_LENGTH` | **列表显示碎片率** |
|---|---|---|---|
| 回收前 | 11534336 | 3686400 | 68.0% |
| 回收完成、**未刷新统计** | 9437184 | **16384** | **99.8%（虚高）** |
| 调用 `refresh_stats_after_rebuild` 之后 | 9437184 | 1589248 | **83.2%** ✅ |

- gh-ost 真跑：`rc=0`，`Copy: 50000/50000 100.0%`；
- **数据无损**：回收前后真实行数都是 50000；
- **回收确实压实**：`.ibd` 11534336 → 9437184（**收缩 18.2%**）；
- 刷新后列表值与实时口径**逐位一致**（83.2% vs 83.2%），刷新前后确实变了（99.8% → 83.2%）；
- ANALYZE 耗时：小表 **0.026s**；
- 演练临时表（含 `_gho` / `_del` 残留）**已清理干净，0 残留**。

### 4.1 机理复现（134 dev，MySQL 8.0.22，gh-ost 同款换名拓扑）

探针：`scripts/_probe_134_stats_expiry_rename.py` —— 复刻 gh-ost 的
`CREATE TABLE ... LIKE` + 灌数据 + `RENAME TABLE` cut-over：

| 读法 | `DATA_LENGTH` | 说明 |
|---|---|---|
| 默认读（expiry=86400，吃 I_S 缓存） | 16384 | 换名前的旧值 |
| 实时读（expiry=0） | 114688 | 影子表的统计（建表时的早期状态） |
| 实时读（expiry=0，影子表 ANALYZE 过） | 11026432 | 完整真值 |

⇒ 证实"实时读"只解决第 1 层；第 2 层必须靠 `ANALYZE TABLE`。

### 4.2 prod 侧现状核对（只读）

- 110 prod instance 5 = **MySQL 8.0.22**，`stats_expiry=86400`，
  `innodb_stats_auto_recalc=1`、`innodb_stats_persistent=1`；
- prod 上 12-17 16:38 那批回收的表，`Create_time` 全部 = cut-over 时刻 ⇒ **回收确实换过表**。

> **订正（12-18 补刷后）**：本节初稿写的是"prod 那批表的 persistent stats 仍是回收前那一版，
> 所以 prod 显示的碎片率不是真值" —— **这个结论错了**。
> 12-18 对这 38 张表逐张跑 ANALYZE 补刷后：**27 张碎片率逐位未变，11 张只微调 0.2~5.5 个百分点**
> （见 §7.2）⇒ **prod 那批表的统计本来就是准的**。
>
> 差别在哪：dev 演练用的是 5 万行小表、gh-ost 复制只用 1 秒 ⇒ 影子表的统计在换名前还是空表状态；
> prod 是 10 万~140 万行的大表、gh-ost 复制跑了几分钟 ⇒ **复制过程中影子表被反复打开/关闭，
> auto-recalc 触发过**，影子表统计已经是刷新过的值 ⇒ 换名后新表继承到的是准值。
>
> ⇒ 真正让用户"碎片率不更新"的是**第 1 层**（I_S 的 24 小时缓存，回收完成 28 分钟后列表仍读旧值）；
> **第 2 层是隐患而非 prod 那批表的主因**（小表 / 快复制场景下确定显形，dev 已复现）。
> 两层都补上是对的 —— 第 1 层治"读到旧值"，第 2 层治"读到不完整的值"。

### 4.3 dev 回归

- 全量 `pytest --reuse-db`：见 §6；
- 134 dev 已部署本次改动（`rebuild.py` / `poller.py` / `settings.py` / `views.py`），
  两个服务 `active`。

## 5. 影响面与边界

- 只在 `task_type == "rebuild"`（碎片回收）成功后跑 ANALYZE；
  **gh-ost DDL 工单（task_type=ghost）不跑**（本次不扩大范围）；
- ANALYZE 只作用于 **DBA 明确勾选回收的那张表**，不碰其他表、不碰业务数据；
  `ANALYZE TABLE` 不删数据、不改数据，只重算统计；
- 列表侧改动只加一条会话级 `SET`，**不改服务器任何配置**；
- 新增开关 `CUSTOM_GH_OST_REBUILD_ANALYZE_AFTER` 默认开，可用环境变量关掉。

## 6. 回归结果

- `tests/` 全量：`pytest --reuse-db` → **660 passed / 7 failed / 2 skipped**，
  与基线逐项一致（7 failed 是钉钉 OA 线既有夹具 FK 1452，与本次无关）。

## 7. 部署状态

| 环境 | 第 1 层（`views.py` stats_expiry） | 第 2 层（`ANALYZE` 自动刷新） |
|---|---|---|
| 134 dev | ✅ 已部署 | ✅ 已部署 |
| 110 prod | ✅ 已部署（12-17 20:02:30 重启生效） | ✅ **已部署（12-18 11:40，产品负责人当轮授权）** |

### 7.1 110 prod 发布记录（第 2 层）

- 发布前：prod `settings.py` 与仓库发布前版本**字节级完全一致**（行级 + 字节级双向核对，
  确认没有 prod 侧私改会被覆盖）；
- 备份锚点：`_bak_stats_cache_20261218/`（`rebuild.py` / `poller.py` / `settings.py` 三份原件）；
- 传输：`rebuild.py` / `poller.py` / `settings.py` 三个文件 scp + **md5 双向校验全 MATCH**
  （`views.py` 第 1 层早已在 prod 上，md5 `c87c74cf…` 与仓库一致，无需重传）；
- 重启：`archery-v114-gunicorn` + `archery-v114-qcluster` → 两个服务 `active`；
- 发布后验证（探针 `scripts/_probe_110_stats_cache_release_check.py`，只读）**6 项全过**：
  新函数可导入可调用、开关 `CUSTOM_GH_OST_REBUILD_ANALYZE_AFTER=True`、
  `_finalize_task` 里确实调用且条件限定 rebuild+success、队列推进顺序未被打乱、
  `rebuild_list` 真实路径 HTTP 200（instance 5，200 张）、
  视图连接后确实把 `stats_expiry` 置 0；
- prod 只读发布预检（`scripts/_probe_110_rebuild_sort_preflight.py`）**25 项全过**；
- 重启后 journal：qcluster **0 错误**；gunicorn 只有两类无关噪音 ——
  ①业务工单里 SQL 引用了不存在的列（`Unknown column 'dynamicacc_id'`，WARNING 级，非本次引入），
  ②restart 时 gunicorn 对 worker 的 SIGTERM 记录。

> prod 目前两层都已上线：列表不再吃 24 小时缓存，且回收成功后会自动刷新 persistent stats。

### 7.2 110 prod 补刷记录（12-18 12:3x，产品负责人授权）

12-17 那批**已经回收过**的表是在第 2 层上线**之前**回收的，persistent stats 不一定是最新的，
所以用产品自己的 `refresh_stats_after_rebuild()` 逐张补了一次 ANALYZE。

- 范围：`DdlGhostTask` 里 `task_type=rebuild` 且 `status=success` 且 `finished_at >= 2026-12-17`
  的 **38 张表**（全在 instance 5，`.ibd` 合计 2397.5 MB）；
- 结果：**38 张全部成功，0 失败**；`.ibd` 文件大小**逐张未变**（ANALYZE 不动文件）；
- 耗时：**38 张合计约 2.5 秒**（单张 0.0~0.3s）——
  InnoDB 的 `ANALYZE TABLE` 是**采样统计**（`innodb_stats_persistent_sample_pages`），
  不是全表扫描，成本比预估低两个数量级；
- 碎片率变化：**27 张逐位未变，11 张微调 0.2~5.5 个百分点**：

| task | 表 | 补刷前 | 补刷后 |
|---|---|---|---|
| #147 | `hly_accesscard.accesscard_vehicle_review_vehiclepic` | 8.2% | **2.7%** |
| #158 | `hly_accesscard.vehicle_risk_hit` | 60.6% | **53.5%** |
| #135 | `hly_base_info.baseinfo_fileupload_md5id` | 12.9% | 10.4% |
| #136 | `hly_accesscard.accesscard_cancelcardapply` | 12.3% | 11.2% |
| #140 | `hly_usercenter.credit_score_attribute_record_billinfo` | 14.4% | 13.0% |
| #146 | `hly_accesscard.accesscard_cardsubsidiary` | 16.2% | 13.1% |
| #131 | `nacos_k8s.his_config_info` | 82.6% | 84.0% |
| #143 | `hly_crontab.monitor_xxl_job_log` | 66.1% | 66.6% |
| #151 | `hly_accesscard.accesscard_cancelaccountapply_progress` | 88.7% | 88.5% |
| #152 | `hly_accesscard.risk_hit_vehicle` | 73.2% | 72.9% |
| #165 | `hly_accesscard.vehicle_transport_type` | 44.6% | 44.5% |

- 这批结果**订正了本 changelog §4.2 初稿的结论**（prod 那批表的统计本来就是准的，详见 §4.2 的订正框）；
- 只重算统计：**不删数据、不改数据、不删表、不动 `.ibd`**。

产品级复核（探针 `scripts/_probe_110_list_after_backfill.py`，只读）：

| 检查 | 结果 |
|---|---|
| 视图同口径逐张算（`expiry=0`，`free = max(0, ibd−D−I)`） | **11/11 与补刷后真值一致** |
| 列表返回体直接比对（`sort_by=pct`，能在 TOP200 里的那 2 张） | **2/2 一致**（`nacos_k8s.his_config_info` 84.0%、`accesscard_cancelaccountapply_progress` 88.5%） |
| 其余 9 张 | 碎片率不高，进不了前 200 属正常（列表页只返回 TOP200） |

探针：`scripts/_probe_110_analyze_rebuilt_tables.py`（只做 ANALYZE + SELECT）

## 8. 教训

1. **"回收成功" ≠ "回收后的数字能看到"**：
   I_S 统计和文件大小**不同源**，换名重建表之后统计不会自动跟上。
   做"物理重写类"操作的产品，必须主动把统计刷新纳入流程，否则页面在骗人。
2. **同一个症状可能有两层根因**：
   `information_schema_stats_expiry`（I_S 缓存）和 persistent stats（InnoDB 统计）
   都在"缓存"，只修一层只会把"陈旧的错值"换成"新鲜的错值"——
   修前 dev 上 99.8%，修后（只修第 1 层）仍可能虚高。
3. **auto-recalc 靠不住**：
   它的触发条件是行数变化 > 10%，而**碎片回收恰恰不改行数**，所以它永远不会帮我们刷新统计。
4. **验证要在真环境跑真流程**：
   dev 上合成一个"换名"就能确定性复现第 2 层（`scripts/_probe_134_stats_expiry_rename.py`），
   但**只有真跑一次 gh-ost 才能看出列表最终显示的是 99.8% 还是 83.2%**。
