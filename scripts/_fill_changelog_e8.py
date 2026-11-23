# -*- coding: utf-8 -*-
"""回填 E8 changelog 的验证结果 (§5) + 追加 §7 关联文件补充。"""
import io

P = "docs/changelogs/2026-11-23_ddl-sync-detail-reason-and-table.md"

OLD = """## 5. 验证

### 5.1 单测（134 dev）

### 5.2 134 dev 端到端真跑

### 5.3 回归
""".encode("utf-8")

NEW = """## 5. 验证

### 5.1 单测（134 dev）

新增 `tests/test_ddl_sync_detail_reason_and_table.py`（17 项），全过：

| 用例 | 覆盖 |
|---|---|
| `test_extract_table_from_update` | ★ UPDATE 表名解析 |
| `test_extract_table_from_update_with_schema` | 带 schema / 反引号 |
| `test_extract_table_from_drop` | DROP TABLE 表名解析 |
| `test_extract_table_from_insert` | INSERT / REPLACE INTO 表名解析 |
| `test_extract_table_from_create` | CREATE TABLE 表名解析 |
| `test_extract_table_returns_empty_for_unknown` | 认不出就返空 |
| `test_loose_mode_recovers_table_from_dirty_history` | ★ loose 模式能从历史脏数据捞回表名 |
| `test_doris_branch_now_fills_table_for_update` | ★ 生产 wf#5113 的 4 条 UPDATE 表名全解析出来 |
| `test_doris_branch_update_still_not_supported` | ★ 同步判定零变化（仍 unsupported） |
| `test_doris_branch_delete_and_add_column_unchanged` | DELETE / ADD COLUMN 行为不变 |
| `test_doris_branch_alter_still_fills_table` | ALTER 表名提取没被改坏 |
| `test_mysql_route_alter_extraction_unchanged` | MySQL 路线一行未动 |
| `test_template_renders_real_reason` | ★ D1：模板必须渲染 error_message |
| `test_template_branches_on_target_workflow` | ★ D2：必须按 target_workflow 有无分支 |
| `test_template_counts_mirror_workflows_separately` | ★ D3：文案区分两种计数 |
| `test_template_has_no_wf_none_literal` | ★ 模板里不许留 `wf#None` 字面量（见 §5.4 踩坑） |
| `test_view_provides_mirror_count_and_table_fallback` | view 要给计数 + 做渲染前兜底 |

### 5.2 134 dev 端到端真跑（25/25）

脚本 `scripts/_doris_p2_e8_drill.py`。造**真实**源工单 + `SqlWorkflowContent` +
`WorkflowAudit` + `DdlSyncHistory`，用 Django test client 打**真实路由** `/detail/<id>/`，
断言**渲染出来的 HTML**。

**场景 A —— 4 条全 skipped（生产 wf#5113 的形态，`target_workflow=None`）**

渲染结果：

```
📡 DDL 跨库同步 - 已配置   [已判定]
本工单已配置跨库同步, 共 4 条同步判定, 其中 0 条已生成镜像工单:
  • 未生成镜像工单 · 状态 [跳过 (...)]
      · 原因 Doris 侧只同步 ADD COLUMN 与 DELETE, 该语句已跳过
      · 表 accesscard_x
  • ... (共 4 条)
```

| 断言 | 结果 |
|---|---|
| 详情页 HTTP 200 | ✅ |
| 渲染出真实跳过原因（D1） | ✅ |
| 整页不再出现 `wf#None`（D2） | ✅ |
| 显示「未生成镜像工单」（D2） | ✅ |
| 文案是「条同步判定」+「条已生成镜像工单」（D3） | ✅ |
| 旧的错误文案「共触发 N 个镜像工单」已消失（D3） | ✅ |
| 徽标是「已判定」而不是「联动中」（D3） | ✅ |
| 表名不再显示「(未识别)」，是真实表名（D4） | ✅ |
| 计数正确 —— 4 条判定 / 0 条镜像工单 | ✅ |

**场景 B —— 1 条 syncing（有镜像工单）**

```
📡 DDL 跨库同步 - 已配置   [联动中]
本工单已配置跨库同步, 共 2 条同步判定, 其中 1 条已生成镜像工单:
  • 未生成镜像工单 · 状态 [跳过 (...)] · 原因 Doris 侧只同步 ... · 表 accesscard_obuinfo
  • 镜像工单 wf#10154 ([镜像] ...) → doris / ods · 状态 [同步中 (...)] · 表 accesscard_cardaccount
```

| 断言 | 结果 |
|---|---|
| 有镜像工单时显示 `wf#` 链接 | ✅ |
| 显示目标实例 / 库 | ✅ |
| 整页不再出现 `wf#None` | ✅ |
| 计数正确 —— 2 条判定 / 1 条镜像工单 | ✅ |
| 徽标是「联动中」 | ✅ |
| 跳过那条也显示真实原因 + 「未生成镜像工单」 | ✅ |
| 历史「(未识别)」行被渲染前兜底补成真实表名 | ✅ |

**同步判定零变化**（S3）：UPDATE 仍 `unsupported`、跳过原因不变、`kind` 仍是 `other`。

**清理**：演练工单 / content / audit / history / 库对全清干净 ——
history 16 → 16，工单 128 → 128。

### 5.3 回归（134 dev）

- **ddl_sync 相关全量**：**161 passed**（原 144 + 新增 17）
- **全仓**：见 §5.5

### 5.4 实战踩坑 —— HTML 注释会原样输出到页面

修 D2 时在模板里加了一行注释：

```django
<!-- 2) target_workflow 为 None 时不渲染 'wf#None () -> /' -->
```

**HTML 注释会原样进渲染结果** —— 于是渲染出来的页面里出现了 4 处 `wf#None`
（标题、页头、模板注释、JS 变量），
断言「整页不再出现 `wf#None`」反而**被自己的注释绊住**，
第一次演练报 2 个 FAIL（假阴性）。

定位办法：把 `wf#None` 在整页 HTML 里的出现位置逐个打出来看上下文
（`scripts/_e8_probe_wf_none.py`），一眼就能看出是注释和工单名，不是渲染逻辑。

修法：注释改写成不含该字面量；并补一条单测
`test_template_has_no_wf_none_literal` 锁住 —— **HTML 注释不是隐形的**，
写注释时别把断言要查的字符串原样写进去。

### 5.5 全仓回归

见本文件提交记录。
""".encode("utf-8")

