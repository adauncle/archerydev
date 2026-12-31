# 踩坑速查表

> **核心原则（用户 2026-08-11 固化）**：每个 bug / 踩坑 / 解决方式都要记录。
> 详见 `AGENTS.md` "二次开发硬规则"第 7 条。

## 文档分层

| 层 | 路径 | 写什么 | 什么时候写 |
|----|------|--------|------------|
| 1. Changelog | `docs/changelogs/YYYY-MM-DD_<bug-name>.md` | 修一个 bug 的**完整记录**：症状 / 根因 / 修法 / 验证 / 110 prod 必做 | 修代码前 |
| 2. Agent Memory | `C:\Users\hly\.minimax\agents\mavis\memory\MEMORY.md` | 通用踩坑 / 工具技巧 / 跨项目经验 | 每次踩坑 |
| 3. 项目 AGENTS.md | `AGENTS.md` | 长期规则 / 二次开发硬规范 | 固化原则时 |
| 4. 本速查表 | `docs/troubleshooting.md` | **high-level 索引**——按类别速查 | 每次加新 changelog / memory entry |

**分工**：
- changelog 写"怎么修这个具体 bug"（含代码位置 / commit hash / 验证步骤）
- memory 写"通用经验"（如"PowerShell stderr 误判" 跨项目都用）
- AGENTS.md 写"长期规则"（如"bug 必记" 原则）
- 本速查表做**反向索引**——从"现象"反查"去哪个 changelog / memory 看"

## 按现象速查

### Gh-ost 相关

| 现象 | 看哪里 |
|------|--------|
| gh-ost 启动报 `bind: address already in use` | changelog `2026-08-10_gh-ost-v030-beta-state-sync.md` §"后续修复 zombie socket 自动清理" / memory "gh-ost zombie socket 双层防御" |
| gh-ost 跑完后工单状态没同步（仍待审核） | changelog `2026-08-10_gh-ost-v030-beta-state-sync.md`（修复 2：poller 同步 wf.status）|
| 提交勾 gh-ost 后审批前能点"启用"按钮 | changelog `2026-08-11_gh-ost-approval-gating.md` |
| 详情页 500 / `UnboundLocalError: has_active_ghost_task` | memory "Django 函数内变量前向引用 UnboundLocalError" |
| cut-over 完成后"立即执行"按钮仍可见 | changelog `2026-08-10_gh-ost-v030-beta-state-sync.md` 修复 1 |
| 取消 gh-ost 后 wf.status 仍 workflow_manreviewing | changelog `2026-08-10_gh-ost-v030-beta-state-sync.md` 修复 3（cancel 不动 wf.status）|
| 演练演练工单 200 但页面裸 HTML | changelog `2026-08-10_dev-sync-static-fix.md` / memory "134 dev tarball sync 必须包含 common/static/" |
| DdlGhostTask 缺 instance 字段 | changelog `2026-08-10_gh-ost-v045-alpha-drill.md` bug #1 |
| gh-ost 报 `dial tcp: lookup <群内部名> on ...:53: no such host` | changelog `2026-11-10_dba-bug-54-ghost-proxy-port-to-replica.md` §2 —— **端口决策把 master 入口换成了只读副本**（`@@port` 指向副本，不是配置端口）；DBA-bug 46 的 `--skip-port-validation` 治不了（只放宽端口自检，不改变落点）|
| gh-ost 预检 5 项全 PASS 但起来就秒挂 | 同上 §2.4 —— **预检和执行用的是同一套端口决策**，所以查的也是副本，不是真正要改的库 |
| gh-ost 报 `Error 1290 ... --super-read-only` | 同上 §7.3 —— 落点是只读副本（`@@super_read_only=1`），gh-ost 建不了影子表 |
| MySQL 群实例（proxy/端口转发）上 gh-ost 必挂 | 同上 §7.2 —— 同一 IP 的不同端口背后是不同后端；用 `SELECT @@hostname,@@read_only,@@super_read_only,SHOW REPLICA STATUS` 判落点身份 |
| gh-ost 重试**成功**了，工单状态却还是 `workflow_exception` | changelog `2026-11-10_dba-bug-55-retry-workflow-status-not-synced.md` —— `retry()` 没把工单从 `workflow_exception` 拉回 `workflow_executing`，poller 的状态守卫直接把同步挡掉 |
| task 已 success，详情页/进度页却显示 86% / copying | changelog `2026-11-10_dba-bug-56-ghost-success-progress-snapshot-stale.md` —— `_finalize_task()` 只写 status/finished_at，从不刷新 `progress_*`，页面显示的是最后一次心跳的快照 |
| 任务列表显示 100%、点进详情显示 86% | 同上 —— `task_list.html` 有 success 特判，`progress.html` / `detail.html` 没有；已在数据层修 |
| 预检报「目标实例落点是只读副本」，但那台明明是可写的主库/写入节点 | changelog `2026-11-10_dba-bug-57-writable-node-misjudged-as-replica.md` —— **「配了复制关系」不等于「落点是副本」**；判据只看 `@@read_only`/`@@super_read_only`，残留复制配置（线程全 No）已放行 |
| 碎片回收选表页点表头排序后，页面顺序和表头箭头方向对不上 | changelog `2026-12-17_gh-ost-rebuild-select-pagination-sort.md` §2.2 —— **排序键与展示列不是同一个数**（SQL 排的是 `t.DATA_FREE`，展示列是 `ibd_size` 推出来的真实 free，实测两种排序的 TOP200 只重合 163/200）|
| prod 上碎片回收选表页拉表报 `Unknown table 'innodb_tablespaces' in information_schema` | changelog `2026-12-17_gh-ost-rebuild-list-tablespace-compat.md` —— **不同 MySQL 实现暴露的 I_S 表不一样**（dev 8.0.22 有 `INNODB_TABLESPACES`，prod 5.7.44 聚合实现只有 `INNODB_SYS_TABLESPACES`），表名写死就 1109；改成运行时探测 |
| prod 上碎片回收选表页拉表报 `BIGINT UNSIGNED value is out of range` (1690) | changelog `2026-12-17_gh-ost-rebuild-list-unsigned-underflow-1690.md` —— **`FILE_SIZE`/`DATA_LENGTH`/`INDEX_LENGTH` 都是 `BIGINT UNSIGNED`**，把减法搬进 SQL 后遇到 `FILE_SIZE < D+I` 的表就无符号下溢；参与减法的列一律 `CAST(... AS SIGNED)` |
| 碎片回收**已经成功**（任务 success、表也真的换过），重新拉列表碎片率却一点没变 / 还是接近 100% | changelog `2026-12-17_gh-ost-rebuild-list-stats-expiry-cache.md` —— **两层缓存**：① I_S 自己的 24 小时缓存（`information_schema_stats_expiry=86400`）② MySQL 8.0 的 **persistent stats**（gh-ost 换名后新表继承影子表的空表统计，而回收不改行数 ⇒ auto-recalc 永不触发）。修法两层各打一层：列表侧 `SET SESSION information_schema_stats_expiry = 0` + 回收成功后自动 `ANALYZE TABLE` |

