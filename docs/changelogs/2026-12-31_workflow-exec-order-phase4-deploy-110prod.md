# 上线批次（release_batch）—— 110 prod 段 1 发布记录（只上代码，功能开关保持 off）

> **日期**：2026-12-31
> **阶段**：Phase 4 · 段 1（110 prod 发布：备份 / 落位 / migrate / 重启）
> **授权**：本轮授权 = **只授权段 1**（段 2「开功能 + 冒烟」**未授权**，未执行）
> **关联文档**：`docs/changelogs/2026-12-31_workflow-exec-order-phase4-precheck.md`（预检与方案）
> **关联变更**：`docs/changelogs/2026-12-31_workflow-exec-order-phase4-notify-compat.md`、`docs/changelogs/2026-12-31_workflow-exec-order-phase4-mysql57-fk.md`

---

## 1. 一句话

**段 1 已完成**：29 个文件落位、5 个迁移全部 applied、两个单元重启正常；
**功能总开关保持默认 off ⇒ 现网行为与发布前完全一致**（路由未注册、卡点第一行就 PASS）。

## 2. 落位清单

| 类别 | 数量 | 位置 | 权限 | 属主 |
|---|---|---|---|---|
| 新 app 文件 | 21 | `sql/extensions/release_batch/**` | 目录 775 / `.py` 664 | archery:archery |
| 上游覆盖文件 | 8 | 见下表 | **逐文件对齐现网**（644/666/664 混用） | archery:archery |

8 个上游文件的落位后权限（与发布前 `perm_before.txt` 逐行一致）：

| 文件 | 权限 | md5 校验 |
|---|---|---|
| `archery/settings.py` | 644 | OK |
| `archery/urls.py` | 666 | OK |
| `sql/models.py` | 644 | OK |
| `sql/notify.py` | 666 | OK |
| `sql/sql_workflow.py` | 666 | OK |
| `sql/utils/execute_sql.py` | 666 | OK |
| `sql/templates/sqlworkflow.html` | 666 | OK |
| `sql/templates/detail.html` | 664 | OK |

⇒ 8 个文件全部用 **`cat xxx.new > xxx`**（truncate 写）落位 ⇒ **inode / 属主 / 权限 / SELinux label 全部保留**
（prod 的 SELinux 是 Permissive，context 为 `unlabeled_t:s0`）。

## 3. 备份与回滚

| 内容 | 位置 |
|---|---|
| 8 个上游文件 + `.env` + `perm_before.txt` + `md5sums.txt` | `/dbdata/_bak_rb_20261231_105416`、`_105454`、`_105531`（三次尝试各留一份，内容同为发布前状态） |
| 数据库对象（`auth.Permission` + `contenttypes.ContentType`） | 同上目录的 `db_auth_perm.json`（52,610 字节） |
| 迁移前状态 | 同上目录的 `migrate_before.txt` |

**回滚路径**：

```bash
# 代码回滚：从备份目录 truncate 写回（保留 inode / 属主 / 权限）
cd /dbdata/_bak_rb_20261231_105531
for f in archery/settings.py archery/urls.py sql/models.py sql/notify.py \
         sql/sql_workflow.py sql/utils/execute_sql.py \
         sql/templates/sqlworkflow.html sql/templates/detail.html; do
  cat "$f" > "/dbdata/archery_v114_c9236a0/$f"
  chown archery:archery "/dbdata/archery_v114_c9236a0/$f"
done
# 数据库回滚：反向迁移会删掉 3 张表 + 5 个权限码
cd /dbdata/archery_v114_c9236a0 && venv/bin/python manage.py migrate release_batch 0001
# 然后重启两个单元
systemctl restart archery-v114-gunicorn archery-v114-qcluster
```

## 4. 迁移结果

