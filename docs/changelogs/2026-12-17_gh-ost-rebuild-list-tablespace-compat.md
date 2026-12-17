# 碎片回收列表在 prod 报 1109 —— 表空间来源表不能写死（MySQL 实现差异）

> 日期：2026-12-17
> 类型：fix（prod 专属既有故障；推 110 prod 时被发布前预检撞出来）
> 影响模块：`sql/extensions/ddl_gh_ost/views.py`（`rebuild_list` + 新增 `_detect_tablespace_table`）
> 关联：`docs/changelogs/2026-08-25_v0405-fragmentation-algorithm-fix.md`（8/25 引入写死的表名）、`docs/changelogs/2026-12-17_gh-ost-rebuild-select-pagination-sort.md`（本次排序/分页功能，发布时被这个故障挡住）

---

## 1. 症状

110 prod 上打开碎片回收选表页 `/gh_ost/rebuild/select/`，点「拉取表列表」→ 后端 500：

```
pymysql.err.InternalError: (1109, "Unknown table 'innodb_tablespaces' in information_schema")
```

⇒ **prod 的碎片回收列表根本拉不出来**（选表页第 2 步一直是空的）。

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

### 2.1 这个故障从什么时候开始

**不是本次排序改动引入的**。prod 上 12-16 发布的那版文件
（md5 `99e0773b1712f8664b5d3ade8d11653c`，2026-12-16 16:36 上线）里
**已经带这个 JOIN**（3 处），且 `sort_by` 出现 **0** 次 —— 即写死的表名是 8/25 带进去的，
12-16 那次发布原样带上了 prod。

直接验证（prod 上跑**改前**那份 SQL）：

```
SELECT ... FROM INFORMATION_SCHEMA.TABLES t
LEFT JOIN INFORMATION_SCHEMA.INNODB_TABLESPACES its ON ...
  -> InternalError: (1109, "Unknown table 'innodb_tablespaces' in information_schema")
```

⇒ **prod 的碎片回收列表从 12-16 发布起就是坏的**，此前没人报是因为这个页面在 prod 上用得少。

### 2.2 为什么 dev 一直没发现

dev 是 MySQL 8.0.22，恰好有 `INNODB_TABLESPACES` ⇒ dev 一切正常。
**这类"dev/prod MySQL 实现不同"的故障，只有在 prod 上真跑才暴露**。

## 3. 判据与动作

| 场景 | 修前 | 修后 |
|---|---|---|
| 134 dev（8.0.22） | `INNODB_TABLESPACES` 写死，能跑 | 运行时探测 → 选中 `INNODB_TABLESPACES`，行为不变 |
| 110 prod（5.7.44 聚合） | **1109 500** | 运行时探测 → 选中 `INNODB_SYS_TABLESPACES`，能跑 |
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
- prod 从"整个列表 500"变成"能正常出列表"。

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

见 `docs/changelogs/2026-12-17_gh-ost-rebuild-select-pagination-sort.md` §8
（本次功能与本兼容修复是**同一批发布**）。