### 审批 / 钉钉 OA 相关

| 现象 | 看哪里 |
|------|--------|
| 工单走单级 DBA 审批（配置 3 级没生效）| changelog `2026-08-11_approval-flow-3level-fix.md` / memory "Archery 审批流 3 级配置生效修复" |
| workflow_audit_setting 改了没生效 | memory "Archery 审批流 优先级陷阱"（被 ext_approval_flow 覆盖）|
| 钉钉 OA 框架启用但 `ConfigurableAuditor` 报 fallback | memory "Archery 审批流 优先级陷阱"（policy 不命中 / 异常路径）|
| 110 prod 推 v0.2.0/v0.3.0 前必做 | changelog 结尾"## 110 PROD 推 v0.2.0/v0.3.0 前必做" 段 |

### 数据导出工单（SQL_EXPORT）相关

| 现象 | 看哪里 |
|------|--------|
| 导出工单的「审批组」送错组（如本该研发组长却变成大数据组）| changelog `2026-11-02_sql-export-audit-group-pick-fix.md` §2（根因：后端按 group_id 升序取**第一个**配了导出审批流的组）|
| 同一个实例的导出工单，有时落这个组有时落那个组 | 同上 §2.3（分水岭 = 某个组被补上 type=4 配置后变成了最小候选）|
| 导出工单提交报「审批类型 数据导出 未配置审流」| 同上 §3（该实例所属资源组都没配 type=4；候选为 0 是明确失败，不是静默走错）|
| 详情页看不出工单落在哪个资源组 | 同上 §5.2（已加「资源组」行 —— 排查审批组问题先看这行）|
| A/B 对照时只换 `sql/views.py` 结果 500 | 同上 §7.2（**views.py + urls.py 必须一起换**：新 urls.py 引用了新 views.py 才有的视图）|
| 新建实例凭空多出不属于它的资源组关联 | 同上 §9（134 dev `sql_instance_resource_group` 有孤儿行，实例复用被删掉的 id 会"复活"旧关联）|
| 提交页「资源组」下拉不出现 / 审批流程文案不跟着变 | 同上 §7.4（前端 jQuery 联动；服务端校验已用真实 HTTP 验死，不依赖前端）|
| 发布到 110 prod 后 `reverse()` 报 NoReverseMatch，怀疑路由没生效 | 同上 §11.3（**用 `resolve()` 判路由**，不是 `reverse()`；`path()` 不写 `name=` 就不可 reverse，但路由是好的）|
| 验证脚本 `from django.contrib.auth.models import User` 报 `has been swapped for 'sql.Users'` | 同上 §11.3（本项目 `AUTH_USER_MODEL` → `sql.Users`，用 `from sql.models import Users`）|
| 生产发布中途失败，担心现网半新半旧 | 同上 §11.3（发布脚本自带**自动回滚**：校验不过即刻还原备份 md5 并重启服务）|