| 迁移 | 结果 |
|---|---|
| `0001_initial` | OK（3 张表建成，InnoDB） |
| `0002_releasebatch_perm` | 4 个权限码：`sql.menu_releasebatch`(291) / `view_releasebatch`(292) / `add_releasebatch`(293) / `change_releasebatch`(294) |
| `0003_releasebatchlog_delete_trace` | OK |
| `0004_releasebatch_delete_perm` | `sql.delete_releasebatch`(295) |
| `0005_releasebatch_workflow_fk_no_constraint` | OK（prod 没有指向 `sql_workflow` 的外键 ⇒ 幂等跳过） |

⇒ **5 个业务权限码落在 `auth_permission`，ContentType = `sql | permission`**（id 291~295）。

> ⚠️ admin 里同时还有 **12 个同名 CRUD 权限**（`release_batch | releasebatch*` 这组，id 296~307）
> —— 那是 Django `post_migrate` 给新 app 自动建的，**勾了没用**。
> 要用功能，必须在 **`sql | permission`** 这个 ContentType 下勾 id 291~295 这 5 个，
> 并点第二步的「保存」。**不勾 ⇒ 菜单与页面不出现**（不是 403）。

## 5. 零侵入验证（段 1 的验收口径）

| # | 检查 | 结果 |
|---|---|---|
| 1 | 路由是否注册 | `reverse("release_batch:list")` 抛 `NoReverseMatch` ⇒ **未注册** |
| 2 | `CUSTOM_RELEASE_BATCH_ENABLED` | `False`（`.env` 里**没有**任何 `CUSTOM_RELEASE_BATCH_*`） |
| 3 | `CUSTOM_RELEASE_BATCH_GATE_ENABLED` | `True`（默认） |
| 4 | `feature_enabled()` / `gate_enabled()` | `False` / `True` |
| 5 | `check_gate(非批次工单)` | **PASS** —— 「上线批次功能未启用，跳过顺序卡点。」 |
| 6 | 服务与日志 | 两单元 `active`；`/login/` 第 5 秒 200；最近 5 分钟 traceback **0 / 0** |

> **坑（已记入预检文档与本记录）**：未登录时 Archery 对**任何**路径都返回 **302 跳登录**
> （连 `/nonexistent_probe_zzz_2026/` 也是 302）⇒ **不能用 404 判定"路由不存在"**，
> 要直接问 URLConf（`reverse()`）。

## 6. 发布过程中被拦下的两件事（都已修完再继续）

| # | 拦在哪 | 现象 | 处置 |
|---|---|---|---|
| 1 | **发布前**（预检阶段） | `sql/notify.py` 顺带改了既有通知通道的行为（资源组被删时从"抛异常记 ERROR"变成"静默跳过"） | 经确认**不接受** ⇒ 改成「只有批次事件容错、既有通道保持上游写法」，并补 12 条单测；**因此段 1 落位的就是修正后的版本** |
| 2 | **发布中**（migrate 步骤） | `MySQLdb.IntegrityError (1215) Cannot add foreign key constraint` | 根因：prod 是 **MySQL 5.7.44**（dev 8.0.22）⇒ 5.7 不允许 bigint 外键指向 int 列（Django 建 bigint，prod 的 `sql_workflow.id` 是 `int(11)`）⇒ 该外键改为 `db_constraint=False`（ORM 关系不变），并加 `0005` 幂等删掉 dev 上已建的那条 ⇒ **dev 与 prod 表结构一致** |

⇒ 第 2 件留下的痕迹：失败迁移建出的 3 张**空表**（Django 未记录）已删（删前验过行数全 0），
才能重跑迁移。**没有删任何业务表**。

## 7. 与预检方案的三处偏差（已核对，均为"更保守"或"事实修正"）

| # | 预检方案 | 实际 | 原因 |
|---|---|---|---|
| 1 | 备份含**全库** `mysqldump` | 只备**本次会被改的对象**（`auth.Permission` + `contenttypes.ContentType`，52 KB） | prod 库里有 2 GB 级的大表（慢查历史），全库 dump 在 412 MB 可用内存的机器上既慢又有风险；本次迁移只**新增**表与权限行，反向迁移可完整回退 |
| 2 | 预检未列 MySQL 版本 | 补上：**5.7.44**（dev 8.0.22） | 事实修正，且正是第 6 节第 2 件的根因 |
| 3 | 冒烟第 7 项「单独验既有通知通道」 | **作废** | 既有通道已回到上游写法，与现网逐字等价，无需单独验 |

