# 上线批次（release_batch）—— 110 prod 只读预检 + 发布方案

> **日期**：2026-12-31
> **阶段**：Phase 4（110 prod 发布）—— **预检与方案已出，尚未执行任何状态变更**
> **关联规划**：`docs/designs/2026-12-18_workflow-exec-order-dev-plan.md`（唯一权威来源）
> **关联设计**：`docs/designs/2026-12-18_workflow-exec-order-design.md`
> **本轮授权范围**：**只读预检 + 出方案**。发布本身（备份 / 落位 / migrate / 重启 / 开开关）需另行逐项授权

---

## 1. 摘要

prod 侧**全新部署**（`release_batch` 的目录、表、权限码、路由、开关，prod 上一条都没有）。

8 个上游文件与本地的差异**已逐行核对完毕**，结论：
**全部可以整体覆盖**（与慢查采集那次不同 —— 那次 `settings.py` / `models.py` 因本地领先且 prod 缺 app，必须手术式插入；这次本地相对 prod 只有 release_batch 的改动）。

**Phase 0 留下的「`sql` app 迁移漂移」在 prod 侧自动消解** —— prod 库**根本没有 `sqlexportworkflow` 表**，
既不用补迁移、也不用清理。

发布方案采**两段式**：第一段只上代码（不写任何开关 ⇒ 行为与现在完全一致），
第二段才开功能开关并冒烟。任何一段都能单独回滚。

---

## 2. 只读预检结论

### 2.1 运行环境（与 dev 一致，无版本障碍）

| 项 | prod 现状 |
|---|---|
| Python | **3.9.10** |
| Django / DRF / paramiko | 4.2.30 / 3.16.1 / 5.0.0 |
| **MySQL** | **5.7.44**（134 dev 是 **8.0.22**）—— ★ 见 §8 与 `docs/changelogs/2026-12-31_workflow-exec-order-phase4-mysql57-fk.md` |
| gunicorn | `-w 4 --worker-class gthread --threads 8 -b 0.0.0.0:9123 --timeout 120` |
| qcluster | `venv/bin/python manage.py qcluster` |
| 单元 | `archery-v114-gunicorn` / `archery-v114-qcluster`，均 `User=archery`、`WorkingDirectory=/dbdata/archery_v114_c9236a0`、`EnvironmentFile=.env` |
| 状态 | 两个单元均 **active** |

### 2.2 迁移现状

| app | 已应用 |
|---|---|
| `sql` | `0001_initial` … `0009_v0_slowquery_collect_perm`（另有 `0001_dingtalk_oa_audit_driver`，**磁盘上无对应文件**，属既有孤儿记录，不影响迁移执行 —— 2026-12-30 已在 prod 实跑过 `migrate sql 0009`） |
| `slowquery_analyzer` | `0001_initial` … `0004_slowquery_collect_task` |
| **`release_batch`** | **无**（app 目录在 prod 上都不存在） |

`release_batch` 四个迁移的依赖链在 prod 上**完整可解**：

```
release_batch.0001_initial ──依赖──▶ sql.0008_v0_slowquery_analyzer_perm   （prod 已有 ✓）
release_batch.0002_releasebatch_perm ──▶ 0001 + sql.0008
release_batch.0003_releasebatchlog_delete_trace ──▶ 0002
release_batch.0004_releasebatch_delete_perm ──▶ 0003 + sql.0008
```

### 2.3 ★ 迁移漂移判定（Phase 0 §6.1 留的账 —— 在 prod 侧不存在）

| 检查 | prod 结果 |
|---|---|
| `sqlexportworkflow` 表 | **不存在** |
| `sqlexportworkflow.group_id` 列 | 不存在 |
| `sqlexportworkflow.group_name` 列 | 不存在 |
| `release_batch%` 相关表 | 无 |

⇒ dev 上那个「列是 10 月手工脚本入库、迁移状态从未记录」的漂移，**prod 上根本没有对应对象**。
⇒ **不需要补迁移，也不需要清理**，Phase 0 §6.1 的遗留项在 prod 侧自动消解。