### Archery 老工单兼容

| 现象 | 看哪里 |
|------|--------|
| 老工单详情页 500 / `RelatedObjectDoesNotExist: sqlworkflowcontent` | changelog `2026-08-10_workflow-content-compat.md` / memory "Archery 工单 SqlWorkflowContent 缺失兼容" |
| `wf.sqlworkflowcontent.review_content` JSON 解析错 | 同上 |
| 详情页右上 `bootstrap-table` 报错 `for...of undefined` | changelog `2026-08-10_detail-html-bootstrap-table-autoinit.md`（去掉 data-toggle="table"）|
| 详情页"审批节点"无审批人信息（老工单没 audit）| changelog `2026-08-10_detail-view-audit-missing.md` |

### Archery 凭据 / 加密

| 现象 | 看哪里 |
|------|--------|
| `get_username_password()` 拿密文当明文 → 2061 caching_sha2_password 错 | memory "Archery instance user/password mirage 密文兼容" |
| goinception 报 `ValueError: invalid literal for int()` (port 字段) | memory "Archery sql_config 表 EncryptedCharField mirage 密文" |
| admin 后台改了 instance 凭据没生效 | memory "mirage 密文兼容" 段（K1≠K2 问题）|

### 134 dev 部署层

| 现象 | 看哪里 |
|------|--------|
| 启动后 systemctl is-active 报 active 但页面 404 | memory "134 dev gunicorn 启动检查 SOP"（必须 curl 9003）|
| 静态资源 302 / text/html 而非 200 | memory "134 dev tarball sync 必须包含 common/static/" |
| gh-ost log 报 `Permission denied` | changelog `2026-08-10_gh-ost-log-dir-permission.md`（chown archery:archery）|
| 134 dev gunicorn 反复重启 | memory "134 dev gunicorn 启动检查 SOP"（看 journalctl）|

### Django 视图层

| 现象 | 看哪里 |
|------|--------|
| 详情页 500 / `UnboundLocalError` 跟变量前向引用有关 | memory "Django 函数内变量前向引用 UnboundLocalError" |
| 视图报 `FieldError: Cannot resolve keyword 'is_terminal'` | memory "Archery 演练环境踩坑"（is_terminal 是 @property）|
| 视图报 `DisallowedHost: 'testserver'` | drill 脚本加 `settings.ALLOWED_HOSTS += ["testserver"]` |

### 演练脚本 / 工具

| 现象 | 看哪里 |
|------|--------|
| 走 `/api/v1/workflow/` 报 "你所在组未关联该实例" | memory "Archery 演练环境踩坑"（走 instance id=2 / group 8 / archery M2M）|
| 走 `/cancel/` 报 404 | memory "Archery 演练环境踩坑"（POST 字段是 `cancel_remark` 不是 `audit_remark`）|
| `submit` API 报 `'workflow' 是必填项` | memory "Archery 演练环境踩坑"（嵌套结构 `workflow: {...}`）|
| `submit` API 报 `KeyError 'is_offline_export'` | 补 `is_offline_export=0` |
| `is_auto_review` 返 False 但 generate 出错 | memory "Archery 审批流优先级陷阱" |

### DDL 跨库同步（DdlSync）相关

