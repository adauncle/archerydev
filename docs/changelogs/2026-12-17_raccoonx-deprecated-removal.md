# RaccoonX 数据库巡检全量废弃移除：清理 113 个文件，并让仓库 `archery/settings.py` 与 110 prod 恢复逐字节一致

> 日期：2026-12-17
> 类型：refactor + chore（废弃功能全量移除；顺带消除仓库与 110 prod 的配置分叉）
> 影响模块：`archery/settings.py`、`archery/urls.py`、`common/templates/base.html`、`requirements.txt`、`docs/troubleshooting.md`、`scripts/check_py39_compat.py`、`scripts/check_html_delivery.py`、`scripts/check_js_syntax.py`、`scripts/dev_verify/_dd_cleanup.sh`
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

**应用代码（`archery/` `common/` `sql/` `dashboard/` `sql_api/` `tests/`）—— 0 命中：**

```
git grep -nE "sql_inspect|CUSTOM_SQL_INSPECT|RACCOONX|raccoonx" -- "*.py" "*.html" "*.txt" "*.sh" "*.ps1" "*.bat" ":!docs/*" ":!scripts/*"
→ 无输出
```

**`scripts/` 下剩余命中**（全部是**历史记录性质**，不是活的依赖）：

| 文件 | 性质 | 处置 |
|---|---|---|
| `scripts/_commit_msg_*.txt`（含本次） | commit message 存档 | 保留 |
| `scripts/_fill_changelog_e6/e8/e9*.py` | 历史 changelog 填充脚本，正文是当时写进 changelog 的原文 | 保留 |
| `scripts/_patch_110_settings_csrf.py` | 当天 CSRF 修复的证据脚本（已被 `2026-12-17_admin-login-csrf-duplicate-submit.md` 引用） | 保留 |
| `scripts/check_html_delivery.py` | **通用工具**，§3 关键词档案 + §7 组件档案都带过 RaccoonX | **已清理，见 §9.1 / §9.2**；保留了「为什么清空」的说明注释（含 RaccoonX 字样，属历史记录）|
| `scripts/check_js_syntax.py` | **通用工具**，docstring 引用过已删的静态 JS 路径 | **已清理，见 §9.3**（现 0 命中）|
| `scripts/check_py39_compat.py` | **通用工具**，注释拿已删源码举例 | **已清理，见 §9.4**（现 0 命中）|

**`docs/` 下剩余命中**：历史 changelog / designs / reports 里的历史性提及（按 §2 口径保留不改写）
＋ 本文档 ＋ `docs/troubleshooting.md` 的索引行。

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

### 7.1 134 dev 的 `ext_inspect_*` 孤儿表 —— **已于同日 DROP，见 §11**

RaccoonX 的表名带 `ext_inspect_` 前缀（`InspectMetric` 等是 Django **模型名**，不是表名），
134 dev 上共留有 **6 张**：

| 表 | 行数 |
|---|---|
| `ext_inspect_metric` | 86,380 |
| `ext_inspect_finding` | 124 |
| `ext_inspect_task` | 25 |
| `ext_inspect_index_advice` | 25 |
| `ext_inspect_schedule` | 0 |
| `ext_inspect_schedule_instances` | 0 |

这些表对应的 Django app 已删除，**Django 层面已不再认识它们**（不会再读写）。

> 2026-12-17 当轮获授权后已 DROP，上线记录见 §11。

### 7.2 prod 的 `archery/urls.py` 存量漂移（与本次清理无关）—— **已于同日补齐，见 §10**

prod 那份 `archery/urls.py` 比仓库少 3 行**注释**：

```
## CUSTOM-MODIFIED: DDL 跨库同步 二次开发 —— 接入 URL 路由 @ 2026-09-01 @ ...
```

代码本身（`CUSTOM_DDL_SYNC_ENABLED` 那段 include）两边**都有**，行为无差异，纯注释缺失。
属于 2026-09-01 那次改动的存量漂移。

> 2026-12-17 当轮获授权后已补齐，上线记录见 §10。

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

## 9. 第二轮补漏（提交后全仓复查发现）