### 2.4 全新性核对（prod 上一个都不存在）

| 检查 | 结果 |
|---|---|
| `sql/extensions/release_batch/` 目录 | 不存在 |
| `release_batch*` 表 | 不存在 |
| `releasebatch` 权限码 | 不存在 |
| `archery/urls.py` 里的 `release_batch` 路由 | 不存在 |
| 8 个上游文件里 `release_batch / RELEASE_BATCH / releasebatch / check_gate` 命中数 | **全部 0** |
| prod `.env` 里的 `CUSTOM_RELEASE_BATCH_*` | **一行都没有** |

### 2.5 ⚠️ 属主与权限：8 个文件**各不相同**，落位时必须逐文件对齐

| 文件 | 现网属主 | 现网权限 |
|---|---|---|
| `archery/settings.py` | archery:archery | **644** |
| `archery/urls.py` | archery:archery | **666** |
| `sql/models.py` | archery:archery | **644** |
| `sql/notify.py` | archery:archery | **666** |
| `sql/sql_workflow.py` | archery:archery | **666** |
| `sql/utils/execute_sql.py` | archery:archery | **666** |
| `sql/templates/sqlworkflow.html` | archery:archery | **666** |
| `sql/templates/detail.html` | archery:archery | **664** |

⇒ **不能一刀切 664**，也不能用 `mv`（会换 inode / 属主 / SELinux label）⇒ 仍用
`cat xxx.new > xxx`（truncate 写，保留 inode / 属主 / 权限 / label），再 `chown archery:archery` 校正属主。
新 app 的目录按现网约定 775、`.py` 按 664。

---

## 3. 8 个上游文件的差异核对（prod 现网 vs 本地仓库）

> **⚠️ 本节已于 2026-12-31 更正**：这个功能实际动过 **12 个上游文件**，下面的 8 个清单**漏了 4 个**
> （`sql/views.py` / `common/templates/base.html` / `common/utils/global_info.py` / `common/templates/config.html`），
> 导致 prod 一度处于「半部署」状态（app 能跑、卡点能拦，但菜单/两列/详情页区块全没有）。
> 漏因与修法见 `docs/changelogs/2026-12-31_workflow-exec-order-phase4-upstream-gap.md`；
> 正确做法是**从本地枚举**（`git grep -l -E "release_batch|RELEASE_BATCH|releasebatch" -- archery common sql dashboard sql_api`）。
>
> | # | 上游文件 | 差异 | 性质 | 处置 |
> |---|---|---|---|---|
> | 9 | `sql/views.py` | +58 / -0 | 列表页上下文 + 详情页区块上下文 + 配置页 sys_config 注入 | **段 2 补落位** |
> | 10 | `common/templates/base.html` | +13 / -0 | 「上线批次」菜单项 | **段 2 补落位** |
> | 11 | `common/utils/global_info.py` | +7 / -0 | 菜单用的全局开关 | **段 2 补落位** |
> | 12 | `common/templates/config.html` | +13 / -0 | 配置页通知开关 | **段 2 补落位** |

下表是**段 1 实际落位的 8 个文件**的差异核对：

| 文件 | prod 行数 | 本地行数 | +行 | -行 | 差异性质 | 处置 |
|---|---|---|---|---|---|---|
| `archery/settings.py` | 772 | 796 | 24 | **0** | 纯新增：`INSTALLED_APPS` 注册 + 两个开关 | 整体覆盖 |
| `archery/urls.py` | 77 | 92 | 15 | **0** | 纯新增：`include("release_batch/")` | 整体覆盖 |
| `sql/models.py` | 1596 | 1612 | 16 | **0** | 纯新增：5 个权限码 | 整体覆盖 |
| `sql/notify.py` | 636 | 781 | 160 | **15** | 纯新增（批次事件支持）+ 3 处 webhook 取值改为**按事件类型分叉**（既有路径 == 上游写法，见 §4.1） | 整体覆盖 |
| `sql/sql_workflow.py` | 619 | 688 | 69 | **0** | 纯新增：拦截点① + 列表页两列/筛选 | 整体覆盖 |
| `sql/utils/execute_sql.py` | 128 | 249 | 125 | **4** | `else:` 去掉 + 缩进调整（见 §4.2） | 整体覆盖 |
| `sql/templates/sqlworkflow.html` | 369 | 772 | 403 | **0** | 纯新增：两列 + 勾选列 + 批量加入面板 | 整体覆盖 |
| `sql/templates/detail.html` | 125391 B | — | 84 | **0** | 纯新增：详情页批次区块 | 整体覆盖 |

