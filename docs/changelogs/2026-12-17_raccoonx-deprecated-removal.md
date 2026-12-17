# RaccoonX 数据库巡检全量废弃移除：清理 113 个文件，并让仓库 `archery/settings.py` 与 110 prod 恢复逐字节一致

> 日期：2026-12-17
> 类型：refactor + chore（废弃功能全量移除；顺带消除仓库与 110 prod 的配置分叉）
> 影响模块：`archery/settings.py`、`archery/urls.py`、`common/templates/base.html`、`requirements.txt`、`docs/troubleshooting.md`、`scripts/check_py39_compat.py`、`scripts/check_html_delivery.py`、`scripts/dev_verify/_dd_cleanup.sh`
> 关联：无（与碎片回收系列、Django admin CSRF 修复无关）
> 删除规模：113 个文件 / 27,750 行

---

## 1. 症状

用户报告：**「prod 的 `archery/settings.py` 落后于仓库」**。

展开核对后发现两类问题：

| # | 现象 | 性质 |
|---|---|---|
| A | 110 prod 上的 `archery/settings.py` 与仓库 HEAD 不是同一份 | 配置漂移 |
| B | RaccoonX 数据库巡检功能整体废弃，但代码、文档、测试、部署脚本仍占着仓库 113 个文件 | 死代码 + 死文档 |

进一步查明 A 的成因：**不是事故，是 B 的必然结果** —— 见 §3。

## 2. 处置口径（用户拍板）

- 「RaccoonX 数据库巡检已经废弃，不需要保存也不需要 commit」
- 「git 仓库的也需要更新」

⇒ 口径 = **把废弃功能从仓库彻底清掉并 commit 进 git**，而不是加条件注册把死代码留在原地。
历史 changelog / designs / reports 里的**历史性提及保留不改写**（那是当时的事实记录，不该篡改）。

## 3. 根因（prod 配置漂移是怎么来的）

### 3.1 逐字节比对

110 prod 上 `archery/settings.py` 的 md5 = `a3da77ffaa3ccc514fd9eced30b75c1a`。

在 git 历史里找同一 md5 的提交 → 命中 **`1a7290f`（2026-10-21）**，逐字节相同。

### 3.2 10-21 之后谁改过 settings.py

10-21 之后共 4 个 commit 动过 `archery/settings.py`，**全部是 RaccoonX 巡检**：

| commit | 内容 |
|---|---|
| `42857c8` | RaccoonX Phase 1 巡检接入 |
| `673041a` | Phase 1.5 能力补齐 |
| `d741e79` | Phase 2 指标趋势 / 基线 |
| `875c2d0` | Phase 3 高频指标采集 |

这 4 个 commit **从未发布到 prod** —— 仓库前进了，prod 停在 10-21。

### 3.3 文档自证

`docs/changelogs/2026-10-29_raccoonx-phase1-implementation.md` §15 遗留表第 4 条明写「110 prod 未部署」。

### 3.4 prod 侧交叉验证（只读）

| 检查项 | 结果 |
|---|---|
| prod 是否有 `sql/extensions/sql_inspect/` 目录 | **没有** |
| prod `.env` 是否有 `CUSTOM_SQL_INSPECT_ENABLED` / `RACCOONX_*` | **都没有** |
| prod 5003 端口（RaccoonX 服务） | **未监听** |
| prod django_q Schedule（458 条）中指向 sql_inspect 的 | **0 条** |
| prod 数据库里 sql_inspect / inspect 相关表 | **无** |

⇒ **prod 上从来没有过 RaccoonX 的任何一层。**
⇒ prod 的 settings.py「落后」，本质是：**它落后于"一段从未上线的功能"**。

## 4. 修法

### 4.1 删除（113 个文件 / 27,750 行）

| 类别 | 数量 | 说明 |
|---|---|---|
| `sql/extensions/sql_inspect/` | 45 | 整个 Django app：models / services / tasks / views / urls / migrations / templates / static / templatetags / management commands |
| `tests/test_sql_inspect_*.py` | 9 | 该 app 的全部单元测试 |
| `docs/changelogs/2026-10*`~`2026-11*`（RaccoonX / sql-inspect 专属） | 17 | 设计、实施、上线评估、Phase 0~3 的变更日志 |
| `docs/designs/`（RaccoonX 专属） | 5 | 集成设计 v1 / v2 / API 探针 |
| `docs/plans/`（RaccoonX 专属） | 5 | 集成计划 / Phase 0 runbook / 共置评估 / 能力缺口 |
| `scripts/`（RaccoonX 专属部署与验证脚本） | 30 | `_e2e_*` / `_p2_*` / `_p3_*` / `_probe_rx_*` / `_install_raccoonx_110.sh` / `raccoonx_api_probe.sh` 等 |
| 仓库根 `raccoonx_web_134.bat` / `raccoonx_web_stop.bat` | 2 | 本地启停 RaccoonX Web 的批处理 |

