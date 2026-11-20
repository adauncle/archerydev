# 110 prod 发布记录 —— Doris 跨库同步支持（Phase 2 · 只发代码）

> **日期**：2026-11-20
> **授权**：产品负责人 2026-11-20 当轮明确点头 —— 「只发代码到 110 prod：应用 migration 0005
> + 重启服务，**不建库对、不接生产流量**」
> **代码来源**：本地 `9af929d`（Phase 1 实现 + 134 dev 演练）
> **功能 changelog**：`docs/changelogs/2026-11-20_doris-sync-doris-target.md`
> **发布脚本**：`scripts/dev_verify/_doris_p2_push_110.sh`

## 1. 本次做了什么 / 没做什么

| 做 | 没做 |
|---|---|
| 替换 5 个 ddl_sync 代码/模板文件 | **没创建任何 `DdlSyncPair`** |
| 新增 1 个 migration 文件并应用 `ddl_sync 0005` | **没接生产流量**（同步历史 49 → 49，零新增） |
| 重启 gunicorn + qcluster | 没碰任何真实业务库（只读验证段全程不写库） |
| 只读验证 22 项 | 没改任何现有库对的内容 |

> 110 prod 上「Doris 目标库对 = 0」⇒ **Doris 分支在生产上不可达**，
> 新代码对现有 19 个 MySQL 库对的行为与发布前完全一致。

## 2. 发布前核对（关键安全前提）

110 prod **不是 git 仓库**（scp 落地），所以发布前必须确认现网文件与仓库基线一致，
否则直接覆盖会把生产侧的额外补丁冲掉。逐文件 md5 核对结果：

| 文件 | 现网 md5 | 本地 git `c61ce0d` md5 | 结论 |
|---|---|---|---|
| `models.py` | `eb790101…` | `eb790101…` | 一致 |
| `forms.py` | `259a995b…` | `259a995b…` | 一致 |
| `services/sync_trigger.py` | `f9a8d706…` | `f9a8d706…` | 一致 |
| `templates/ddl_sync/pair_form.html` | `3597419f…` | `3597419f…` | 一致 |
| `templates/ddl_sync/pair_detail.html` | `9fc37e1b…` | `9fc37e1b…` | 一致 |

⇒ 5/5 逐字节一致，现网 = 仓库基线，部署新版不会覆盖任何生产侧改动。

其它前置检查：

- Python 3.9.10 / Django 4.2.30（比 134 dev 低一个版本线）→ 4 个 `.py` 用
  `ast.parse(feature_version=(3,9))` + 目标机 `py_compile` 双重预检，全过。
- migration 0005 现网**不存在** → 确认不是重复发布。
- migration 是 3 个 `AddField`（带默认值、纯增量、无数据迁移），
  落在 `ext_ddl_sync_pair`（19 行）/ `ext_ddl_sync_table`（1416 行）上，秒级完成。

## 3. 发布过程（Phase A~M 全过）

| Phase | 内容 | 结果 |
|---|---|---|
| 0 | 环境快照 + 取发布前 `DdlSyncHistory` 条数（49） | ✅ |
| A | 暂存区 6 个文件 md5 校验 | ✅ |
| B | 目标机 Py3.9 `py_compile` 预检（4 个 .py） | ✅ |
| C | 基线 `django check`（旧代码，确认环境本身干净） | ✅ 0 issues |
| D | 现网基线 md5 核对（防覆盖别人的改动） | ✅ 5/5 一致 |
| E | 备份现网 5 个文件 → `_bak_doris_sync_pre_push_20261120/` | ✅ |
| F | 原子替换（`.new` + `mv`）+ 落盘 md5 复核 | ✅ 6/6 |
| G | 修复后 `django check` | ✅ 0 issues |
| H | `makemigrations --check`（migration 必须与 models 完全一致） | ✅ `No changes detected` |
| I | `migrate ddl_sync` 应用 0005 | ✅ `Applying ddl_sync.0005... OK` |
| J | Django 层只读验证（22 项） | ✅ `VERIFY_ALL_PASS` |
| K | 重启 gunicorn + qcluster | ✅ 均 active |
| L | HTTP 只读验证 | ✅ `/login/` → 200、`/gh_ost/` → 302 |
| M | 日志核查 | ✅ 无异常 |

**最终状态：`DEPLOY_OK` 全部通过。**

## 4. 只读验证明细（22 项全 PASS）

### 4.1 库对没被动过

| 检查 | 结果 |
|---|---|
| 库对总数 | 19（发布前 19） |
| Doris 目标库对 | **0** |
| 目标仍全是 MySQL | 19/19 |
| 库简称字段 | 全为空 |
| 后缀候选字段 | 全是默认值 `df,di` |
| 表级覆盖字段 | 全为空（1416 条 DdlSyncTable） |

### 4.2 没接生产流量（硬判据，不受平台其它活动干扰）

