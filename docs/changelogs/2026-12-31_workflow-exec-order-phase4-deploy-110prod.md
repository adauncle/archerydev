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