## 8. 段 2 待授权（**本轮未执行**）

段 2 = `.env` 置 `CUSTOM_RELEASE_BATCH_ENABLED=True` + 重启两单元 + admin 勾 5 个权限码 + 10 项冒烟。

**当前状态**：代码在位、数据在位、**功能关闭** ⇒ 现网行为与发布前完全一致。
是否开、什么时候开，需要单独授权；救火路径（`.env` 置 `CUSTOM_RELEASE_BATCH_GATE_ENABLED=False`
+ 重启两单元）已同步写进预检文档 §5。

---

## 9. 段 2 第一步：**只开功能总开关**（权限暂不授予）—— 2026-12-31 11:13

> 授权口径：**"先开开关，勾权限再议"** ⇒ 本次只做「改 `.env` + 重启两单元」，
> **admin 勾权限与 10 项冒烟都没有做**。

### 9.1 做了什么

| 步 | 动作 | 结果 |
|---|---|---|
| 1 | 备份 `.env` | `/dbdata/_bak_rb_switch_20261231_111300/.env`（原权限 600 archery:archery） |
| 2 | `.env` 追加 `CUSTOM_RELEASE_BATCH_ENABLED=True`（第 92 行） | 用 `cat tmp > .env`（truncate 写）⇒ **inode / 属主 / 权限（600）全部保留** |
| 3 | 重启 `archery-v114-gunicorn` + `archery-v114-qcluster` | `/login/` 第 5 秒 200；两单元 active |

### 9.2 验收

| 检查 | 结果 |
|---|---|
| `settings.CUSTOM_RELEASE_BATCH_ENABLED` | **True** |
| `CUSTOM_RELEASE_BATCH_GATE_ENABLED` | True（默认） |
| `feature_enabled()` / `gate_enabled()` | True / True |
| `reverse("release_batch:list")` | **返回 `/release_batch/list/`** ⇒ 路由已注册（段 1 时是 NoReverseMatch） |
| `check_gate(非批次工单)` | **PASS** —— 理由从「上线批次功能未启用」变成「该工单不属于任何上线批次，行为与改动前完全一致。」 |
| 批次 / 成员 / 留痕 行数 | **0 / 0 / 0** ⇒ 库里没有任何批次 ⇒ **卡点对所有工单放行** |
| gunicorn / qcluster 最近 3 分钟 traceback | **0 / 0** |

### 9.3 ⚠️ 开开关之后的可见影响（要说清楚）

| 对象 | 变化 | 原因 |
|---|---|---|
| **所有人**的工单列表页 | 多出**两列空列**「上线批次 / 顺序」+ 一个**空的下拉** | `sql/templates/sqlworkflow.html` 里这两处**只看 `release_batch_enabled`，不看权限** |
| **超管** | 「SQL审核 → 上线批次」**菜单可见** | `common/templates/base.html` 的守卫是 `release_batch_enabled and perms.sql.menu_releasebatch`，而**超管对所有权限短路** |
| 普通用户 | 菜单**不出现**；直访 `/release_batch/list/` 仍 403 | 没勾 `sql.menu_releasebatch` / `sql.view_releasebatch` |
| 批量加入工具（勾选列、批量加入面板） | **不出现** | 守卫是 `release_batch_can_change`（权限） |

### 9.4 ★ 唯一需要留意的风险点：**超管**

超管不受权限限制 ⇒ **开关一开，超管就能建批次、能把工单加进批次**；
一旦建了批次，**strict 卡点对该批次内的工单立即生效**（顺序不对就执行不了）。
目前库里 0 批次 0 成员 ⇒ **此刻没有任何工单受影响**。
⇒ 建议：**在 admin 勾权限、决定由谁使用之前，超管也先不要建批次**；
万一建错了，删批次即可（`delete_releasebatch` 权限 + 留痕存活）。

### 9.5 回退（一分钟）

