# DBA-bug-15 hotfix WorkflowList.post() NameError full_sql 未定义 (gh-ost 提交 500)

**日期**: 2026-10-15
**作者**: mavis
**关联 commit**: (待 commit)
**关联 issue**: 阿达叔叔 2026-10-15 10:35 截图 110 prod /submitsql/ 报 500
**优先级**: 高 (业务方提交 SQL 勾 gh-ost 报 500, 影响业务上线)
**根因 commit**: `0255bcb` feat(sqlsubmit): DBA-bug-15 纯非 ALTER 工单禁用 gh-ost checkbox + inline 警告 (2026-10-09)

## 业务

10/15 10:35 业务方在 110 prod `/submitsql/` 提交 SQL 工单：
- 勾选"启用 gh-ost 无锁变更"（checkbox 蓝色选中）
- 点击提交
- 浏览器 console 报 `Failed to load resource: 500 (Internal Server Error)` URL `api/v1/workflow/`

业务影响：业务方提交含 gh-ost 模式的 SQL 工单无法成功，影响数据导出 + DDL 大表变更。

## 现状 (bug 根因)

gunicorn traceback:
```
File "/dbdata/archery_v114_c9236a0/sql_api/api_workflow.py", line 224, in post
_na_parsed = _parse_all_statements(full_sql or "")
NameError: name 'full_sql' is not defined
```

**根因**：`WorkflowList.post()` 函数（line 186-...，SQL 提交 API）里**没有定义 `full_sql` 变量**，但 line 224 在 `if enable_ghost and CUSTOM_GH_OST_ENABLED:` 分支里引用了 `full_sql`。

**引入历史**：
- `0255bcb` (DBA-bug-15) 2026-10-09 加了 line 217-233 的"纯非 ALTER 兜底"逻辑
- 这段代码作者应该是想跟 `ExecuteCheck.post()` line 93 的 `full_sql = request.data["full_sql"].strip()` 共用变量
- 但 WorkflowList.post() 函数体里**漏定义**了 `full_sql`（line 93 在另一个函数 ExecuteCheck.post() 里，不在 WorkflowList.post() 里）

**触发条件（必须 3 个同时满足）**：
1. `POST /api/v1/workflow/` 提交 SQL（不是 `/sqlcheck/` 检查）
2. `request.data["enable_ghost"] = True`（用户勾了 gh-ost checkbox）
3. `settings.CUSTOM_GH_OST_ENABLED = True`（110 prod 已开，134 dev 已开）

之前没业务方实际触发：gh-ost checkbox 10/9 部署后业务方没在 110 prod 用过，今天 10/15 第一次用就 500。

## 修法

**`sql_api/api_workflow.py:224` 之前** 补 `full_sql` 定义，从 `request.data` 拿（跟 ExecuteCheck.post() line 93 一致）：

```python
# 修法: 补 full_sql 定义, 跟 ExecuteCheck.post() line 93 一致
full_sql = (request.data.get("full_sql") or "").strip()
_na_parsed = _parse_all_statements(full_sql)
```

**实战**：
- `request.data.get("full_sql") or ""` 容错，理论上 WorkflowContentSerializer 验证后 request.data["full_sql"] 必存在
- 但保险起见用 `get + or ""` 兜底（防御性编程，跨项目经验：API endpoint 改字段定义容易踩坑）

## 验证

- [ ] 134 dev 修复后，POST /api/v1/workflow/ 勾 enable_ghost=True → 201 不再 500
- [ ] 110 prod 修复后同上
- [ ] 134 dev 边界: enable_ghost=False → 不走 line 224 分支, 行为不变
- [ ] 110 prod 边界: enable_ghost=True + 非 ALTER SQL (纯 INSERT) → 触发"纯非 ALTER 报错" 走正常校验

## 关联

- 引入 commit: `0255bcb` (DBA-bug-15) 2026-10-09
- v0.9 系列 (v0.9.9 / v0.9.10 / v0.9.10.1 / v0.9.11) 没动 `sql_api/api_workflow.py` — 此 bug 与 v0.9 系列无关
- 实战教训 (跨项目): **同一变量名跨函数复用是高危操作, 抽到独立函数或每次都从 request.data 拿** (v0.9.x 同期实战教训)
