# 碎片回收列表在 prod instance 5 报 1690 —— 排序键把减法搬进 SQL 触发无符号下溢

> 日期：2026-12-17
> 类型：fix（**12/17 排序改动引入的回归**，推 110 prod 后由真实用户当场撞出）
> 影响模块：`sql/extensions/ddl_gh_ost/views.py`（`rebuild_list` 的排序键表达式）
> 关联：`docs/changelogs/2026-12-17_gh-ost-rebuild-select-pagination-sort.md`（引入者）、`docs/changelogs/2026-12-17_gh-ost-rebuild-list-tablespace-compat.md`（同一批发布）

---

## 1. 症状

110 prod 上碎片回收选表页点「拉取表列表」→ 前端报：

```
网络错误: Unexpected token '<', "<!DOCTYPE "... is not valid JSON
```

（前端把 Django 的 500 HTML 错误页当 JSON 解析，所以只看到"网络错误"。）

服务端日志（`archery-v114-gunicorn`）：

```
File ".../sql/extensions/ddl_gh_ost/views.py", line 1526, in rebuild_list
    cur.execute('''
pymysql.err.InternalError: (1690, "BIGINT UNSIGNED value is out of range in
  '(coalesce(`its`.`FILE_SIZE`,(if((`mysql`.`tbl`.`type` = 'VIEW'),NULL,
   internal_data_length(...)) + if(...internal_index_length(...))) ...")
```

⇒ `/gh_ost/rebuild/list/` 在 prod instance 5（172.20.2.9:6446）上**必现 500**。

## 2. 根因

12/17 的排序改动（`2026-12-17_gh-ost-rebuild-select-pagination-sort.md`）把
**「真实 free = ibd_size − DATA_LENGTH − INDEX_LENGTH」这个减法从 Python 侧搬进了 SQL 的
ORDER BY**（为了保证"排序键 == 展示列"同口径）。

但这三个列在 MySQL 里全是 **`BIGINT UNSIGNED`**：

| 列 | 类型 |
|---|---|
| `INNODB_TABLESPACES.FILE_SIZE` | `BIGINT UNSIGNED` |
| `INFORMATION_SCHEMA.TABLES.DATA_LENGTH` | `BIGINT UNSIGNED` |
| `INFORMATION_SCHEMA.TABLES.INDEX_LENGTH` | `BIGINT UNSIGNED` |

MySQL 的**无符号整数相减，结果为负时直接报 1690**
（`sql_mode` 里没有 `NO_UNSIGNED_SUBTRACTION`）：

```
GREATEST(COALESCE(FILE_SIZE, D+I) - D - I, 0)
```

⇒ 当某张表满足 **`FILE_SIZE < DATA_LENGTH + INDEX_LENGTH`** 时就下溢报错。

**为什么这个条件是真实存在的**：`FILE_SIZE` 是 ibd 文件的**实际大小**，
而 `DATA_LENGTH + INDEX_LENGTH` 是 MySQL **统计信息**里的值 —— 两者不同源。
表被收缩 / 统计缓存未刷新 / 底层是聚合实现时，统计值可以大于实际文件大小。

实测 prod instance 5 上**正好有 2 张这样的表**（探针 §B）。

### 2.1 为什么旧代码没事、旧代码在同一个实例上一直正常

旧代码（12-16 发布那版）的减法在 **Python 侧**做：

```python
real_free_bytes = max(0, ibd_size - data_len - idx_len)   # Python int, 不会溢出
```

Python 的 int 没有无符号概念 ⇒ 负数被 `max(0, ...)` 夹到 0，不会报错。
**是 12/17 把它搬进 SQL 才引入的回归** —— prod 近 7 天日志里
`/gh_ost/rebuild/list/` 22 次调用（instance 5 → 200 ×21）零 500，就是旧代码的证据。

### 2.2 为什么 dev 和 prod 预检都没挡住

- **134 dev 的 MySQL 上这种表是 0 张**（实测）⇒ 减法从不下溢 ⇒ E2E 全过；
- **110 prod 本机那个聚合 MySQL 上也是 0 张** ⇒ 发布前预检 25 项全过；
- 而 instance 5 的目标库**有 2 张** ⇒ 只有真正跑那个实例才会炸。

⇒ **这不是「漏测」，是「样本不在被测环境里」**。两个环境的 MySQL 数据分布不同，
而这个 bug 只在特定数据分布下才显形。

## 3. 判据与动作