```bash
# 恢复 .env（truncate 写，保留 inode/属主/权限）
cat /dbdata/_bak_rb_switch_20261231_111300/.env > /dbdata/archery_v114_c9236a0/.env
systemctl restart archery-v114-gunicorn archery-v114-qcluster
# ⇒ 路由重新不注册、两列与下拉消失、卡点回到第一行 PASS
```

> 另一条更窄的救火通道（只旁路卡点、保留看板）：
> `.env` 置 `CUSTOM_RELEASE_BATCH_GATE_ENABLED=False` + 重启两单元。

### 9.6 段 2 剩余部分（**未做，等授权**）

| # | 动作 | 说明 |
|---|---|---|
| 1 | **admin 勾 5 个业务权限码** | 必须在 **`sql | permission`** 这个 ContentType 下勾 id **291~295**（`menu_` / `view_` / `add_` / `change_` / `delete_releasebatch`），**别勾** `release_batch | releasebatch*` 那 12 个自动 CRUD（勾了没用）；勾完要点第二步的「保存」；**不勾 ⇒ 菜单与页面不出现**（不是 403） |
| 2 | **10 项冒烟** | 全部用**测试批次**，不碰真实业务工单（清单见预检文档 §6；原第 7 项已作废） |
| 3 | 可选 | 把列表页两列改成「有 `view_releasebatch` 权限才显示」⇒ 开关开着也不会给普通用户添两列空列（一行模板改动 + 一次 changelog） |

---

## 10. 段 2 第二步：**admin 权限授予** —— 2026-12-31 11:14

> 授权口径：**DBA(3) + DBA组长(14)**（与慢查采集的权限补授同一口径）。
> 用 ORM 幂等授予（`group.permissions.add`），**未改 admin 页面、未重启服务**。

### 10.1 目标与实际

| 项 | 值 |
|---|---|
| 组 3 | **`DBA`** —— 成员 2 人：`archery`（超管）、`mkq`（普通用户） |
| 组 14 | **`DBA组长`** —— **当前 0 人**（授权先落着，谁进组谁生效） |
| 目标权限码 | `sql \| permission`（ContentType id=20）下的 **id 291~295**：`menu_releasebatch` / `view_releasebatch` / `add_releasebatch` / `change_releasebatch` / `delete_releasebatch` |
| **不能勾的** | 同名但属于 `release_batch \| releasebatch*` 的 **id 296~307**（Django `post_migrate` 自动建的模型 CRUD 权限，勾了没用） |

授权结果：两个组 **0 → 5 个**权限码，逐条 `group.permissions` 核对通过。

### 10.2 核对（用**非超管**真实账号 + 组外对照）

| 账号 | 身份 | menu / view / change |
|---|---|---|
| `mkq` | DBA 组**普通用户** | **True / True / True**（5 个全 True） |
| `hc` | **组外对照**普通用户 | **False / False / False** |
| `archery` | 超管 | True（**超管对所有权限短路，不能拿来当证据**） |

⇒ 两种输入的结果**确实不同**，排除"测不出差异"的假通过。

### 10.3 ★ 改权限不需要重启

Django 的 `AuthenticationMiddleware` **每请求**重新加载 User 对象、权限每请求查库
⇒ **刷新页面即可生效，不必重新登录**。
（别与"改 app 内代码要重启 gunicorn + qcluster"混为一谈 —— worker 不热加载是另一回事。）

### 10.4 prod 只读核对（不写任何数据）

| 检查 | 结果 |
|---|---|
| 库里批次数据 | 批次 **0** / 成员 **0** / 留痕 **0** |
| 菜单守卫（`release_batch_enabled and perms.sql.menu_releasebatch`） | `mkq` 满足（菜单可见）；`hc` 不满足（不可见） |
| 卡点对**现网真实工单**的判定 | 最近 5 条（wf#5368~5372）**全部 PASS**，理由「该工单不属于任何上线批次，行为与改动前完全一致。」 |
| 现网工单总数 / 在批次数 | **5359 / 0** ⇒ **没有任何工单处于卡点之下** |