| 检查 | 结果 |
|---|---|
| 同步历史里没有任何 Doris 映射痕迹（`transformed_ddl_text` 含 `ods_`） | 0 命中 |
| 没有任何历史记录指向 Doris 目标库对 | 0 命中 |
| `DdlSyncHistory` 条数 | 49 → 49（差值 +0） |

### 4.3 MySQL 老路径未变

- `_extract_all_alters` 对生产常见写法（`use xxx;` + `-- 注释` + 带库名的 ALTER + ADD INDEX）
  仍扫出 2 条 ALTER，表名都解析成 `consume_flow`。
- 19 个库对全部被 `_is_doris_pair()` 判定为「非 Doris 目标」⇒ 仍走 MySQL 老路。

### 4.4 Doris 分支已在生产代码里就位（纯函数验证，不连库）

| 函数 | 验证结果 |
|---|---|
| `_extract_doris_statements` | `ADD COLUMN` 识别为 `add_column` |
| `_to_doris_add_column` | `ALGORITHM/LOCK` 剥离后 = ``ALTER TABLE `ods_x_t1_df` ADD COLUMN c1 INT;`` |
| `_to_doris_delete` | `LIMIT` 剥离后 = ``DELETE FROM `ods_x_t1_df` WHERE id = 5;`` |
| `_doris_target_candidates` | 函数已就位 |

### 4.5 新字段与模板

- 3 个新字段已生效（migration 0005 应用成功）。
- `pair_form.html` / `pair_detail.html` 模板编译通过（新增的 Doris 字段块无语法错）。

## 5. 发布后独立复核

不依赖发布脚本自证，另跑一遍复核：

- 6 个文件现网 md5 全部等于新版。
- `showmigrations ddl_sync` → `0005 [X]`。
- `makemigrations --check` → `No changes detected`。
- 库对 19 个 / Doris 目标 0 个 / 库简称全空 / 表级覆盖全空 / history 49 条。
- 生产 Doris 实例 id=39「prod for doris」`172.20.2.203:9030` 已在库里（用户此前自己改的 `db_type=doris`），
  **但没有库对指向它** ⇒ 不会被触发。
- gunicorn / qcluster 均 active，`/login/` → 200。
- **重启后日志 0 条 traceback/error/exception**（20 行正常日志）。
  注：发布前 16:16:52 有 2 条 `MySQLdb.ProgrammingError 1064` —— 是旧 gunicorn 进程在处理
  用户手写 SQL 的语法错，与本次发布无关（时间早于重启，且是业务查询不是 DDL 同步）。
- 暂存区 `/tmp/_doris_p2_stage_20261120` 已清理。

## 6. 备份与回滚

| 项 | 值 |
|---|---|
| 备份目录 | `/dbdata/archery_v114_c9236a0/_bak_doris_sync_pre_push_20261120/`（5 个文件，保留） |
| 自动回滚 | 发布脚本内置：任一 Phase 校验不过 → 还原 5 个文件 + `migrate ddl_sync 0004` + 删新 migration 文件 + 重启 |
| 手动回滚 | 见发布脚本末尾输出的命令 |

> 回滚里的 `migrate ddl_sync 0004` 是**反向迁移**，会 DROP 那 3 个新列 ——
> 只影响 Archery 元库的 ddl_sync 扩展表（19 / 1416 行），不涉及任何业务库。

## 7. 过程中的一次中止（已修，记录在案）

**第一次跑发布脚本在 Phase A 中止**，原因：脚本里手抄的 migration md5 第 20 位抄错
（真实 `…fa1c711c…`，抄成 `…fa1c311c…`）。

- 方向是 **fail-safe**：md5 对不上 → 直接中止，**没有替换任何文件、没有动 migration**，
  110 prod 保持发布前状态。
- 修法：改正 md5，并新增 `scripts/_doris_p2_md5audit.py` 作为**发布前硬闸口** ——
  自动校验脚本里的
  - `want_md5()` 每个值 == 本地工作区对应文件的 md5（证明「要发的就是这个版本」）
  - `base_md5()` 每个值 == `git show c61ce0d:<path>` 的 md5（证明「断言的现网基线 == 仓库基线」）

  11 条断言全部自动校验通过后才允许发布。

## 8. 关联文件

- `scripts/dev_verify/_doris_p2_push_110.sh` —— 110 prod 发布脚本（Phase A~M + 自动回滚）
- `scripts/_doris_p2_verify_110.py` —— 发布后只读验证（22 项）
- `scripts/_doris_p2_push.py` —— 精确推 6 个文件到暂存区（逐个 md5 双向校验）
- `scripts/_doris_p2_md5audit.py` —— 发布脚本 md5 断言表审计闸口
- `scripts/_doris_p2_recon.sh` —— 发布前只读侦察
- `scripts/_doris_p2_final.sh` —— 发布后独立复核 + 暂存区清理
- `docs/changelogs/2026-11-20_doris-sync-doris-target.md` —— 功能 changelog