| 场景 | 修前 | 修后 |
|---|---|---|
| `FILE_SIZE ≥ D+I` 的表 | 正常 | 正常（行为不变） |
| `FILE_SIZE < D+I` 的表 | **1690 → 500** | 负数被 `GREATEST(..., 0)` 夹到 0，正常 |
| dev（0 张下溢样本） | 正常 | 正常（数值逐项不变） |

动作：参与减法的列**一律 `CAST(... AS SIGNED)`**，让减法走有符号语义。

## 4. 修法

```python
ibd_expr = (
    "COALESCE(CAST(its.FILE_SIZE AS SIGNED), "
    "CAST(t.DATA_LENGTH AS SIGNED) + CAST(t.INDEX_LENGTH AS SIGNED))"
)
real_free_expr = (
    "GREATEST((%s) - CAST(t.DATA_LENGTH AS SIGNED) "
    "- CAST(t.INDEX_LENGTH AS SIGNED), 0)" % ibd_expr
)
```

有符号减法不会下溢报错，负数由外层 `GREATEST(..., 0)` 夹到 0 ——
与 Python 侧 `max(0, ...)` **完全同义**。

`sort_fields` 的四个键（`data_free` / `size` / `pct` / `table`）全部复用
`real_free_expr` / `ibd_expr`，所以一次改动三处排序键全部受益，
且**排序键与展示列仍然同口径**。

## 5. 验证

### 5.1 类型语义的最小复现（134 dev 实测，与 prod 报错同型）

| 表达式 | 结果 |
|---|---|
| `GREATEST(COALESCE(CAST(5 AS UNSIGNED),0) - CAST(10 AS UNSIGNED) - 0, 0)` | **InternalError 1690** |
| `GREATEST(COALESCE(CAST(5 AS SIGNED),0) - CAST(10 AS SIGNED) - 0, 0)` | **0**（不报错） |

探针：`scripts/_probe_is_unsigned_underflow.py`

### 5.2 在**真正失败的那个实例**上做 A/B（110 prod，instance 5）

探针：`scripts/_probe_110_1690_ab.py` —— 跑在 prod 上，用 prod 的真实实例凭据，
把 `pymysql` 的 `execute` 抓下来拿到**视图真实生成的 SQL**。

| 检查 | 结果 |
|---|---|
| A. 改前的表达式 | **复现 1690**（与线上报错同型） |
| B. 该实例上 `FILE_SIZE < D+I` 的表 | **2 张** |
| C. 修复后的表达式 | 跑通 200 行 |
| D. 修复后**视图真实路径**（`rebuild_list` 本身） | 四种排序全部 HTTP 200 + 严格单调 |
| D'. 视图真实 SQL 里是否还有无符号减法 | **无** |

`sort_by=data_free` 前 5 = 71278.58 / 50692.0 / 31035.78 / 19092.94 / 14677.48 MB，
`sort_by=size` 前 5 = 184225.62 / 74963.97 / …，`sort_by=pct` 前 5 = 99.8 / 99.6 / …。

### 5.3 dev 回归

- 真 HTTP 排序探针：全部断言通过；
- **浏览器 UI E2E**（真 Chrome 打真 gunicorn）：**59 项断言全过，0 失败**；
- 全量 `pytest --reuse-db`：**660 passed / 7 failed / 2 skipped**，与基线逐项一致
  （7 failed 是钉钉 OA 线既有夹具 FK 1452，与本次无关）。

### 5.4 prod 发布后

- 两个服务 `active`，**重启后 journal 报错 0**；
- md5：`views.py` = `177e4ae4893328679dd8f431e73bd482`（与仓库一致）。

## 6. 影响面与边界

- 只改 `rebuild_list` 里排序键的表达式拼装；
- **不改**回收逻辑、不改 gh-ost 执行、不改数据模型、不改 migration；
- 对 `FILE_SIZE ≥ D+I` 的表，**数值逐项不变**（只是减法类型从无符号改成有符号，
  结果相同）；
- 验证只 SELECT `INFORMATION_SCHEMA` 元数据，**不 SELECT 任何业务数据**，
  不 INSERT/UPDATE/DELETE/DDL，不触发工单，不建账号，不写 session。

## 7. 教训

**把"某个减法"从 Python 搬进 SQL 时，要重新审一遍类型语义** ——
Python 的 int 无符号概念，SQL 的 `BIGINT UNSIGNED` 有。
而且这类 bug 只在**特定数据分布**下显形：dev 与被测实例的数据不同 ⇒ 测不出来。

⇒ 凡是往 SQL 里搬数值运算，一律先确认参与运算的列是不是 `UNSIGNED`；
是就 `CAST(... AS SIGNED)`，或者用能夹边界的函数（`GREATEST`/`LEAST`）包住。