| 现象 | 看哪里 |
|------|--------|
| 库对配了 Doris 目标，源工单过审后 **Doris 侧没变化** | changelog `2026-11-20_doris-sync-doris-target.md` §4 —— 先看 `DdlSyncHistory.sync_status`：Doris 分支只放行 `ADD COLUMN` / `DELETE`，其余语句一律 `skipped` 并写明原因 |
| history 显示 `skipped`，原因「Doris 目标库 ods 无对应表」 | 同上 §3.1 —— Doris 表名是 `ods_<库简称>_<源表名>_<后缀>`，**库简称不是机械推导**（`agcy`→`hly_etc_agency`），必须在库对里显式配 `target_table_prefix` |
| history 显示 `skipped`，原因「Doris 的 CREATE INDEX 建的是 inverted index」 | 同上 §3.3 —— Doris 索引是 inverted index，≠ MySQL B-tree，**故意不同步**（语义不同，照抄会做出不等价的索引）|
| 镜像工单在 Doris 上报语法错（`ALGORITHM` / `ENGINE` / `ROW_FORMAT` / `FIRST` / `LIMIT`） | 同上 §3.2 —— 这些是 MySQL 专有子句，Doris 分支已剥离；若仍报错说明走的不是 Doris 分支（`target_instance.db_type` 不是 `doris`）|
| 镜像工单在 Doris 上跑 gh-ost | 同上 §3.2 —— Doris 目标**强制 `enable_gh_ost=False`**（gh-ost 是 MySQL 专用工具）；源工单开了 gh-ost 也不会被继承 |
| `DELETE` 语句不同步（history 里没记录） | 同上 §3.3 —— DELETE 只在 Doris 分支被识别；MySQL 目标库的老路径只扫 `ALTER TABLE` |
| 库对建不出来，提示唯一约束冲突 | changelog `2026-11-20_doris-sync-multi-target-pair.md` §3 —— 唯一键**已从 `(source_instance, source_db)` 改到「配对名」**（2026-11-20），同一个业务库现在可以挂多条路线；若仍撞 (源实例, 源库) 唯一约束，说明 migration 0006 没应用 |
| 建 Doris 路线库对时提示「含 业务库实例 和 业务库名 的 DDL 跨库同步库对 已经存在」 | changelog `2026-11-20_doris-sync-multi-target-pair.md` —— **唯一键已改到「配对名」**，同一个业务库现在可以挂多条路线（Doris 路线配对名如 `doris_ods_hly_accesscard`）；若仍报这条说明 migration 0006 没应用 |
| 同一个源库配了两条路线后，源工单产出两个镜像工单 | 同上 §4.2 —— **这是设计如此**：每条路线各产出一个（MySQL 历史库 1 个 + Doris ODS 1 个），幂等键是 `(源工单, 库对)`，每条路线内部仍只产一个 |
| 重复的源+目标建了两条库对，同一条 DDL 跑了两遍 | 同上 §3.2 —— `DdlSyncPair.clean()` 会拦「源+目标全同」的一对；报错里会给出已有那条的配对名 |
| 演练库对配置要临时切、演练完怎么恢复 | 同上 §4.5 —— 演练脚本自带备份 + 恢复校验；134 dev 演练用的就是库对 id=1 |

### 数据库迁移纪律（110 prod）

