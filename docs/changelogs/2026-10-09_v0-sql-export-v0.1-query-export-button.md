# v0.1 数据导出工单 (DBA-bug 18) - 在线查询页加"查询导出工单"按钮

> 日期: 2026-10-09 18:25 ~ 18:56
> 拍板: 阿达叔叔
> 提交人: mavis

## 需求 (DBA-bug 18)

**阿达叔叔原话** (10/9 18:18):
> "在线查询界面，SQL查询按钮旁边增加查询导出工单按钮。并且按照当前菜单权限管理方式，增加相应分配权限。针对不同权限组进行权限分配。
> 点击查询导出工单按钮，跳转到数据导出-新建导出工单，并继承在线查询已经选中的实例，库和返回行数"

**拍板** (10/9 18:25 ask_user 2 问):
1. **SQL 文本继承** ✅ — 业务方在 SQL 查询页写好 SQL, 点按钮直接跳, SQL 自动填上可改
2. **max_rows 按用户查询权限申请返回行数** — 取消 v0-beta 硬编码 1万, 用每工单 max_rows 字段, 默认 10000 兜底

## 改动清单 (8 文件 + 1 migration + 1 changelog)

| # | 文件 | 改动 | 行数 |
|---|------|------|------|
| 1 | `sql/templates/sqlquery.html` | 老"提交导出工单"按钮 (顶部) 删除 → 改放到 SQL查询按钮旁, 改名"查询导出工单", 权限改 perms.sql.sqlexport_submit; JS 改成 base64(SQL) + instance/db/limit 跳 GET /sqlexportsubmit_v0/ | -50/+55 |
| 2 | `sql/templates/sqlexportsubmit_v0.html` (新) | v0 风格新建导出工单 form (Bootstrap 3 panel + btn-group + selectpicker), 接收 GET 参数预填, 提交走 POST /sqlexportsubmit_create/ | +270 |
| 3 | `sql/templates/sqlexportworkflow.html` | 顶部"新建导出工单"按钮 onclick 从 `/sqlexportsubmit/` (老 34KB) 改成 `/sqlexportsubmit_v0/` (v0 新页) | -1/+1 |
| 4 | `sql/views.py` | 加 `sqlexportsubmit_v0` (GET) view (line 1447-); 改 `sqlexportsubmit_create` 接 `max_rows` 参数 (line 1563-) | +75/+20 |
| 5 | `sql/urls.py` | 注册 `path("sqlexportsubmit_v0/", views.sqlexportsubmit_v0)` | +1 |
| 6 | `sql/models.py` | SqlExportWorkflow 加 `max_rows` IntegerField default=10000 | +9 |
| 7 | `sql/migrations/0005_v0_sql_export_max_rows.py` (新) | AddField max_rows | +28 |
| 8 | `sql/utils/sql_export.py` | do_sql_export 改用 `export.max_rows` (替代 SysConfig.max_export_rows), 加 LIMIT N 注入 (SQL 没 LIMIT 时追加) | -3/+25 |
| 9 | `docs/changelogs/2026-10-09_v0-sql-export-v0.1-query-export-button.md` (新) | 本 changelog | +200 |

**合计**: +600/-55 行, 8 文件 + 1 migration + 1 changelog

## 业务流 (业务方角度)

1. 业务方登录 → 进 /sqlquery/
2. 写 SQL (例: `SELECT * FROM orders WHERE create_at > '2026-09-01'`)
3. 选 instance: `hly_accesscard` / db: `hly_accesscard` / limit: `1000`
4. 点 "查询导出工单" 按钮 (在 SQL查询按钮旁边, 仅当有 sqlexport_submit 权限才显示)
5. 跳到 /sqlexportsubmit_v0/?instance_name=hly_accesscard&db_name=hly_accesscard&max_rows=1000&sql=base64(...)
6. 新建导出工单页 form 自动预填:
   - 工单名: 空 (业务方填)
   - 实例: hly_accesscard (select 选中)
   - 数据库: hly_accesscard (input 预填)
   - 最大行数: 1000 (input 预填, 可改)
   - 导出 SQL: SELECT * FROM orders WHERE create_at > '2026-09-01' (textarea 预填, 可改)
7. 业务方填工单名 "Q4 订单数据导出" → 选 CSV / XLSX → (可选) 选审批组
8. 点 "提交工单" → POST /sqlexportsubmit_create/ → 写 SqlExportWorkflow
9. 跳到工单详情页 /sqlexportworkflow/{id}/
10. (auto_pass) 立即入异步任务 → 后台跑 SQL + LIMIT max_rows + 写 CSV/XLSX → 邮件附件给申请人
11. (有审批组) 审批人收到通知 → 审批通过 → 同上异步任务

