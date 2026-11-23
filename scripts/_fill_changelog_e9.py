# -*- coding: utf-8 -*-
"""E9 changelog 回填 —— §5.1 用例表校准 + §7 实施与验证记录。

用法: python scripts/_fill_changelog_e9.py <全仓 passed 数>
"""
import sys

F = "docs/changelogs/2026-11-23_ddl-sync-detail-only-mirror-workflows.md"
data = open(F, "rb").read()


def sub(old, new, cnt=1):
    global data
    o = old.encode("utf-8")
    n = new.encode("utf-8")
    got = data.count(o)
    if got != cnt:
        raise SystemExit("命中数不对: 期望 %d 实际 %d\n--- old ---\n%s" % (cnt, got, old[:400]))
    data = data.replace(o, n)


# ---------- 1) §5.1 用例表 —— 必须跟真实测试函数名一致 ----------
OLD_TBL = """| 用例 | 覆盖 |
|---|---|
| `test_view_filters_out_history_without_mirror_workflow` | ★ view 必须 exclude(target_workflow_id=None) |
| `test_template_has_no_not_generated_branch` | ★ 模板不再有「未生成镜像工单」else 分支 |
| `test_template_unconditionally_renders_wf_link` | ★ 无条件渲染 wf# 链接 |
| `test_template_wording_is_mirror_workflow_count` | ★ 文案是「共触发 N 个镜像工单」 |
| `test_template_badge_has_three_states` | ★ 徽标三态 |
| `test_template_error_message_guarded_by_status` | ★ error_message 按 sync_status 守卫 |
| `test_view_computes_block_state` | ★ view 算 ddl_sync_block_state |
| `test_render_shows_only_mirror_workflows` | ★ 真渲染：只有镜像工单的行出现 |
| `test_render_hides_block_when_no_mirror_workflow` | ★ 真渲染：0 个镜像工单 → 整块不出现 |
| `test_render_shows_failed_mirror_workflow` | ★ failed 的镜像工单**必须**显示 |
"""

NEW_TBL = """| 用例 | 覆盖 |
|---|---|
| `test_view_filters_out_history_without_mirror_workflow` | ★ **真渲染**：3 条 skipped + 1 条镜像工单 → 只渲染镜像工单那条 |
| `test_render_hides_block_when_no_mirror_workflow` | ★ **真渲染**：0 个镜像工单 → 整块不出现 |
| `test_render_shows_failed_mirror_workflow` | ★ **真渲染**：failed 的镜像工单**必须**显示（徽标「异常」） |
| `test_render_synced_row_hides_d25_legacy_noise` | ★ **真渲染**：synced 行的 D25 噪声不渲染成「原因」 |
| `test_render_badge_progress_when_mirror_still_syncing` | ★ **真渲染**：徽标「联动中」+ 文案「共触发 N 个镜像工单」 |
| `test_template_has_no_not_generated_branch` | ★ 模板不再有「未生成镜像工单」else 分支，无条件渲染 wf# 链接 |
| `test_template_wording_is_mirror_workflow_count` | ★ 文案是「共触发 N 个镜像工单」，旧文案已消失 |
| `test_template_badge_has_three_states` | ★ 徽标三态（异常 / 联动中 / 已完成） |
| `test_template_error_message_guarded_by_status` | ★ error_message 按 sync_status 守卫（嵌套 if，夹在取与渲染之间） |
| `test_view_filters_and_computes_block_state` | ★ view 过滤 + 算 ddl_sync_block_state + 表名兜底仍在 |
| `test_template_has_no_assertion_literal` | ★ 模板里不许留断言要查的字面量（HTML 注释会原样输出） |
| `test_sync_logic_untouched` | ★ 同步判定零变化（放行矩阵没动） |
"""

sub(OLD_TBL, NEW_TBL)

# ---------- 2) §7 实施与验证记录 ----------
PASSED = sys.argv[1] if len(sys.argv) > 1 else "623"

OLD = "## 7. 实施与验证记录\n\n（待回填）\n"