### 4.2 拆掉三处接入点

| 文件 | 改动 |
|---|---|
| `archery/settings.py` | 删掉 context_processors 里那条**无条件注册**的 `sql_inspect_info`（4 行）+ 整块 RaccoonX 配置（101 行，含 Phase 2 的 pyecharts 离线段） |
| `archery/urls.py` | 删掉 `sql_inspect/` 路由 include（9 行） |
| `common/templates/base.html` | 删掉「数据库巡检」菜单整块（39 行） |

> context_processors 那条是**无条件注册**的（不在 `if CUSTOM_SQL_INSPECT_ENABLED:` 里），
> 是当初为了避免 `NoReverseMatch` 500 特意做成无条件的 —— 现在功能整个没了，这条也一并去掉。

### 4.3 顺带修 5 个通用工具（只做必要修正，不动通用逻辑）

| 文件 | 改动 | 原因 |
|---|---|---|
| `requirements.txt` | 删 `croniter==6.2.4` 及注释 | 唯一消费者是 RaccoonX 的定时巡检；项目其它 schedule 都是 I/D/O |
| `docs/troubleshooting.md` | 删「巡检基线 / RaccoonX 相关」小节 + 索引行 | 指向已删 changelog |
| `scripts/check_py39_compat.py` | `DEFAULT_TARGETS`：`["sql/extensions/sql_inspect"]` → `["sql/extensions"]` | 原来的目标是已删目录；二次开发代码是要发 prod 的，默认就查它 |
| `scripts/check_html_delivery.py` | `DEFAULT_REQUIRED` / `PROFILES` 清空 | 原来只有 RaccoonX 一份档案，会给**任何**非 RaccoonX 文档误判「关键词不足」 |
| `scripts/dev_verify/_dd_cleanup.sh` | 删 `systemctl is-active raccoonx.service` | 指向不存在的服务 |
| `scripts/_append_memory_precheck_deadlock.py` | 改示例命令（去掉 `--deselect tests/test_sql_inspect_tasks.py`） | 指向已删测试文件 |

### 4.4 ★ 关键成果：仓库与 prod 的 settings.py 恢复逐字节一致

清理后仓库 `archery/settings.py` md5 = **`294b3f8b420067f3a56ba698af026ac5`**，
与 110 prod 线上那份**逐字节相同**（原先是 `a3da77ff…`，差 105 行）。

为做到逐字节一致，把仓库里 CSRF 注释的全角标点改成半角、并去掉一个空行（纯格式对齐，无语义变化）。

⇒ **以后 `archery/settings.py` 可以整文件覆盖发布**，不再需要外科式定点插入。

`common/templates/base.html` 同理：清理后 md5 = **`b607f6b30baa85d0be9faf45eb251a0c`** = prod 那份。

### 4.5 134 dev 落地（可恢复）

用一次性清理脚本执行（脚本未入库，原因见 §7.3）：

| 动作 | 说明 |
|---|---|
| `sql/extensions/sql_inspect/` + 9 个测试文件 | **移到** `/opt/archery/prod/_removed_raccoonx_20261217/`（可恢复，不硬删） |
| `.env` 清 6 行 RaccoonX 变量 | 改前 `cp -a` 备份为 `.env.bak` |
| django_q Schedule id=22878 `sql_inspect_metrics` | **删除** —— 它指向已删代码，不删会每分钟报错 |
| 重启 gunicorn + qcluster | 10:29:25 → 两个服务均 active |

## 5. 验证

### 5.1 活代码零残留

```
git grep -nE "sql_inspect|CUSTOM_SQL_INSPECT|RACCOONX|raccoonx" -- "*.py" "*.html" "*.txt" "*.sh" "*.ps1" "*.bat" ":!docs/*" ":!scripts/*"
→ 无输出
```

剩余引用只在**历史记录**里（按 §2 口径保留不改写）：历史 changelog / designs / reports、历史 commit message 存档、以及几个一次性证据脚本。

### 5.2 134 dev 实机验证（真跑）

| 检查项 | 结果 |
|---|---|
| `manage.py check` | **no issues** |
| INSTALLED_APPS / context_processors / settings 里的 RaccoonX 残留 | **0** |
| `GET /login/` | 200，页面**无**「数据库巡检」 |
| `GET /sqlworkflow/`（登录态） | 200，48,550 B，含「SQL查询」，**无**「数据库巡检」 |
| `GET /gh_ost/admin_list/`（登录态） | 200，249,683 B，含「gh_ost」，**无**「数据库巡检」 |
| `GET /gh_ost/rebuild/select/`（登录态） | 200，59,304 B，含「gh_ost」，**无**「数据库巡检」 |
| qcluster 旧进程跑 `sql_inspect` 任务 | 重启前 10:22~10:28 每分钟 1 次；**重启后 10:29:26 起 0 次** |
| gunicorn / qcluster 报错数 | **0** |
| 134 dev `settings.py` md5 | `294b3f8b…`（与 prod 一致） |