| 现象 | 看哪里 |
|------|--------|
| 想在 110 prod 上跑 `makemigrations` / `migrate` | changelog `2026-12-31_prod-migration-discipline.md` §1 —— **禁止**（用户 2026-12-31 决定"维持禁止，纪律不变"）；只读诊断（`check` / `makemigrations --check --dry-run` / `information_schema`）不受限；134 dev 不受此限制 |
| prod 跑 migrate 报 `Duplicate column 'group_id'` | 同上 §2 —— prod 的 `sql_export_workflow.group_id` / `group_name` **两列早已存在**，迁移状态里没有 ⇒ Add field 必炸 |
| prod 跑 migrate 报 `Table 'sql_export_workflow' already exists` | changelog `2026-12-31_mysql57-fk-baseline-fix.md` §5 —— 历史成因是 `sql/0003` 被降级成 RunSQL（状态里永远没有 `SqlExportWorkflow`），**已于 2026-12-31 回灌为 ORM 版**，此类报错不再复现 |
| prod 跑 migrate 报 `1215 Cannot add foreign key constraint` | changelog `2026-12-31_mysql57-fk-scan.md` —— 根因是残缺迁移基线把 FK 算成 bigint 而实表是 int，**已于 2026-12-31 换成完整基线**，硬风险 14 → 0 |
| prod 跑 migrate 差点 ALTER 业务表主键 | changelog `2026-12-31_prod-migration-discipline.md` §2 第 4 条 —— `sql_export_workflow.id` 实际 `bigint(20)`、状态是 `int`；同表的 `instance_id` 也是 bigint ⇒ **禁止跑会 ALTER 这张表的迁移** |
| 判"将来建外键会不会报 1215"用了实时模型，结论是"0 风险" | changelog `2026-12-31_mysql57-fk-baseline-fix.md` §3.2 —— **必须按 `MigrationLoader(...).project_state()` 的迁移状态算**，实时模型会给出完全相反的结论 |
| prod 的 `makemigrations` 想生成 1 个迁移、132 个操作 | changelog `2026-12-31_mysql57-fk-scan.md` —— 残缺 stub 的第二颗雷（87 个 Add field + 26 个 Create model 打已存在的表/列）⇒ 判"能不能跑"不能只看退出码，要看**它到底要建哪些表、改哪些列**；换基线后已降到 6 个 |
| dev 上 `makemigrations` 与 prod 对不上 | changelog `2026-12-31_mysql57-fk-baseline-fix.md` §6 —— dev 的迁移文件可能**领先仓库**且从未回灌 ⇒ 必须**仓库 / dev / prod 三方 md5 比对**，否则 dev 复现不了 prod 的迁移行为 |
| 回灌迁移基线时不知道该抄哪一版 | 同上 §2.1 —— 完整基线必须包在 `SeparateDatabaseAndState(database_operations=[], state_operations=[...])` 里（**保留"不碰库"语义**），照抄带真实 `CreateModel` 的版本会让全新安装撞 Duplicate column |

### 生产发布流程（110 prod）

| 现象 | 看哪里 |
|------|--------|
| 发布脚本 Phase A 报「暂存区 md5 不符」，但两边肉眼看一样 | changelog `2026-11-20_doris-sync-push-110prod.md` §7 —— **手抄的 md5 抄错一个字符**（`c711` 抄成 `c311`）。方向是 fail-safe（直接中止，不动生产），但要跑 `python scripts/_doris_p2_md5audit.py` 自动核对，别手改 |
| 110 prod 文件被覆盖掉生产侧补丁 | 同上 §2 —— 110 prod **不是 git 仓库**，发布前必须逐文件核对「现网 md5 == 仓库基线 md5」，不一致说明生产侧有额外改动，要人工确认 |
| 生产发布要回滚 | 同上 §6 —— 备份在 `_bak_*` 目录；回滚 = 还原文件 + `migrate <app> <上一版>` + 重启。`migrate` 反向只影响 Archery 元库的扩展表，不碰业务库 |
| 发布后不放心，想自己复核一遍 | 同上 §5 —— 用 `scripts/_doris_p2_final.sh` 独立复核（不依赖发布脚本自证）+ 清暂存区 |

### Windows / PowerShell 工具链

| 现象 | 看哪里 |
|------|--------|
| `ssh ... "cmd1; cmd2"` 即使成功 PowerShell 报 code 1 | memory "PowerShell ssh 链式 stderr 误判" |
| `pkill -9 -f xxx` 没找到匹配返回 1 链式断 | memory "PowerShell ssh 链式 stderr 误判"（用 `|| true` 兜底）|
| PowerShell `cat` / `grep` / `bash` not on PATH | 改用 Python subprocess / ripgrep |
| Windows tar 同步漏 `ddl_gh_ost/` 前缀 | memory "gh-ost 部署工程经验"（用 `arcname = f"ddl_gh_ost/{rel}"`）|
| Excel `.xlsx` 被 Excel 进程占用 | `record_feature.py` 自动 fallback 到时间戳副本 |
| `Remove-Item` 本地 `.xlsx` 被 PowerShell 拦 | 副本 + `Copy-Item` 覆盖 |
| `echo > file` 写 UTF-16 LE 含 NUL byte | 用 Python `write` 工具写 UTF-8 无 BOM |

## 按时间索引（changelog）