第一次 commit 之后做了一次**大小写不敏感的全仓 `git grep` 复查**
（`git grep -lIi -E "sql_inspect|custom_sql_inspect|raccoonx|ext_inspect"`），
发现还有 3 处漏网 —— 都在 `scripts/` 下的**通用工具**里，其中 1 处是真 bug。

### 9.1 `scripts/check_html_delivery.py` —— 漏掉第二处 RaccoonX 档案（真 bug）

这个文件里有**两处**按文件名匹配的档案，第一轮只清了 §3 的关键词档案 `PROFILES`，
**漏了 §7 的组件档案 `COMPONENT_PROFILES`**：

```python
COMPONENT_PROFILES = {
    "raccoonx-integration-design-v2.html": { ... 13 项组件 ... },   # ← 漏改
}
```

该档案唯一的匹配文件 `raccoonx-integration-design-v2.html` 已随本次清理删除，
⇒ 档案本身已是**死代码**，但仍躺在通用工具里（且指向一个不存在的文件）。

**修法**：清空为 `{}`，所有文档统一走 `DEFAULT_COMPONENTS`（12 项）。

**行为零变化的证明**（不是"应该没问题"，是算出来的）：

```python
OLD_KEYS = ['raccoonx-integration-design-v2.html']
hits = [p for p in git ls-files if any(k in p for k in OLD_KEYS)]
→ hits = []        # 全仓 0 个文件命中该键
```

旧档案对**任何现存输入**都不会被选中 ⇒ 删除它对所有输入行为完全一致。

### 9.2 `scripts/check_html_delivery.py` —— 注释里的死引用

| 位置 | 原文 | 改后 |
|---|---|---|
| §6 注释 | 「决策已全部拍板 (2026-10-28)…(Phase 0 决策为暂不执行)」 | 去掉已删功能的日期与阶段号，保留行为说明 |
| §3 注释 | 未提 §7 也有档案 | 补一句「§7 的 COMPONENT_PROFILES 也一并清空」 |

行为不变（`PENDING_BAN` 黑名单与「待启动」白名单一个字没动）。

### 9.3 `scripts/check_js_syntax.py` —— docstring 里的死路径

docstring 用「某次真事故」解释这个脚本为什么存在，但引用的具体文件路径已随功能删除：

- 原文：「2026-10-29 RaccoonX 巡检 Phase 1: `sql/extensions/sql_inspect/static/sql_inspect/inspect.js` 的文件头误用了 Python 三引号 docstring」
- 改后：「2026-10-29 某个二次开发功能上线时, 前端一个静态 JS 文件的文件头误用了 Python 三引号 docstring」

**事故教训完整保留**（这才是脚本存在的理由），只去掉指向已删文件的死路径。

### 9.4 `scripts/check_py39_compat.py` —— 注释里的死代码示例

两处注释拿已删的 RaccoonX 源码举例（误判示例、带 BOM 误报示例），
改成通用表述，**判据正则与逻辑一个字没动**。

### 9.5 补漏后的验证

| 检查 | 结果 |
|---|---|
| `python scripts/check_py39_compat.py` | 90 个文件全 OK → `[PASS] 全部 90 个文件兼容 Python 3.9 + Django 4.2` |
| `python scripts/check_js_syntax.py` | 67 个文件全 OK → `[OK] 全部 67 个文件通过` |
| `check_html_delivery.py` 新旧版对全部 22 个已跟踪 HTML 逐个跑 | 21 个输出**逐字节相同**；第 22 个仅 stdout/stderr 交错顺序不同，内容相同 |
| 旧 `COMPONENT_PROFILES` 命中现存文件的数量 | **0**（§9.1 的计算） |
| 大小写不敏感全仓复查 | `scripts/` 下仅剩 §5.1 表里列的历史记录类文件；`check_js_syntax.py` / `check_py39_compat.py` 已 **0 命中** |

> 说明：22 个历史 HTML 全部在脚本第 55 行（`<nav>` 查找）就抛 `AttributeError` ——
> 那是**本次改动之前就存在**的行为（这些老文档不是用新交付模板生成的），
> 新旧版表现一致，与本次清理无关。

## 10. 110 prod 上线记录（`archery/urls.py` 注释补齐）

> 时间：2026-12-17 11:08 CST　授权：产品负责人当轮明确同意
> 改动范围：**1 个文件 / 3 行注释**，零代码变更、零数据库写入