### 5.3 全仓回归（134 dev，pytest --reuse-db）

| | 清理前 | 清理后 |
|---|---|---|
| collected | 963 | 669 |
| passed | 954 | 660 |
| failed | 7 | 7 |
| skipped | 2 | 2 |

- 7 failed **全部是同一批既有钉钉 OA 基线失败**，清理前后完全一致，**无新增失败**。
- 减少的 294 项是被删的 `sql_inspect` 测试，不是回归。

### 5.4 110 prod 核对（只读，零变更）

| 文件 / 指标 | prod | 仓库（清理后） | 结论 |
|---|---|---|---|
| `archery/settings.py` md5 | `294b3f8b…` | `294b3f8b…` | **逐字节一致** |
| `common/templates/base.html` md5 | `b607f6b3…` | `b607f6b3…` | **逐字节一致** |
| `archery/urls.py` md5 | `faafb54c…` | `f1261013…` | 差 3 行注释，见 §7.2 |
| 上述两文件里 sql_inspect / RACCOONX 引用 | 0 | 0 | 一致 |
| prod `sql_inspect/` 目录 | 不存在 | 已删 | 一致 |
| prod django_q 458 条 Schedule 指向 sql_inspect 的 | 0 | — | 一致 |
| prod 数据库 sql_inspect / inspect 相关表 | 无 | — | 一致 |

⇒ **prod 本来就是"清理后的目标状态"，本次对 prod 零变更、零发布。**
⇒ prod 服务 active，journal 报错数 0。

## 6. 影响面确认

清理后功能全绿，未影响既有业务：

- 碎片回收（gh-ost）选表页 / admin_list / 进度页 —— 正常（见 §5.2）
- SQL 审核 / 查询工单（`/sqlworkflow/`）—— 正常
- Django admin 登录 CSRF 修复（`CSRF_FAILURE_VIEW`）—— 保留，`common/views.py` 未动
- DDL 跨库同步（`CUSTOM_DDL_SYNC_ENABLED`）—— 保留，路由 include 未动

## 7. 遗留（本次未做，需另行拍板）

### 7.1 134 dev 的 `inspect_*` 孤儿表

RaccoonX 的表名是 `inspect_*`（不是 `sql_inspect_*`），134 dev 上仍留有：

| 表 | 行数 |
|---|---|
| `InspectMetric` | 86,380 |
| `InspectFinding` | 124 |
| `InspectIndexAdvice` | 25 |
| `InspectTask` | 25 |

这些表对应的 Django app 已删除，**Django 层面已不再认识它们**（不会再读写）。
按项目规则「删除 / 重置数据库不在 AI agent 职责内」，**本次未 DROP**，需要时由人工或授权后处理。

### 7.2 prod 的 `archery/urls.py` 存量漂移（与本次清理无关）

prod 那份 `archery/urls.py` 比仓库少 3 行**注释**：

```
## CUSTOM-MODIFIED: DDL 跨库同步 二次开发 —— 接入 URL 路由 @ 2026-09-01 @ ...
```

代码本身（`CUSTOM_DDL_SYNC_ENABLED` 那段 include）两边**都有**，行为无差异，纯注释缺失。
属于 2026-09-01 那次改动的存量漂移，本次未一并处理。

### 7.3 一次性清理脚本未入库

本次用的 7 个一次性脚本（`scripts/_cleanup_raccoonx.py`、`scripts/_sh_134_cleanup_raccoonx.sh`、
`scripts/_sh_134_qcluster_check.sh`、`scripts/_probe_134_raccoonx_state.py`、
`scripts/_verify_134_after_raccoonx_cleanup.py`、`scripts/_verify_134_nav_after_cleanup.py`、
`scripts/_verify_110_no_raccoonx.py`）**刻意未 commit**：

它们名字里带 raccoonx、正文里含被删功能的字符串，入库等于把已清掉的引用又塞回仓库
（与 §2「全清」口径相悖）。完整的清理过程与证据以本文档为准；脚本仅保留在本地工作区备查。

## 8. 关联文件

- `docs/changelogs/2026-10-29_raccoonx-phase1-implementation.md` —— §15 遗留表第 4 条「110 prod 未部署」（**本次已删除该文件**，结论保留在本文档 §3）
- `docs/changelogs/2026-10-29_sql-inspect-phase15-capability-gap-fill.md` —— `croniter` 依赖来源（**本次已删除**）