新增 app 本身：21 个文件（骨架 5 + service 6 + 模板 2 + 迁移 4 + `urls_for_tests.py`）。

> **对比慢查采集那次**：那次的 `settings.py` / `models.py` 本地比 prod 领先且 prod 缺对应 app，
> 整体覆盖会让 `INSTALLED_APPS` 指向不存在的模块 ⇒ 必须手术式插入。
> **这次本地相对 prod 只有 release_batch 的改动**（6 个文件 -0 行、2 个文件为等价重构）
> ⇒ **可以整体覆盖**。

---

## 4. 两处「改既有逻辑」的逐条核对结论

### 4.1 `sql/notify.py`：既有路径**已回到上游写法**，只有批次事件容错

> **本节结论于 2026-12-31 修正** —— 详见
> `docs/changelogs/2026-12-31_workflow-exec-order-phase4-notify-compat.md`。

**取值位置更正**：webhook 的取值在**各通道自己的 `send()`** 里（钉钉群 / 飞书群 / 企微群各一份），
**不在** `Notifier.__post_init__` 里（上一版预检文档此处描述有误）。

prod 现网（上游）三处都是**急切 + 抛异常**：

```python
dingding_webhook = ResourceGroup.objects.get(
    group_id=self.audit.group_id
).ding_webhook
```

Phase 2 曾把这三处统一改成容错写法（`filter().first()` + 静默跳过），
**顺带把既有通知通道的行为也改了** —— 资源组被删时，既有工单的通知从
「抛 `DoesNotExist` ⇒ `auto_notify` 记一条 ERROR」变成「静默跳过（不记错）」。

**经确认不接受这个改变**，已改回按事件类型分叉（收进 `Notifier.group_webhook()`）：

| 事件类型 | 取值写法 | 资源组已被删时 |
|---|---|---|
| **既有工单事件** | `ResourceGroup.objects.get(group_id=self.audit.group_id)` —— **与上游逐字等价** | 抛 `DoesNotExist` ⇒ 记 ERROR（**上游原行为**） |
| **批次事件** | `ResourceGroup.objects.filter(group_id=...).first()` | 静默跳过（批次事件的 `group_id` 可能为 0 或指向已删资源组） |

⇒ 相对 prod 现网，`sql/notify.py` 的差异**只剩新增**（批次事件支持），
**不再有任何「既有逻辑被改」的部分** ⇒ **prod 冒烟不必再单独验既有通知通道**
（原冒烟清单第 7 项随之作废，见 §6）。

`__post_init__` 的其余部分已逐字核对：既有的 4 段校验逻辑（互斥检查、缺参报错、
`workflow` 反查 `audit`、`My2SqlResult` 兜底、`sys_config` 兜底）**内容一字未改**，
只是整体包进了 `else:` 分支（批次事件走 `if` 分支）。

### 4.2 `sql/utils/execute_sql.py`：`else:` 去掉 —— 判定为**语义等价**

prod 现网：

```python
    with transaction.atomic():
        workflow_detail = SqlWorkflow.objects.select_for_update().get(id=workflow_id)
        if workflow_detail.status not in ["workflow_queuing", "workflow_timingtask"]:
            raise Exception("工单状态不正确，禁止执行！")
        # 将工单状态修改为执行中
        else:
            SqlWorkflow(id=workflow_id, status="workflow_executing").save(
                update_fields=["status"]
            )
```

本地版：把 `else:` 去掉，卡点判定插在状态校验之后、`save()` 之前；`save()` 仍**在
`transaction.atomic()` 块内**（缩进 8 空格 = 事务块内），只是从 12 空格去缩进到 8。