### 10.1 改前比对（unified diff，仓库 → prod）

```diff
--- REPO
+++ PROD
@@ -48,7 +48,4 @@
     ]
 
-## CUSTOM-MODIFIED: DDL 跨库同步 二次开发 —— 接入 URL 路由 @ 2026-09-01 @ mavis
-## 关联设计: docs/designs/2026-09-01_ddl-sync-implementation-design.md §2
-## 库对管理 + 5 AJAX 端点 (D7+D8), 5 端点 D8 阶段 2 启用
 if getattr(settings, "CUSTOM_DDL_SYNC_ENABLED", False):  # pragma: no cover
```

⇒ 差异**只有这 3 行注释**；`CUSTOM_DDL_SYNC_ENABLED` 那段 include 两边完全相同
⇒ URLConf 解析结果不变 ⇒ 行为零变化

### 10.2 发布动作

| 步骤 | 结果 |
|---|---|
| 备份 | `/dbdata/archery_v114_c9236a0/_bak_urls_comments_20261217/urls.py`（原版 2277 B，`archery:archery`） |
| 推送 | `scripts/_deploy.py` scp → 远端 md5 `f1261013cd823c1c46340e5202098619` = 本地，**MD5 MATCH** |
| 属主 / 权限 / SELinux | 推送前后完全一致：`archery:archery`、`-rw-rw-rw-.`、`unconfined_u:object_r:unlabeled_t:s0` |
| 文件特征 | LF（crlf=0）、无 BOM —— 与仓库一致 |
| 重启 | `systemctl restart archery-v114-gunicorn` → 11:08:41 active，Main PID 39711，4 个 worker 正常 boot |
| qcluster | **未重启**（注释变更与队列无关，最小化 prod 变更面），状态 active |

### 10.3 上线后验证

| 检查项 | 结果 |
|---|---|
| `resolve("/sqlworkflow/")` | → `sql:sql.views.sqlworkflow` |
| `resolve("/gh_ost/admin_list/")` | → `ddl_gh_ost:admin_list` |
| `resolve("/gh_ost/rebuild/select/")` | → `ddl_gh_ost:rebuild_select` |
| `resolve("/gh_ost/rebuild/progress/batch/")` | → `ddl_gh_ost:rebuild_progress_batch` |
| urlpatterns 总数 | 452，其中 sql_inspect 相关 **0** |
| 运行中进程加载的 urls.py | 含 DDL 跨库同步注释 = **True**；含 sql_inspect = **False** |
| 重启后 journal 报错数 | **0** |
| 公网探测 | `/` → 302、`/login/` → 200、`/admin/login/` → 302 |
| 磁盘 md5 | `f1261013cd823c1c46340e5202098619` = 仓库 |

### 10.4 零写入证据

```
find /dbdata/archery_v114_c9236a0 -type f -newermt '2026-12-17 10:55' (排除 _bak_*/venv/logs/*.pyc)
→ 2026-12-17 11:08  archery:archery  /dbdata/archery_v114_c9236a0/archery/urls.py
```

⇒ 本次对 prod 文件系统的改动**只有 1 个文件**；数据库零写入、零 DDL / DML。

### 10.5 至此 prod 与仓库的三份关键配置全部对齐

| 文件 | 仓库 md5 | prod md5 | 状态 |
|---|---|---|---|
| `archery/settings.py` | `294b3f8b420067f3a56ba698af026ac5` | 同 | **逐字节一致** |
| `common/templates/base.html` | `b607f6b30baa85d0be9faf45eb251a0c` | 同 | **逐字节一致** |
| `archery/urls.py` | `f1261013cd823c1c46340e5202098619` | 同 | **逐字节一致**（本次） |

## 11. 134 dev 上线记录（DROP 6 张 `ext_inspect_*` 孤儿表）

> 时间：2026-12-17 11:22 CST　授权：产品负责人当轮明确同意
> 改动范围：**仅 134 dev 的 MySQL**，110 prod 零改动（prod 本来就没有这些表）

### 11.1 DROP 前的勘查（只读）

