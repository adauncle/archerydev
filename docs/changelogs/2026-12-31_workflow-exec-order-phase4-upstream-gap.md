# 上线批次 Phase 4 —— 预检漏了 4 个上游文件（prod 上「半部署」状态的补齐）

> **日期**：2026-12-31
> **阶段**：Phase 4 · 段 2（功能已开）—— 页面级冒烟时**发现**的部署缺口
> **关联文档**：`docs/changelogs/2026-12-31_workflow-exec-order-phase4-precheck.md`（预检与方案）、`docs/changelogs/2026-12-31_workflow-exec-order-phase4-deploy-110prod.md`（发布记录）

---

## 1. 症状

在 prod 上做「空批次页面冒烟」时发现：

| 表现 | 实际 |
|---|---|
| `/release_batch/list/`（批次列表页） | **正常**（app 自带模板） |
| `/release_batch/detail/<id>/`（看板） | **正常** |
| 卡点判定 | **正常**（`sql_workflow.py` / `execute_sql.py` 已部署） |
| 工单列表页的「上线批次」筛选下拉 + 两列 | **没有** |
| 工单列表页的勾选列 / 批量加入面板 | **没有** |
| 「SQL审核 → 上线批次」菜单 | **没有** |
| 工单详情页的批次区块 | **不显示** |
| 配置页的「上线批次通知」开关 | **没有** |

⇒ app 本身能跑、卡点能拦，但**所有"入口"和"上下文"都没接上** ⇒ prod 处于**半部署**状态。

## 2. 根因：预检的「上游文件清单」是自定的，漏了 4 个

这个功能实际动过 **12 个上游文件**，段 1 只落位了 **8 个**：

| # | 上游文件 | 段 1 是否落位 | 它管什么 |
|---|---|---|---|
| 1 | `archery/settings.py` | 已落位 | app 注册 + 两个开关 |
| 2 | `archery/urls.py` | 已落位 | 路由注册 |
| 3 | `sql/models.py` | 已落位 | 5 个权限码 |
| 4 | `sql/notify.py` | 已落位 | 批次事件通知 |
| 5 | `sql/sql_workflow.py` | 已落位 | 人工执行卡点 + 列表接口 |
| 6 | `sql/utils/execute_sql.py` | 已落位 | 定时/队列卡点 |
| 7 | `sql/templates/sqlworkflow.html` | 已落位 | 列表页两列 + 下拉 + 勾选面板 |
| 8 | `sql/templates/detail.html` | 已落位 | 详情页批次区块 |
| **9** | **`sql/views.py`** | **漏了** | **列表页上下文 + 详情页区块上下文** |
| **10** | **`common/templates/base.html`** | **漏了** | **「上线批次」菜单项** |
| **11** | **`common/utils/global_info.py`** | **漏了** | **菜单用的全局开关 `release_batch_enabled`** |
| **12** | **`common/templates/config.html`** | **漏了** | **配置页的通知开关** |

**为什么会漏**：预检做的是「把**我自定的** 8 个文件逐行 diff」——
清单是凭印象列的，而"这个功能到底动过哪些上游文件"这件事**应该从本地枚举**。

### ★ 方向搞反的坑

我一度用"在 prod 全库 grep `release_batch|RELEASE_BATCH|releasebatch|check_gate`"来找缺口 ——
但这个方向**只能找到已经部署了的文件**（因为 prod 上已部署的文件才含这些字符串），
**证明不了"没有遗漏"**。缺口要用 **本地枚举 ∩ prod 缺失** 来算：

```bash
# 本地：这个功能动过的全部上游文件（排除 app 自身）
git grep -l -E "release_batch|RELEASE_BATCH|releasebatch" -- archery common sql dashboard sql_api \
  | grep -v "^sql/extensions/release_batch/"
```

## 3. 修法

对 4 个漏掉的文件**逐个 diff**（prod 现网 vs 本地），确认差异**全是本功能的纯新增、零删除、零无关改动**：