⇒ `if` 分支要么 `raise`、要么 `return`，所以「去掉 else」**不改变任何执行路径**；
`save()` 仍在同一事务里 ⇒ **语义等价，无风险**。

### 4.3 卡点插在核心执行路径上（固有风险，已被设计覆盖）

两个拦截点都在**所有工单**的执行路径上：

| 拦截点 | 位置 | 说明 |
|---|---|---|
| ① 人工 | `sql/sql_workflow.py::execute` | 插在 `mode` 分支**之前** ⇒ `auto` / `manual` **同拦** |
| ② 定时/队列 | `sql/utils/execute_sql.py::execute` | 插在 `select_for_update()` + 状态校验之后、置 `workflow_executing` 之前 |

**已有三层安全网**：

1. **零侵入**：第一步先判「这个工单在不在批次里」，不在批次直接 `PASS`；
2. **fail-open**：卡点判定自身出错 ⇒ **放行**并记 ERROR 日志（不拦任何工单）；
3. **总开关**：`CUSTOM_RELEASE_BATCH_ENABLED`（默认 **off**）⇒ off 时 `check_gate` 第一行就 `PASS`。

⇒ **总开关 off 时，整个功能对现网零影响** —— 这也是发布方案第一段"只上代码不开功能"的基础。

---

## 5. 发布方案（两段式，每段独立可回滚）

> **执行状态（2026-12-31）**：**段 1 已执行完毕**（备份 / 落位 / migrate / 重启），
> 功能总开关仍为 off ⇒ 现网行为与发布前完全一致；段 2 未执行（待授权）。
> 实际执行记录、备份位置、回滚路径、与本方案的偏差，见
> `docs/changelogs/2026-12-31_workflow-exec-order-phase4-deploy-110prod.md`。
> 下表保留为**方案原文**。

### 段 1 · 只上代码（功能保持关闭 ⇒ 行为与现在完全一致）

| 步 | 动作 | 验证 | 回滚 |
|---|---|---|---|
| 1.1 | **备份**：8 个上游文件 + `.env` + 全库 `mysqldump`（gzip），单独目录并留 md5 | 备份文件数与大小核对 | — |
| 1.2 | 落位 **21 个新 app 文件**（`sql/extensions/release_batch/`）+ 目录 775 / `.py` 664 | 文件数与大小与本地一致 | 删目录 |
| 1.3 | 落位 **8 个上游文件**：`cat xxx.new > xxx`（truncate 写，保留 inode/属主/权限/label）→ `chown archery:archery` → `chmod` **逐文件对齐现网**（644/666/664 混用） | 每个文件 `stat` 与现网权限一致 | 从备份还原 |
| 1.4 | **`.env` 不写任何 `CUSTOM_RELEASE_BATCH_*`** ⇒ 总开关走默认 `False` | `grep CUSTOM_RELEASE_BATCH .env` 为空 | — |
| 1.5 | **migrate**：`manage.py migrate release_batch`（只跑这个 app 的 4 个迁移） | `showmigrations release_batch` 4 条全 `[X]`；3 张表建成；5 个权限码建成 | `migrate release_batch 0001`（reverse 会删表 + 删权限行） |
| 1.6 | **重启 gunicorn + qcluster**（app 内代码 + 模板都改了，worker 不热加载、模板走 cached loader） | 第 5 秒 `/login/` = 200；两个单元 active；日志无 traceback | 重启回上一版文件 |
| 1.7 | **零侵入验证**：总开关 off ⇒ 批次路由**不应**注册（`/release_batch/list/` 应 404）、工单列表页**不应**出现批次两列、正常工单执行**不应**被拦 | 三项逐条断言 | — |

⇒ 段 1 结束时，**现网行为与发布前完全一致**，只有数据库多了 3 张空表和 5 条未授权的权限码。

### 段 2 · 开功能并冒烟