| 检查项 | 结果 |
|---|---|
| 134 dev MySQL | host=`archery` / port=3306 / MySQL **8.0.22** / 库 `archery_prod` |
| 含 inspect 的表 | **6 张**，全部 `ext_inspect_` 前缀（`ext_inspect_metric` / `finding` / `task` / `index_advice` / `schedule` / `schedule_instances`） |
| 触发器 / 视图 / 事件 | 全部 **0**（无任何逻辑依赖这些表） |
| 外键拓扑 | 5 条表内 FK + 5 条指向 `sql_instance` / `sql_users` |
| `django_migrations` 里 `sql_inspect` | 3 条迁移账本记录（**不是表**，Django 已不读该 app，保留不动） |

> ⚠️ **为什么不只删 4 张**：`ext_inspect_schedule_instances` → `ext_inspect_schedule`，
> `ext_inspect_schedule` → `ext_inspect_task`，InnoDB 不允许在子表存在时删父表
> （会直接报 `Cannot drop table ... referenced by a foreign key constraint`）。
> 且这两张本来就是同一功能的表、且为空 —— 一并删才是完整且自洽的清理。

### 11.2 DROP 前备份（可重建空表）

备份目录 `/opt/archery/prod/_dropped_inspect_tables_20261217/`：

| 文件 | 内容 |
|---|---|
| `schema.sql`（8,023 B） | 6 张表的 `CREATE TABLE`（含索引与 FK 约束）+ `SET FOREIGN_KEY_CHECKS` 包裹 |
| `counts.txt`（295 B） | DROP 前的**精确行数**（`COUNT(*)`）+ 估算行数 + 引擎 + 大小 |
| `fk_map.txt`（1,219 B） | 完整外键拓扑（子表.字段 → 父表.字段 + 约束名） |

仅结构、不含数据 —— 该功能已确认废弃且无保留需求。

### 11.3 执行

按**外键依赖顺序**（先子表后父表）逐张 DROP，全程 **不关闭 `FOREIGN_KEY_CHECKS`**：

```
DROP TABLE `ext_inspect_schedule_instances`  -> OK   (子表 → ext_inspect_schedule)
DROP TABLE `ext_inspect_finding`             -> OK   (子表 → ext_inspect_task)
DROP TABLE `ext_inspect_index_advice`        -> OK   (子表 → ext_inspect_task)
DROP TABLE `ext_inspect_metric`              -> OK   (子表 → ext_inspect_task)
DROP TABLE `ext_inspect_schedule`            -> OK   (子表 → ext_inspect_task)
DROP TABLE `ext_inspect_task`                -> OK   (父表, 最后)
```

### 11.4 DROP 后验证

| 检查项 | 结果 |
|---|---|
| 库里剩余含 inspect 的表 | **0 张** ✅ |
| 指向 inspect 表的残留外键 | **0 条** ✅ |
| 业务表 `sql_instance` 行数 | 前 4 → 后 **4** ✅ |
| 业务表 `sql_users` 行数 | 前 12 → 后 **12** ✅ |
| `manage.py check` | `System check identified no issues (0 silenced)` |
| gunicorn / qcluster | 均 **active** |
| HTTP 探测（本机 9003） | `/login/` 200；`/sqlworkflow/`、`/gh_ost/admin_list/`、`/gh_ost/rebuild/select/`、`/gh_ost/rebuild/progress/batch/` 均 302（未带 session，302 即鉴权正常） |
| 近 5 分钟 journal 报错数 | **0** |
| `django_migrations` 的 sql_inspect 记录 | 仍 3 条（未动，见 §11.1） |

### 11.5 110 prod 零改动确认（只读核对）

| 检查项 | prod 结果 |
|---|---|
| MySQL | host=`yearning` / **5.7.44-log** / 库 `archery` |
| 含 inspect 的表 | **0 张**（prod 从未部署过该 app） |
| 含 `ext_` 前缀的表 | 13 张，**全是别的功能**（`ext_ddl_ghost_task` / `ext_ddl_sync_*` / `ext_dingtalk_oa_event_log` / `ext_approval_*` / `ext_workflow_audit_external` / `ext_core_business_table` / `ext_sql_type_registry` / `ext_group_dingtalk_auditor`） |
| 指向 inspect 表的外键 | **0 条** |
| `django_migrations` 的 sql_inspect 记录 | **0 条** |

⇒ 本次 DROP **只发生在 134 dev**；110 prod 数据库零写入、零 DDL。