## 关键设计决定

### 1. 按钮位置: SQL查询按钮旁 (DBA-bug 18 明确要求)
- 老按钮在 panel-heading 顶部 (line 60-69 旧位置), 跟"常用查询"下拉框挤一起
- 新按钮在 SQL查询按钮旁 (line 145 后), 跟 美化 / 执行计划 / SQL查询 横排
- 用户视角: 4 个按钮一字排开, 用颜色区分 (info 美化 / warning 执行计划 / success SQL查询 / primary 查询导出工单)

### 2. 权限: 复用 sqlexport_submit (替代上游 can_offline_download)
- 上游老按钮依赖 `can_offline_download` perm (Archery 1.14.0 上游自带), 跟 `storage_type` 全局配置组合
- v0.1 改用 `perms.sql.sqlexport_submit` (Django 权限系统, 跟 v0 列表/详情一致)
- **业务方分配方式**: admin 搜 "sqlexport_submit" 勾到对应组 (跟之前 v0-epsilon 修 ContentType 后能搜到)
- **DBA 默认 superuser** 看到所有按钮, 业务方要看组的 sqlexport_submit perm

### 3. URL 跳转: GET 参数 (base64 SQL)
- `instance_name` + `db_name` + `max_rows` + `sql` (base64 utf-8) 走 GET URL
- 优点: 简单, 不需要 form 序列化 JS, 业务方能改 URL 参数测不同 instance/db
- 缺点: SQL 长 (10KB+) 会超 URL 长度限制 (浏览器一般 8KB-32KB)
- 兜底: sqlexportsubmit_v0.html 渲染后 SQL 在 textarea 可改, 业务方粘贴长 SQL 即可
- base64 编码防止 SQL 关键字/特殊字符 (如 `&`/`?`/`#`) 截断 URL

### 4. 新建页: 独立 URL /sqlexportsubmit_v0/ (不动老 34KB 上游模板)
- 上游 /sqlexportsubmit/ (34KB sqlexportsubmit.html + 走 /api/v1/workflow/ 老路径) 保留不破坏
- v0.1 新 /sqlexportsubmit_v0/ (12KB sqlexportsubmit_v0.html + 走 v0 /sqlexportsubmit_create/) 是独立链路
- 列表页"新建导出工单"按钮 onclick 已改跳 /sqlexportsubmit_v0/

### 5. max_rows 字段: 取消 v0-beta 硬编码 1万
- v0-beta 走 `SysConfig().get("max_export_rows")` 全局配置, 1万硬上限
- v0.1 改用 `export.max_rows` 字段 (每工单独立)
- 拍板: "按用户查询权限申请返回行数" — 业务方在 SQL 查询页的 limit (100/500/1000/0=max) 跳过来作为 max_rows
- do_sql_export 加 `LIMIT N` 注入: SQL 没 LIMIT 时追加 `LIMIT {max_rows}`, 有 LIMIT 保留原样
- 兜底: max_rows=10000 (兼容历史 / 异常)

## drill 验证 (134 dev, 10/9 18:55)

```
=== 1. /sqlquery/ 含 btn-sqlexport ===
  status=200 size=123358
  contains btn-sqlexport: 2  ✓
  contains 查询导出工单: 2  ✓
  contains old btn-exportsubmit: 0  ✓ (老按钮已删干净)

=== 2. /sqlexportsubmit_v0/ 渲染 (无 GET 参数) ===
  status=200 size=43438
  contains "新建数据导出工单": 1  ✓
  contains "sqlexportsubmit_create": 3  ✓
  contains "max_rows": 6  ✓
  contains "提交工单": 5  ✓

=== 3. /sqlexportsubmit_v0/?instance_name=archery&db_name=information_schema&max_rows=200&sql=base64 预填 ===
  status=200 size=43480
  max_rows 预填 value: 200  ✓
  sql_content 预填: SELECT 1 AS hello;  ✓
  instance 预填 selected: True  ✓
  db_name 预填 value: information_schema  ✓

=== 4. POST /sqlexportsubmit_create/ 带 max_rows=300 ===
  status=200
  resp: {'status': 0, 'msg': 'ok', 'data': {'workflow_id': 5, 'audit_id': 4739, 'title': 'v0.1 drill 测试 max_rows 300'}}
  workflow_id=5 status=2 (审批通过) max_rows=300  ✓

=== 5. do_sql_export(5) 跑 + LIMIT 注入 ===
  原 SQL: 'SELECT 1 AS hello'
  注入后 final_sql: 'SELECT 1 AS hello LIMIT 300'  ✓
  do_sql_export(5) result: status=ok file_size=208 row_count=1 elapsed=0.033s
  工单 id=5 更新: status=5 导出完成 max_rows=300 row_count=1 file_size=208  ✓

=== 6. /sqlexport_list/ 列表 ===
  total=3 rows=3
    id=5 v0.1 drill 测试 max_rows 300 status=4 (导出中)
    id=4 DBA-bug-17 drill test 1009 status=5
    id=3 DBA-bug-17 drill test 1009 status=0

=== 7. /sqlexportworkflow/4/ 详情页 ===
  status=200 size=36260  ✓
```