| 步 | 动作 | 验证 |
|---|---|---|
| 2.1 | `.env` 追加 `CUSTOM_RELEASE_BATCH_ENABLED=True`（`CUSTOM_RELEASE_BATCH_GATE_ENABLED` 保持默认 **on**） | 备份 `.env` |
| 2.2 | 重启 gunicorn + qcluster | `/login/` 200、两单元 active |
| 2.3 | **admin 勾权限**（5 个）：`menu_releasebatch` / `view_releasebatch` / `add_releasebatch` / `change_releasebatch` / **`delete_releasebatch`** | 在 `sql \| permission` 这个 ContentType 下勾 —— 别勾到 `release_batch \| releasebatch` 那组 CRUD 权限（那个没用） |
| 2.4 | **冒烟**（见 §6） | 全部通过 |

### 段 2 之后的常态运行

- 卡点生效 ⇒ 生产上工单执行顺序开始受批次约束；
- **救火路径**（写进 runbook）：

```bash
# 生产上卡点误拦 ⇒ 一键旁路（不改代码、不发版）
# ① .env 里 CUSTOM_RELEASE_BATCH_GATE_ENABLED=False
# ② 重启 gunicorn 与 qcluster
# ③ 批次数据保留；恢复后改回 True 再重启
```

---

## 6. prod 冒烟清单（全部用**测试批次**，不碰真实业务工单）

| # | 项 | 期望 |
|---|---|---|
| 1 | `/release_batch/list/` 可打开 | 200，空列表不报错 |
| 2 | 新建一个测试批次 | 成功；列表出现该批次 |
| 3 | 批次详情页（看板）可打开 | 200，区块正常渲染 |
| 4 | 工单列表页 | 出现「所属批次 / 批次顺序」两列 + 批次筛选下拉 |
| 5 | 菜单 | 「SQL审核 → 上线批次」出现（Phase 3 已把菜单从 SQL优化 移到 SQL审核） |
| 6 | **卡点话术**（用测试批次 + 测试工单） | 错序工单被执行时**被拦**，提示写明「该先执行 wf#xxx」 |
| 7 | ~~既有通知通道~~ | **已作废**（2026-12-31 修正后，既有通知通道与上游逐字等价，见 §4.1 ⇒ 无需单独验） |
| 8 | **正常工单执行**（非批次工单） | **不受影响**，照常执行 |
| 9 | 清理测试批次 | 删除成功；`release_batch_log` 留痕存活（`batch` 置 `SET_NULL` + `batch_name` 快照） |
| 10 | 日志 | gunicorn / qcluster 无 traceback、无卡点判定异常 |

---

## 7. 授权点清单（生产状态变更，逐项授权）

| # | 动作 | 风险 | 建议 |
|---|---|---|---|
| A | 备份（文件 + `.env` + 全库 dump） | 极低 | 可先做 |
| B | 落位 21 个新 app 文件 | 低 | |
| C | 落位 8 个上游文件（覆盖既有逻辑） | **中** | 逐文件核对 diff 已完成 |
| D | `manage.py migrate release_batch`（建 3 表 + 5 权限码） | 低 | 纯新增，可 reverse |
| E | 重启 gunicorn + qcluster | 低 | 有现成回滚路径 |
| F | `.env` 置 `CUSTOM_RELEASE_BATCH_ENABLED=True` + 重启 | **中**（卡点开始生效） | 段 2 单独授权 |
| G | admin 勾 5 个权限码 | 低 | 可由用户手动做 |

---

## 8. 遗留与风险

| 项 | 说明 |
|---|---|
| `sql/notify.py` 行为改变 | **已关闭**（2026-12-31 修正）—— 既有通知通道回到上游写法，只有批次事件容错；原冒烟第 7 项随之作废。详见 `docs/changelogs/2026-12-31_workflow-exec-order-phase4-notify-compat.md` |
| 205 上的脚本无版本管理 | 与慢查采集同一个问题（`/dbdata/scripts` 无 `.git`），建议后续纳入版本管理 |
| prod 内存 | available 412MB 的遗留项未处理，与本次发布无关，但发布后建议重新观察 |
| 批次数据无 prod 验证 | 「卡点话术」只在 dev 验过；prod 冒烟用的是测试批次，**不碰真实业务工单** |