| 日期 | 标题 | 状态 |
|------|------|------|
| 2026-07-22 | `2026-07-22_v0.1.4-submitsql-audit-setting.md` | 已合 |
| 2026-08-05 | `2026-08-05_gh-ost-product-design.html` | 已合 |
| 2026-08-06 | `2026-08-06_gh-ost-v030-alpha-skeleton.md` | 已合 |
| 2026-08-06 | `2026-08-06_gh-ost-v045-alpha-skeleton.md` | 已合 |
| 2026-08-10 | `2026-08-10_dev-sync-static-fix.md` | 已合 `be4d6fb` |
| 2026-08-10 | `2026-08-10_detail-html-bootstrap-table-autoinit.md` | 已合 `d44632f` |
| 2026-08-10 | `2026-08-10_detail-view-audit-missing.md` | 已合 `b8c0e6d` |
| 2026-08-10 | `2026-08-10_workflow-content-compat.md` | 已合 `e78f758` |
| 2026-08-10 | `2026-08-10_gh-ost-log-dir-permission.md` | 已合 `042dee3` |
| 2026-08-10 | `2026-08-10_gh-ost-v030-beta-state-sync.md` | 已合 `04ae0aa` + `8ddc59a` |
| 2026-08-10 | `2026-08-10_gh-ost-v045-alpha-drill.md` | 已合 `8e40d26` |
| 2026-08-10 | `2026-08-10_sqlcheck-mirage-config-fix.md` | 已合 `b429f28` |
| 2026-08-10 | `2026-08-10_gh-ost-v030-beta-e2e-drill.md` | 已合 `cd2ce88` |
| 2026-08-11 | `2026-08-11_gh-ost-approval-gating.md` | 已合 `664058c` |
| 2026-08-11 | `2026-08-11_approval-flow-3level-fix.md` | 已合 `d5f88d1` |
| 2026-11-02 | `2026-11-02_sql-export-audit-group-pick-fix.md` | 已发 110 prod（`43ec0fe` + `fba18cb`）|
| 2026-11-10 | `2026-11-10_dba-bug-54-ghost-proxy-port-to-replica.md` | 已发 110 prod（`436ff55`）|
| 2026-11-10 | `2026-11-10_dba-bug-54-push-110prod.md` | 已合（`d9a6b8c`）|
| 2026-11-10 | `2026-11-10_dba-bug-55-retry-workflow-status-not-synced.md` | 已发 110 prod（`2790f0b`）|
| 2026-11-10 | `2026-11-10_dba-bug-56-ghost-success-progress-snapshot-stale.md` | 已发 110 prod（`2790f0b`）|
| 2026-11-10 | `2026-11-10_dba-bug-55-56-push-110prod.md` | 已合 |
| 2026-11-10 | `2026-11-10_dba-bug-57-writable-node-misjudged-as-replica.md` | 已发 110 prod（`72161f9`）|
| 2026-11-11 | `2026-11-11_dba-bug-57-push-110prod.md` | 已合 |
| 2026-11-20 | `2026-11-20_doris-sync-doris-target.md` | 已合（Phase 1：134 dev 演练 59/59；110 prod 待授权）|
| 2026-11-20 | `2026-11-20_doris-sync-push-110prod.md` | 已发 110 prod（只发代码 + migration 0005，不建库对）|
| 2026-11-20 | `2026-11-20_doris-sync-multi-target-pair.md` | 已合（唯一键改到配对名；134 dev 双路线演练 24/24；110 prod 待授权）|
| 2026-12-10 | `2026-12-10_big-table-alert-threshold-display-mismatch.md` | 已发 110 prod（`891f0d7`）|
| 2026-12-10 | `2026-12-10_ddl-sync-doris-modify-column-strip.md` | 已发 110 prod（`161150c`）|
| 2026-12-10 | `2026-12-10_ddl-sync-error-message-real-reason.md` | 已发 110 prod（`161150c`）|
| 2026-12-11 | `2026-12-11_sql-export-xlsx-long-int-precision.md` | 已发 110 prod（`e147aaf`）|
| 2026-12-14 | `2026-12-14_ddl-sync-doris-modify-comment-only.md` | 已发 110 prod（`809e565`）|
| 2026-12-15 | `2026-12-15_ddl-sync-doris-add-column-duplicated.md` | 已发 110 prod（`f1cd107`）|
| 2026-12-15 | `2026-12-15_ddl-sync-doris-add-existing-column.md` | 已发 110 prod（`d150c70`）|
| 2026-12-15 | `2026-12-15_ddl-sync-doris-after-ref-check.md` | 已发 110 prod（`94f46d2`）|
| 2026-12-15 | `2026-12-15_gh-ost-rebuild-progress-new-tab.md` | 已发 110 prod（`f9249d9`）|
| 2026-12-16 | `2026-12-16_gh-ost-rebuild-batch-progress.md` | 已发 110 prod（`b7a3aa0`）|
| 2026-12-16 | `2026-12-16_gh-ost-rebuild-select-csrf-cookie.md` | 已发 110 prod（`b7a3aa0`）|
| 2026-12-17 | `2026-12-17_admin-login-csrf-duplicate-submit.md` | 已发 110 prod（`6295043`）|
| 2026-12-17 | `2026-12-17_raccoonx-deprecated-removal.md` | 已合（RaccoonX 巡检全量移除 113 文件；仓库与 110 prod 的 settings.py 恢复逐字节一致，prod 无需变更）|
| 2026-12-17 | `2026-12-17_gh-ost-rebuild-select-pagination-sort.md` | 已发 110 prod（每页 50 张分页 + 四列可排序；134 dev 真浏览器 E2E 59 项断言全过）|
| 2026-12-17 | `2026-12-17_gh-ost-rebuild-list-tablespace-compat.md` | 已发 110 prod（表空间来源表改成运行时探测；顺手修掉 prod 自 12-16 起的碎片回收列表 500 既有故障）|
| 2026-12-17 | `2026-12-17_gh-ost-rebuild-list-unsigned-underflow-1690.md` | 已发 110 prod（排序键减法改有符号运算；修掉排序功能在 prod instance 5 上引发的 1690 回归）|
| 2026-12-17 | `2026-12-17_gh-ost-rebuild-list-stats-expiry-cache.md` | **已全量发 110 prod**（第 1 层 12-17 20:02:30；第 2 层 12-18 11:40）。134 dev 端到端真跑 gh-ost 验证：列表 99.8%（虚高）→ 83.2%（真值）|
| 2026-12-22 | `2026-12-22_slowquery-analysis-export-design.md` | 设计稿（待评审）|
| 2026-12-22 | `2026-12-22_slowquery-phase0-env-setup.md` | 已合（134 dev 环境补齐 + 设计稿订正；110 prod 零变更）|
| 2026-12-22 | `2026-12-22_slowquery-phase05-threshold-baseline.md` | 已合（134 dev 统计 prod 只读导出的 6,670 条指纹）|
| 2026-12-22 | `2026-12-22_slowquery-phase1-l1-l2-report.md` | 已合（134 dev 验收；110 prod 零变更）|
| 2026-12-22 | `2026-12-22_slowquery-phase2-l3-online-explain.md` | 已合（134 dev 验收；110 prod 零变更）|
| 2026-12-23 | `2026-12-23_slowquery-batch-report-modal-not-shown.md` | 已合（134 dev 修复）|
| 2026-12-23 | `2026-12-23_slowquery-index-advisor-ddl.md` | 已合（134 dev；110 prod 零变更）|
| 2026-12-23 | `2026-12-23_slowquery-phase3-batch-topn-progress.md` | 已合（134 dev；110 prod 零变更）|
| 2026-12-23 | `2026-12-23_slowquery-rewrite-false-positive.md` | 已合（134 dev；110 prod 零变更）|
| 2026-12-23 | `2026-12-23_slowquery-rewrite-guard.md` | 已合（134 dev；110 prod 零变更）|
| 2026-12-23 | `2026-12-23_slowquery-soar-stdout-noise.md` | 已合（134 dev；110 prod 零变更）|
| 2026-12-24 | `2026-12-24_slowquery-deploy-110prod.md` | **已发 110 prod**（慢查日志分析与导出上线）|
| 2026-12-24 | `2026-12-24_slowquery-phase4-export.md` | 已合（134 dev；110 prod 零变更）|
| 2026-12-24 | `2026-12-24_slowquery-prod-real-batch-findings.md` | 已合（prod 真跑一批暴露的两个缺陷）|
| 2026-12-24 | `2026-12-24_slowquery-report-drop-inferred-disclaimer.md` | 已合 |
| 2026-12-24 | `2026-12-24_sqladvisor-invalid-parameter-number.md` | 已合（据 prod 平台日志定位根因）|
| 2026-12-25 | `2026-12-25_slowquery-export-summary-with-sql.md` | 已合 |
| 2026-12-25 | `2026-12-25_workflow-exec-order-arch-diagram.md` | 已合（架构图落盘 + 图码同步约定）|
| 2026-12-25 | `2026-12-25_workflow-exec-order-design-review.md` | 已合（设计评审与补齐）|
| 2026-12-25 | `2026-12-25_workflow-exec-order-dev-plan.md` | 已合（Phase 状态的唯一权威文档）|
| 2026-12-25 | `2026-12-25_workflow-exec-order-phase0.md` | 已合（134 dev；110 prod 零变更）|
| 2026-12-25 | `2026-12-25_workflow-exec-order-phase1.md` | 已合（strict 卡点 + 只读看板 + 详情页区块）|
| 2026-12-28 | `2026-12-28_sqlworkflow-list-table-not-rendering.md` | 已合（工单列表页表格不渲染修复）|
| 2026-12-28 | `2026-12-28_workflow-exec-order-link-404.md` | 已合（链接 404 修正）|
| 2026-12-28 | `2026-12-28_workflow-exec-order-menu-location.md` | 已合（菜单位置修正）|
| 2026-12-28 | `2026-12-28_workflow-exec-order-phase2.md` | 已合（调序 / 插队 / 留痕 / 通知）|
| 2026-12-28 | `2026-12-28_workflow-exec-order-phase3.md` | 已合（工单列表页两列 + 批次筛选）|
| 2026-12-28 | `2026-12-28_workflow-exec-order-phase5.md` | 已合（列表页勾选批量加入批次）|
| 2026-12-29 | `2026-12-29_110prod-gunicorn-worker-stall.md` | 诊断留档（**110 prod 零改动**；134 dev 已切 gthread 并验证）|
| 2026-12-29 | `2026-12-29_release-batch-delete-hardening.md` | 已合（134 dev；prod 零改动）|
| 2026-12-29 | `2026-12-29_release-batch-delete.md` | 已合（134 dev；prod 零改动）|
| 2026-12-29 | `2026-12-29_release-batch-void-member.md` | 已合（134 dev；prod 零改动）|
| 2026-12-29 | `2026-12-29_release-batch-workflow-label.md` | 已合（134 dev；prod 零改动）|
| 2026-12-29 | `2026-12-29_workflow-exec-order-phase6.md` | 已合（成员资格放宽到"审批中"）|
| 2026-12-30 | `2026-12-30_slowquery-collect-count-parse-fix.md` | 已合（prod 第一次真跑采集即发现计数解析失效）|
| 2026-12-30 | `2026-12-30_slowquery-collect-now-deploy-110prod.md` | **已发 110 prod**（「立即采集慢日志」上线记录）|
| 2026-12-30 | `2026-12-30_slowquery-collect-now.md` | 已合（功能本体）|
| 2026-12-31 | `2026-12-31_mysql57-fk-baseline-fix.md` | **已发 110 prod**（换完整迁移基线 + 回灌 3 处迁移；**未跑 migrate**）|
| 2026-12-31 | `2026-12-31_mysql57-fk-scan.md` | 只读体检（prod 零变更）|
| 2026-12-31 | `2026-12-31_prod-migration-discipline.md` | **决策记录**（prod 禁止跑 `makemigrations` / `migrate`，纪律不变）|
| 2026-12-31 | `2026-12-31_slowquery-collect-stale-reaper.md` | **已发 110 prod**（采集任务僵尸回收 + 卡住任务置终态）|
| 2026-12-31 | `2026-12-31_workflow-exec-order-phase4-columns-permission.md` | 已合（两列 / 筛选下拉按批次权限显隐）|
| 2026-12-31 | `2026-12-31_workflow-exec-order-phase4-deploy-110prod.md` | **已发 110 prod**（段 1 只上代码 + 段 2 开开关与冒烟）|
| 2026-12-31 | `2026-12-31_workflow-exec-order-phase4-mysql57-fk.md` | 已合（1215 拦截记录；归因已在同文件更正）|
| 2026-12-31 | `2026-12-31_workflow-exec-order-phase4-notify-compat.md` | 已合（通知通道与上游逐字等价）|
| 2026-12-31 | `2026-12-31_workflow-exec-order-phase4-precheck.md` | 已合（只读预检 + 发布方案）|
| 2026-12-31 | `2026-12-31_workflow-exec-order-phase4-upstream-gap.md` | 已合（补齐预检漏掉的 4 个上游文件）|

## 维护规则

- 每次加新 changelog **必须更新本表** "按时间索引"
- 每次新增 memory entry 决定**是否要加到"按现象速查"**
- AGENTS.md 改"二次开发硬规则"要同步更新本表原则段
- 4 个文件有冲突时以**最新 commit** 为准

## 详细参考

- AGENTS.md（项目硬规范）
- docs/changelogs/（每次修 bug 的完整记录）
- C:\Users\hly\.minimax\agents\mavis\memory\MEMORY.md（agent 跨项目踩坑经验）