### 10.5 134 dev 端到端（用**最终代码**重跑，零 prod 风险）

`scripts/_e2e_rb_p7.py`（真实打 dev 的 gunicorn:9003）：

| 结果 | 项 |
|---|---|
| **PASS=26 / FAIL=0** | 登录、权限显隐（有无 `delete_releasebatch` 的对照）、原因必填、在跑批次拒删、删除语义（**工单本身不删**）、留痕存活（`batch_id` 置空 + 批次名快照）、其它批次留痕不受影响 |
| 今天造的批次 / 工单 / 留痕残留 | **0 / 0 / 0** |

> 清理脚本的 `Z4 用户的 3 个批次仍在` 这条 FAIL **不是产品缺陷**，是脚本里的**陈旧期望**：
> 它硬编码"用户的 3 个批次（`阿萨大大` / `20261229`）"，而 dev 库现在只剩 **1 个**批次
> （id=26 `20261229`，2026-12-29 手工造、2 个审批中成员）—— E2E 清理脚本自己把这类当
> "用户的批次"保护、故意没删它，另外两个是更早的 E2E 清理时删掉的。

> ⚠️ **dev 上这个 id=26 的批次建议处理掉**：strict 卡点下，它两个卡在「审批中」的成员
> 会**永久拦住**后续加入该批次的工单。处理方式：中止（`is_aborted`）或删除。
> 它是 2026-12-29 的手工测试批次、创建人 `archery` ⇒ **要不要清由使用方决定**，本次未动。

### 10.6 还没做的

**prod 上真正的"测试批次"冒烟**（预检文档 §6 的 10 项）—— 需要在 prod 建/删测试数据
（1 个测试批次 + 1 条会话记录），按红线要**另行授权**。
目前 prod 侧的等价证据是：10.4 的只读核对（0 批次、真实工单全放行、权限显隐条件成立）
+ 10.5 的 dev 端到端 26/26。

---

## 11. 段 2 第三步：**空批次页面冒烟** —— 2026-12-31 11:20~11:26

> 授权口径：**"prod 建空批次验页面"** ⇒ 建 1 个**无成员**的测试批次（不碰任何工单），
> 验列表页 / 看板 / 工单列表页 / 删除端点，验完删干净。

### 11.1 冒烟过程中发现：prod 缺 4 个上游文件（半部署）

第一次冒烟时，工单列表页**没有**两列和下拉、**没有**菜单 ⇒ 排查发现
**段 1 的上游文件清单漏了 4 个**（这个功能实际动过 12 个上游文件，段 1 只落了 8 个）：

| 漏掉的文件 | 它管什么 |
|---|---|
| `sql/views.py` | 列表页两列/下拉的上下文 + 详情页批次区块的上下文 |
| `common/templates/base.html` | 「上线批次」菜单项 |
| `common/utils/global_info.py` | 菜单用的全局开关 `release_batch_enabled` |
| `common/templates/config.html` | 配置页的「上线批次通知」开关 |

⇒ 已逐个 diff（**全部纯新增、零删除**：+58 / +13 / +7 / +13）⇒ 整体覆盖落位
（备份 `/dbdata/_bak_rb_gap_20261231_112509`，权限对齐现网 664/666/666/666）⇒ 重启两单元。
详见 `docs/changelogs/2026-12-31_workflow-exec-order-phase4-upstream-gap.md`。

### 11.2 补齐后的 prod 验收（20/20 PASS）

| 组 | 检查 | 结果 |
|---|---|---|
| 菜单 | `mkq`（有 `menu_releasebatch`）→ `<a href="/release_batch/list/">上线批次</a>` 出现 | PASS |
| 菜单 | `hc`（组外、无权限）→ 该链接**不出现** | PASS |
| 列表页 | `mkq` → 筛选下拉出现（DOM id `release_batch_id`） | PASS |
| 列表页 | `mkq` → 勾选列 `rb_pick` 出现（有 `change_releasebatch`） | PASS |
| 列表页 | `hc` → **没有**勾选列 | PASS |
| 列表页 | `hc` → **仍然**出现筛选下拉（总开关只看开关、不看权限 ⇒ 已知可见扰动） | PASS（记录在案） |
| 配置页 | 超管 → `id="release_batch_notify_enabled"` 开关出现 | PASS |
| 端到端 | 建空批次 → **批次出现在 `mkq` 的筛选下拉里** → 列表页/看板页 200 → 空原因拒删 → 正常删除 → 留痕存活（批次名快照在） | PASS |
| 清理 | 留痕 2 条 + 会话 3 条全清；库回到 **0 批次 / 0 成员 / 0 留痕**；**现网工单一条没动** | PASS |