| 文件 | 差异 | 处置 |
|---|---|---|
| `sql/views.py` | **+58 / -0**（4 处：列表页上下文块 + 详情页上下文块 + 配置页 sys_config 注入 + 2 个 context 键） | 整体覆盖 |
| `common/templates/base.html` | **+13 / -0**（菜单项） | 整体覆盖 |
| `common/utils/global_info.py` | **+7 / -0**（菜单开关） | 整体覆盖 |
| `common/templates/config.html` | **+13 / -0**（通知开关） | 整体覆盖 |

落位方式与段 1 相同：先备份（`/dbdata/_bak_rb_gap_20261231_112509`，含 `perm_before.txt` + md5）
⇒ `cat xxx.new > xxx`（truncate 写，保留 inode / 属主 / 权限 / SELinux label）
⇒ 权限**逐文件对齐现网**（664 / 666 / 666 / 666）⇒ 重启 gunicorn + qcluster。

## 4. 验证（prod，20/20 PASS）

| 组 | 检查 | 结果 |
|---|---|---|
| 菜单 | `mkq`（有 `menu_releasebatch`）页面出现 `<a href="/release_batch/list/">上线批次</a>` | PASS |
| 菜单 | `hc`（组外、无权限）页面**没有**该链接 | PASS |
| 列表页 | `mkq` 出现筛选下拉（DOM id `release_batch_id`） | PASS |
| 列表页 | `mkq` 出现勾选列（`rb_pick`，有 `change_releasebatch`） | PASS |
| 列表页 | `hc` **没有**勾选列 | PASS |
| 列表页 | `hc` **仍然**出现筛选下拉（总开关只看开关、不看权限 ⇒ 已知可见扰动） | PASS（记录在案） |
| 配置页 | 超管页面出现 `id="release_batch_notify_enabled"` 开关 | PASS |
| 端到端 | 建空批次 → **批次出现在 `mkq` 的筛选下拉里** → 列表页/看板页 200 → 空原因拒删 → 正常删除 → 留痕存活（批次名快照在） | PASS |
| 清理 | 留痕行 2 条、会话 3 条全部清掉；库回到 **0 批次 / 0 成员 / 0 留痕**；**现网工单一条没动** | PASS |

## 5. 顺带修掉的两个"验证方法"错误

| 坑 | 症状 | 修法 |
|---|---|---|
| **断言标记用了中文文案** | 模板里 `<!-- CUSTOM-MODIFIED: 上线批次… -->` 注释中就有"上线批次" ⇒ 没渲染也判成"已渲染"，**假阳性** | 改用 **DOM id / 真实标签**：`<select id="release_batch_id"`、`rb_pick`、`<a href="/release_batch/list/">上线批次</a>` |
| 脚本里拿不到 `response.context` | `response.context` 为空 | Django 的 `template_rendered` 信号只在 `django.test.utils.setup_test_environment()` 之后才接上 ⇒ 脚本里要手动调 |

另外：prod 的 `ALLOWED_HOSTS` 是 `['localhost','127.0.0.1','172.20.2.110','172.20.2.134','prodarchery.ahggwl.com']`
（**不含 `testserver`**）⇒ 测试客户端要用 `override_settings(ALLOWED_HOSTS=["*"])`，否则一律 400。

## 6. 遗留

| 项 | 说明 |
|---|---|
| `hc` 等无权限用户会看到空的下拉 + 两列 | 总开关开着就会渲染（守卫只看开关）。要消除：把两列/下拉的守卫改成「开关 **且** 有 `view_releasebatch` 权限」（一行模板改动 + 一次 changelog） |
| 其它模块的同类缺口 | 本次暴露的是"清单靠人列会漏"。⇒ 以后任何"把一个功能落到 prod"的任务，**上游文件清单一律从本地 `git grep` 枚举**，不要凭印象 |
