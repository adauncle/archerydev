# 库对详情页 500 —— 审计日志 detail schema 缺键导致模板渲染直接抛异常

> **日期**：2026-11-20
> **发现场景**：Phase 2-E3 上线 Doris 试点库对（110 prod）后的上线后验证
> **影响面**：库对详情页 `/ddl_sync/pair/<id>/` 返回 500，**整个页面打不开**（不是局部字段不显示）
> **生产影响**：110 prod 库对 id=22（Doris 试点）的详情页一度 500，已当场修复并复验

## 1. 现象

上线后验证脚本打 `GET /ddl_sync/pair/22/`，返回 **500**，日志里是：

```
django.template.base.VariableDoesNotExist: Failed lookup for key [table_names] in
{'sync_type': 'whitelist', 'count': 144, 'tables': [...]}
```

页面整个挂掉 —— 不是某个字段不显示，是整个详情页打不开。

## 2. 根因

### 2.1 Django 模板的一个坑：`{% with %}` 里的兜底值是**提前解析**的

模板 `_audit_log_detail.html` line 63：

```django
{% with tables=detail.tables|default:detail.table_names %}
```

Django 解析 `{% with %}` 的参数时走的是 `FilterExpression.resolve(context)`，
**不带 `ignore_failures=True`**；而 `{% if %}` / `{{ }}` 走的是
`TemplateLiteral.eval` → `resolve(context, ignore_failures=True)`，
缺 key 只会被当成空串，不报错。

⇒ `default` 的兜底值 `detail.table_names` 会被**提前解析**。
`detail` 是普通 dict，缺 `table_names` 这个 key ⇒ 直接抛 `VariableDoesNotExist` ⇒ 页面 500。

> 关键点：`default` 过滤器「值假值时才用兜底」的语义**并不能保护兜底值本身的解析**。
> 兜底值照样要先解析出来。

### 2.2 同一类写法还有第二处

模板 line 36：

```django
{{ detail.from|default:detail.operate_from }}
{{ detail.to|default:detail.operate_to }}
```

`default` 的兜底值同样是提前解析的 → 缺 `operate_from` / `operate_to` 一样 500。
（而且 `from` / `to` 是**布尔**，**`False` 也是假值** → `default` 会走兜底分支，
所以这处对 `operate_*` 的依赖比看上去还硬。）

### 2.3 为什么平时没炸

正式写入方都同时写新旧两套 key：

| action | 写入方 | 实际写入的 key |
|---|---|---|
| `bulk_import` | `views/api_views.py::bulk_import_view` | `tables` **和** `table_names` 都写 |
| `enable` / `disable` | `views/__init__.py::pair_edit` | `from`/`to` **和** `operate_from`/`operate_to` 都写 |

⇒ 正常流程下两个 key 都在，模板永远解析得出来。

但 `models.py` 里 `DdlSyncAuditLog.detail_json` 的**注释文档**记的是：

```
# bulk_import:    {"sync_type": "whitelist", "count": 50, "tables": [...]}
```

—— **少一个 `table_names`**。照着这份文档写代码（本次上线写审计日志就是这么写的），
产出的行**必炸详情页**。

⇒ 这是一个**文档与实现不一致**导致的潜在 500：
只要有人按文档 schema 写 `bulk_import` 日志（或做数据订正），页面就挂。

## 3. 修法

### 3.1 代码：view 端渲染前归一化（主修法）

`sql/extensions/ddl_sync/views/__init__.py::pair_detail` 预解析 `detail_json` 的地方，
补齐缺的键：

| action | 归一化内容 |
|---|---|
| `bulk_import` | 补 `table_names`（取 `tables`，没有就空 list）、`imported_count`（回落 `count`）、`skipped_count`、`duration_ms` |
| `enable` / `disable` | 补 `operate_from`（取 `from`）、`operate_to`（取 `to`） |

原则：

- **缺才补，不覆盖已有值** —— 已经是正式 schema 的行，渲染结果一字不变
- **补在渲染前的内存里，不写库** —— 历史数据不用刷，不用跑数据订正脚本
- **模板不动** —— 避免在生产已部署的模板上做结构改动

### 3.2 文档：把 `models.py` 里记错的 schema 改成真的

`detail_json` 的注释改成正式 schema，并注明「view 端会兜底补齐，历史数据不会炸页面」。

### 3.3 生产数据：本次那 1 行当场订正

110 prod 上 log_id=21（pair_id=22 的 `bulk_import` 日志）已按正式 schema 补齐
`table_names` / `imported_count` / `skipped_count` / `duration_ms`。

**没有删除任何行**：审计日志总条数订正前后都是 9 条。

## 4. 验证

### 4.1 新增回归测试 `tests/test_ddl_sync_audit_log_schema.py`（19 项，全过）| 分组 | 覆盖 |
|---|---|
| 核心 | `bulk_import` 缺 `table_names` → 详情页 200；表名正常渲染 |
| 边界 | `detail_json` 为空 dict / 空串 / 坏 JSON → 都不能炸页面 |
| 归一化语义 | 不覆盖已有 `table_names`；`imported_count` 回落 `count`；正式 schema 不受影响 |
| 同类第二处 | `enable` / `disable` 缺 `operate_from` / `operate_to` → 详情页 200；布尔值正常渲染；不覆盖已有值 |
| 其它 action | `create` / `one_click` / `add_table` / `delete_table` / `transform_change` 渲染正常 |

回归：

- **ddl_sync 相关全量**（134 dev）：**106 passed**（19 新增 + 87 既有）
- **全仓**（134 dev）：**556 passed / 7 failed**（`--deselect tests/test_sql_inspect_tasks.py`）
  —— 7 个 failed 全是钉钉 OA 线的既有测试夹具 bug（`ext_group_dingtalk_auditor` 外键 1452），与本次改动无关；
  基线 548 passed / 7 failed，本次 +19 正是新增的 19 项单测（548 + 19 − 11 deselect = 556，完全吻合）。
  被 deselect 的 `tests/test_sql_inspect_tasks.py`（11 项）单独跑会卡住 —— 该文件属
  `sql.extensions.sql_inspect`（RaccoonX 巡检），与本次改动无代码关联。

### 4.2 生产复验

见 `docs/changelogs/2026-11-20_doris-sync-pilot-rollout-110prod.md` §4。

## 5. 关联文件

- `sql/extensions/ddl_sync/views/__init__.py` —— `pair_detail` 的 `detail_parsed` 归一化
- `sql/extensions/ddl_sync/models.py` —— `DdlSyncAuditLog.detail_json` schema 注释校正
- `sql/extensions/ddl_sync/templates/ddl_sync/_audit_log_detail.html` —— 未改动（问题在调用方的数据形状，不在模板）
- `tests/test_ddl_sync_audit_log_schema.py` —— 新增 19 项
- `scripts/_doris_p2_e3_auditfix.py` —— 110 prod 单行订正脚本