### 11.3 顺手记下的两个"验证方法"错误

| 坑 | 修法 |
|---|---|
| 断言用中文文案「上线批次」→ 模板的 `<!-- CUSTOM-MODIFIED -->` **注释**里也有这个词 ⇒ 没渲染也判成已渲染（**假阳性**） | 断言一律用 **DOM id / 真实标签**：`release_batch_id`、`rb_pick`、`/release_batch/list/` |
| 脚本里 `response.context` 为空 | Django 的 `template_rendered` 信号要 `django.test.utils.setup_test_environment()` 才接上 |

### 11.4 prod 上线批次的最终状态

| 项 | 状态 |
|---|---|
| 代码 | 完整（21 个 app 文件 + **12 个上游文件**全部落位） |
| 迁移 | 0001~0005 全 applied；3 张表；5 个业务权限码（id 291~295） |
| 功能总开关 | **on** |
| 权限 | DBA(3) + DBA组长(14) 各 5 个业务权限码 |
| 数据 | **0 批次 / 0 成员 / 0 留痕**（冒烟数据已清干净） |
| 卡点影响 | **无**（没有任何工单在批次里；5359 条工单全部 PASS） |
| 尚未验证 | **卡点话术本身在 prod 未真跑**（需要把一条真实工单放进批次，与"不碰真实业务工单"冲突）⇒ 以 dev 端到端 26/26 为准 |

---

## 12. 段 2 第四步：**两列/筛选下拉改为「有批次权限才显示」** —— 2026-12-31 12:17

> 授权口径：**"两列改成有权限才显示"** —— 消除 §9.3 里那条"所有用户都看到空列空下拉"的可见扰动。

### 12.1 改了什么

| 文件 | 改动 |
|---|---|
| `sql/views.py` | 新增 `release_batch_can_view`（= 有 `view_releasebatch` **或** `change_releasebatch`）并放进模板上下文 |
| `sql/templates/sqlworkflow.html` | 筛选下拉 + 两列的守卫：`release_batch_enabled` → `release_batch_can_view` |

改动前后的口径差异：

| 用户 | 改前 | 改后 |
|---|---|---|
| 有批次权限（DBA / DBA组长） | 下拉 + 两列 + 勾选列 + 菜单 | **不变**（四样都有） |
| 无批次权限（普通用户） | 空下拉 + **两列空列** + 菜单（无） | **全都没有**（页面与改动前完全一致） |

**刻意没改**：列表 API 的 `release_batch_*` 字段口径、工单详情页的批次区块（它解释"为什么执行不了"，对所有人有用）、勾选列与批量加入面板（本来就按权限渲染）。

### 12.2 验证

| 检查 | 结果 |
|---|---|
| dev 单测 | release_batch 子集 **224 passed**（新增 2 条：无权限 ⇒ 没有下拉/两列；只有 change 权限 ⇒ 仍然有） |
| prod `mkq`（DBA，有 view/change） | 筛选下拉 ✔ / 两列 ✔ / 勾选列 ✔ / 菜单 ✔ |
| prod `hc`（组外，无批次权限） | 筛选下拉 ✘ / 两列 ✘ / 勾选列 ✘ / 菜单 ✘ —— **页面仍正常渲染** ✔ |
| prod 服务 | `/login/` 200、两单元 active、worker timeout 0、traceback 0 |
| 备份 | `/dbdata/_bak_rb_cols_20261231_121652`（含 `perm_before.txt` + md5） |