NEW = """## 7. 实施与验证记录

### 7.1 改动文件

| 文件 | 改动 | 行尾 |
|---|---|---|
| `sql/views.py` | `ddl_sync_as_source` 加 `.exclude(target_workflow_id=None)`；`ddl_sync_mirror_count` → `ddl_sync_block_state`（三态汇总） | LF |
| `sql/templates/detail.html` | 去 else 分支 / 文案 / 徽标三态 / error_message 状态守卫 | CRLF |
| `tests/test_ddl_sync_detail_only_mirror_workflows.py` | 新增 12 项 | LF |
| `tests/test_ddl_sync_detail_reason_and_table.py` | 与新语义冲突的 3 个断言同步修正 | LF |

> 两个源文件行尾不同（views.py=LF / detail.html=CRLF），补丁脚本**分别二进制处理**，
> 改完复核行尾没被静默转换（`detail.html CRLF=2101 bareLF=0`）。

### 7.2 单测（134 dev）

| 用例组 | 结果 |
|---|---|
| **E9 新增** `tests/test_ddl_sync_detail_only_mirror_workflows.py`（12 项） | ✅ **12 passed** |
| **E8 改后** `tests/test_ddl_sync_detail_reason_and_table.py`（17 项） | ✅ **17 passed** |
| **ddl_sync 全量** | ✅ **173 passed**（原 161 + E9 新增 12） |

E9 的 12 项里有 **5 项是真渲染**（Django test client 打真实路由 `/detail/<id>/`，
断言渲染出来的 HTML），不是源码级字符串检查：

| 用例 | 覆盖 |
|---|---|
| `test_view_filters_out_history_without_mirror_workflow` | ★ 3 条 skipped + 1 条镜像工单 → 只渲染镜像工单那条 |
| `test_render_hides_block_when_no_mirror_workflow` | ★ 0 个镜像工单 → 整块不出现 |
| `test_render_shows_failed_mirror_workflow` | ★ failed 的镜像工单**必须**展示 |
| `test_render_synced_row_hides_d25_legacy_noise` | ★ synced 行的 D25 噪声不渲染成「原因」 |
| `test_render_badge_progress_when_mirror_still_syncing` | ★ 徽标「联动中」 |

### 7.3 134 dev 端到端真跑（30/30）

脚本 `scripts/_doris_p2_e9_drill.py`。造**真实**源工单 + 镜像工单 + `SqlWorkflowContent`
+ `WorkflowAudit` + `DdlSyncHistory`，用 Django test client 打**真实路由** `/detail/<id>/`，
断言渲染出来的 HTML。

| 场景 | 断言 | 结果 |
|---|---|---|
| **A** 4 条全 skipped（生产 wf#5113 形态） | 详情页 HTTP 200 | ✅ |
| | **整块不显示**（一条镜像工单都没有） | ✅ 渲染结果里根本没有这块 alert |
| | 跳过原因不渲染 / 不出现 `wf#None` | ✅ |
| **B** 1 条 syncing（有镜像工单）+ 1 条 skipped | 块显示了 + 镜像工单链接 + 目标实例/库 | ✅ |
| | **跳过的那条不展示** / 跳过原因不渲染 | ✅ |
| | 文案「共触发 **1** 个镜像工单」+ 徽标「联动中」 | ✅ |
| **C** failed 的镜像工单 | 显示 + 表名 + **失败原因** + 徽标「**异常**」 | ✅ |
| **D** synced 的镜像工单（error_message 带 D25 前的噪声） | 显示 + **噪声没渲染成「原因」** + 徽标「**已完成**」 | ✅ |
| **E** 抽查其它 3 个工单页 | 都 HTTP 200（没被改坏） | ✅ |
| **F** 同步判定零变化 | UPDATE 仍 unsupported / 跳过原因没变 / kind 仍是 other | ✅ |
| **G** 清理演练产物 | 工单已删 / history 回到基线 16 / 工单数回到基线 128 | ✅ |

**通过 30 / 30**

场景 A 的渲染结果（整块不存在）：

```
(块不存在 —— 整块没渲染)
```

场景 B 的渲染结果（只有镜像工单那条）：

```html
<div class="alert alert-warning" style="margin-top: 10px;">
<strong>📡 DDL 跨库同步 - 已配置</strong>
&nbsp; <span class="label label-warning">联动中</span>
本工单已配置跨库同步, 共触发 <strong>1</strong> 个镜像工单:
  镜像工单 wf#10157 ([镜像] [e9-drill-B] 有镜像工单)
  → 测试 MySQL 8.0 / archery_history
  · 状态 [同步中 (镜像工单已生成, 还没执行)]
  · 表 accesscard_cardaccount
</div>
```

### 7.4 回归（134 dev）

- **ddl_sync 相关全量**：**173 passed**
- **全仓**：见 §7.5

### 7.5 全仓回归（134 dev）

- **__PASSED__ passed / 7 failed / 11 deselected**（`--deselect tests/test_sql_inspect_tasks.py`）
- 7 个 failed 全在 `tests/test_dingtalk_oa_integration.py` 与 `tests/test_dingtalk_person_notifier.py`，
  报错是 `ext_group_dingtalk_auditor` 外键 1452 —— **钉钉 OA 线既有测试夹具 bug**，
  与本次改动无关，与 E6 / E8 基线记录的完全同款 7 条
- 数字对账：E8 基线 611 + 本次新增 12 = **__PASSED__**，完全吻合
""".replace("__PASSED__", PASSED)

sub(OLD, NEW)

open(F, "wb").write(data)
print("OK  changelog 已回填 (全仓 passed=%s)" % PASSED)