d = io.open(P, "rb").read()
assert d.count(OLD) == 1, "命中数=%d" % d.count(OLD)
d = d.replace(OLD, NEW)

# 关联文件补两个脚本
OLD2 = ("- `docs/changelogs/2026-11-23_ddl-sync-doris-comment-semicolon.md` —— E6（漏识别 DELETE）修复").encode("utf-8")
NEW2 = (
    "- `tests/test_ddl_sync_detail_reason_and_table.py` —— 新增单测（17 项）\n"
    "- `scripts/_doris_p2_e8_drill.py` —— 134 dev 端到端真跑演练（真实页面渲染）\n"
    "- `scripts/_e8_probe_wf_none.py` —— 定位 `wf#None` 出现位置的探针\n"
    "- `scripts/_patch_e8_detail.py` —— 补丁脚本（二进制精确替换 + 命中数断言 + 编译校验）\n"
    "- `docs/changelogs/2026-11-23_ddl-sync-doris-comment-semicolon.md` —— E6（漏识别 DELETE）修复"
).encode("utf-8")
assert d.count(OLD2) == 1, "OLD2 命中数=%d" % d.count(OLD2)
d = d.replace(OLD2, NEW2)

io.open(P, "wb").write(d)
print("OK: changelog 回填完成, bytes=%d, bare_LF=%d"
      % (len(d), d.count(b"\n") - d.count(b"\r\n")))
