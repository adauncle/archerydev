# 碎片回收列表在 prod 报 1109 —— 表空间来源表不能写死（MySQL 实现差异）

> 日期：2026-12-17
> 类型：fix（prod 专属既有故障；推 110 prod 时被发布前预检撞出来）
> 影响模块：`sql/extensions/ddl_gh_ost/views.py`（`rebuild_list` + 新增 `_detect_tablespace_table`）
> 关联：`docs/changelogs/2026-08-25_v0405-fragmentation-algorithm-fix.md`（8/25 引入写死的表名）、`docs/changelogs/2026-12-17_gh-ost-rebuild-select-pagination-sort.md`（本次排序/分页功能，发布时被这个故障挡住）

---

## 1. 症状

**当目标 MySQL 不暴露 `INNODB_TABLESPACES` 时**，碎片回收选表页点「拉取表列表」→ 后端 500：

```
pymysql.err.InternalError: (1109, "Unknown table 'innodb_tablespaces' in information_schema")
```

⇒ 该实例的表列表根本拉不出来（选表页第 2 步一直是空的）。

实测存在**两种 MySQL 实现**（详见 §2）—— 暴露 `INNODB_TABLESPACES` 的目标库正常，
只暴露 `INNODB_SYS_TABLESPACES` 的目标库 1109。

## 2. 根因

8/25 那次改碎片率算法（`docs/changelogs/2026-08-25_v0405-fragmentation-algorithm-fix.md`），
为了让 DBA 看到**真实**碎片率，把 SQL 里的 ibd 大小来源改成了表空间表：

```sql
LEFT JOIN INFORMATION_SCHEMA.INNODB_TABLESPACES its
  ON its.NAME = CONCAT(t.TABLE_SCHEMA, '/', t.TABLE_NAME)
```

**问题在于表名被写死了，而不同 MySQL 实现暴露的 I_S 表不一样**（实测）：

| 环境 | MySQL | 有的表空间表 | 没有的 |
|---|---|---|---|
| 134 dev | 8.0.22 | `INNODB_TABLESPACES` | `INNODB_SYS_TABLESPACES` |
| 110 prod | 5.7.44（`MySQL Community Server (GPL)`，I_S 为聚合实现） | `INNODB_SYS_TABLESPACES` | `INNODB_TABLESPACES`、`INNODB_TABLESTATS`、`INNODB_INDEXES` |

⇒ **写死任一个，另一端都直接 1109**。两张表都有 `NAME`（= `库/表`）与
`FILE_SIZE`（= ibd 实际大小）两列，语义一致，只是名字不同。

### 2.1 影响面到底有多大（prod 访问日志实测）

写死的表名是 8/25 引进的，12-16 那次发布原样带上了 prod —— 但**这不是「prod 整体坏」**。

prod 近 7 天的 gunicorn 访问日志里，`/gh_ost/rebuild/list/` 一共 **22 次调用**：

| instance | status | 次数 |
|---|---|---|
| 5（prod core for etc变更） | 200 | **21** |
| 1 | 302 | 1（未登录跳登录） |

⇒ **零 500**。prod 上实际在用的那个实例（instance 5）的目标 MySQL **有**
`INNODB_TABLESPACES`，旧代码一直正常跑（最近一次 12-17 16:05:25，在本次发布前 15 分钟）。

⇒ 准确的结论是：**1109 是「目标 MySQL 实现」相关的问题**，不是「prod 整体坏」。
实测的两种 MySQL：

- 暴露 `INNODB_TABLESPACES` 的（dev 目标库、prod instance 5 的目标库）→ 旧代码正常；
- 只暴露 `INNODB_SYS_TABLESPACES` 的（prod 本机 127.0.0.1:3306，实测 1529 张表、
  schema 名带实例号，是聚合实现）→ 旧代码 1109。

「改前」那份 SQL 在 prod 本机这个聚合 MySQL 上确实报 1109
（探针 `scripts/_probe_110_is_compat.py` §3 实测）。

⇒ 本次修复的价值 = 让 SQL **不再依赖具体实现**，两种都能跑（行为只增不减）。

### 2.2 为什么 dev 一直没发现

dev 是 MySQL 8.0.22，恰好有 `INNODB_TABLESPACES` ⇒ dev 一切正常。
**这类"dev/prod MySQL 实现不同"的故障，只有在 prod 上真跑才暴露**。

## 3. 判据与动作

| 场景 | 修前 | 修后 |
|---|---|---|
| 134 dev（8.0.22） | `INNODB_TABLESPACES` 写死，能跑 | 运行时探测 → 选中 `INNODB_TABLESPACES`，行为不变 |
| 目标库不暴露 `INNODB_TABLESPACES`（实测 prod 本机聚合 MySQL） | **1109 500** | 运行时探测 → 选中 `INNODB_SYS_TABLESPACES`，能跑 |
| 目标库暴露 `INNODB_TABLESPACES`（实测 prod instance 5 的目标库） | 正常 | 运行时探测 → 仍选中 `INNODB_TABLESPACES`，行为不变 |
| 目标库两张表都没有 | 1109 500 | 降级：拿不到 ibd 实际大小 ⇒ 碎片率如实显示 0 |

## 4. 修法

### 4.1 运行时探测表名（`_detect_tablespace_table`）