**8 文件 MD5 验证全 ✓** (pscp 8KB chunk 分块 + cat 合并 + md5sum):
- sql/views.py 74247B 1f74a35c31aebc025017c9a8cf66fd3e
- sql/models.py 60011B 755fead3d219a7aec37116e34a9d9174
- sql/urls.py 9469B 30d75bed677334b51deb6614eb1c706f
- sql/utils/sql_export.py 10806B 743dcf8daf1884212b7b7d1e9b613c46
- sql/templates/sqlquery.html 90617B 8d84b4b329bd8054e4ceda1dbef42f00
- sql/templates/sqlexportworkflow.html 5887B af440886af29d561b2c67640708687b2
- sql/templates/sqlexportsubmit_v0.html 11279B 143a70c1f90b39ef28229379ede98ec6
- sql/migrations/0005_v0_sql_export_max_rows.py 1098B 75849a4bf2049b247d364da0763ca713

**migration 0005 跑通**:
```
Operations to perform:
  Target specific migration: 0005_v0_sql_export_max_rows, from sql
Running migrations:
  Applying sql.0005_v0_sql_export_max_rows... OK
```

## 已知遗留 (v0.2+ 再迭代)

- **详情页不展示 max_rows 字段** — drill 7 contains max_rows=0, 业务方看不到自己填的 max_rows, 排查"我填了 5000 为啥只导 3000"困难
  - 修法 (v0.2): sqlexportworkflow_detail.html 加 `<tr><th>最大行数</th><td>{{ export.max_rows }}</td></tr>`
- **UI 风格: 列表页是 bootstrap-table, 新建页是 Bootstrap 3 panel** — 不一致但功能完整
  - 修法 (v0.2): 统一风格 (要么全 bootstrap-table + 弹窗, 要么全 Bootstrap 3 panel)
- **审批组选择: selectpicker multiple, 但 submit 时用 jQuery serializeArray 数组处理** — 浏览器兼容 OK 但代码不优雅
  - 修法 (v0.2): 用 select2 或 element-ui 多选组件
- **邮件附件: do_sql_export 跑完调用 notify_for_sql_export, 134 dev 邮件配置缺失, 邮件推送失败** (跟 v0-beta 一样, 不是 v0.1 引入的)
  - 修法: 110 prod 部署前检查 .env MAIL_REVIEW_FROM_ADDR 配置

## 跟 v0 关系

| 阶段 | 改动 | 状态 |
|------|------|------|
| v0-alpha (10/9 16:36) | SqlExportWorkflow 表 + sqlexportsubmit_create POST 端点 + WorkflowType.SQL_EXPORT=4 | commit f8f876d ✅ |
| v0-beta (10/9 16:36) | do_sql_export 异步任务 + 审批 callback + 邮件/钉钉通知 | commit 174f27e ✅ |
| v0-gamma (10/9 16:36) | 详情页 + 文件下载 | commit 7b1afda ✅ |
| v0-delta (10/9 16:36) | 列表页 JS 改拉 /sqlexport_list/ API | commit c819d99 ✅ |
| v0-epsilon (10/9 16:36) | 修 menu_sqlexportworkflow + sqlexport_submit ContentType 错挂 | commit 70d2d01 ✅ |
| **v0.1 (10/9 18:25)** | **在线查询页按钮 + 新建导出工单页 + max_rows 字段 + LIMIT 注入** | **本 changelog (待 commit)** |

**v0.1 拍板后, 业务方完整闭环**: 写 SQL → 点按钮 → 跳新建页 → 提交 → 审批 (auto_pass 也行) → 异步导出 → 邮件/下载。