```python
def _detect_tablespace_table(cur) -> Optional[str]:
    for candidate in ("INNODB_TABLESPACES", "INNODB_SYS_TABLESPACES"):
        try:
            cur.execute("SELECT FILE_SIZE FROM INFORMATION_SCHEMA.%s LIMIT 1" % candidate)
            cur.fetchall()
            return candidate
        except Exception:
            continue
    return None
```

挨个试，用第一个能 `SELECT FILE_SIZE` 的；都不行返回 `None`，调用方降级。
表名是**白名单常量**，不接受任何用户输入。

### 4.2 排序键跟着走（排序键必须与展示列同口径）

排序键（`data_free` / `pct`）里的 ibd 来源表达式跟 SELECT 用的是**同一个** `ibd_expr`，
所以表名一变，排序键自动跟着变 —— 不会出现"展示列用 A 表、排序键用 B 表"的口径错位。

为此把 `ORDER BY` 表达式的拼装从「连库之前」挪到「连库之后」：
**白名单校验仍然在连库前做**（选哪一列 / 什么方向），只有表达式在探测到表名之后才拼。

### 4.3 降级路径

两张表都没有 ⇒ `ibd_expr` 退化成 `(t.DATA_LENGTH + t.INDEX_LENGTH)`，
此时真实 free 恒为 0、碎片率恒为 0 —— 如实显示"测不出"，而不是给一个假数。

## 5. 验证

### 5.1 prod 发布前预检（只读，零写入，不碰任何业务库）

脚本：`scripts/_probe_110_rebuild_sort_preflight.py` —— 在 prod 上跑，
MySQL 落点用 monkeypatch 指向 **prod 本机 Archery 元数据库**（不是任何业务库），
**不建账号、不写 session、不触发工单**。

> 这个落点恰好就是「不暴露 `INNODB_TABLESPACES`」的那种实现 ⇒
> 预检跑通 = **修复真的在坏的那种实现上验证过**，不是只验了没坏的那个。

**25 项断言全过**：

- 默认调用 200、`ok=True`、回显 `sort_by`/`sort_dir`、返回 200 张；
- 四种排序（`data_free`/`size`/`pct` 的 asc+desc + `table`）的结果与展示列**严格单调**；
- 每种降序的**第一行 = 全库最大值**（914.08MB / 8245.92MB / 96.5%）；
- 白名单：注入类 `sort_by`/`sort_dir` 全被挡掉，非法值回落默认；
- 错误分支：缺 `instance_id` → 400，instance 不存在 → 404；
- **模板在 prod 的 Django 4.2.30 上真渲染**（55095 字符，含 `sortable` / `fa-sort` /
  `rebuild-pager` / `每页 50 张` / `tables-sort-desc`）。

### 5.2 dev 回归

- 真 HTTP 排序探针：全部断言通过（`data_free` 前 5 = 18.62 / 10.39 / 9.72 / 8.94 / 8.44，
  真实 free 值证明 JOIN 生效）；
- **浏览器 UI E2E**（真 Chrome 打真 gunicorn）：**59 项断言全过，0 失败**；
- 全量 `pytest --reuse-db`：**660 passed / 7 failed / 2 skipped**，与基线逐项一致
  （7 failed 是钉钉 OA 线既有夹具 FK 1452，与本次无关）。

### 5.3 prod 侧 I_S 能力实测

- `INNODB_SYS_TABLESPACES` 的 `NAME` **无重名**（0 组重复）⇒ JOIN 不会翻倍；
- JOIN 行数 = 基线行数（1529 = 1529）⇒ 不会多出行；
- prod 库非系统库里**分区行数 = 0** ⇒ 不会有分区表导致的重复；
- 能力探测机制（`SELECT ... LIMIT 1` + 捕获异常）在 prod 上实测可靠。

## 6. 影响面与边界

- 只改 `rebuild_list` 一个端点的 SQL 构造 + 新增一个模块级 helper；
- **不改**回收逻辑、不改 gh-ost 执行、不改数据模型、不改 migration；
- dev 行为**完全不变**（探测到的还是 `INNODB_TABLESPACES`）；
- 对**原本能跑**的目标库行为完全不变（prod instance 5 不受影响）；
- 对**不暴露该表**的目标库：从 500 变成能正常出列表。

## 7. 顺带记下的一个 collation 坑

prod 的 MySQL 排序规则**会忽略下划线**：

```
MySQL:  'accesscard_attachfeeaudit' <= 'accesscard_attachfee_vehicle'  -> 1
Python: 'accesscard_attachfeeaudit' >  'accesscard_attachfee_vehicle'  (码点序相反)
```

⇒ 验证"库.表 升序"**不能用 Python 的字符串比较**，必须用 MySQL 自己的比较
（把相邻两项丢回 MySQL 去比 `a <= b`）。第一版预检脚本就是栽在这里，
误报成"SQL 排序有问题"。SQL 本身是对的。

## 8. 110 prod 上线记录

- **第一次发布 2026-12-17 16:20:47**：本兼容修复与排序/分页功能同一批上线
  （`views.py` md5 → `dbfb2cf3ef72b2a89226d5ea6e61d121`）；
- **第二次发布 2026-12-17 16:31:54**：修掉这批发布引发的 1690 回归
  （`views.py` md5 → `177e4ae4893328679dd8f431e73bd482`），
  详见 `docs/changelogs/2026-12-17_gh-ost-rebuild-list-unsigned-underflow-1690.md`。

详见 `docs/changelogs/2026-12-17_gh-ost-rebuild-select-pagination-sort.md` §8。
