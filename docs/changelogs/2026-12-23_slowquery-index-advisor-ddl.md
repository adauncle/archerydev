# 慢查分析 —— 索引顾问：给出具体的 `ALTER TABLE ... ADD INDEX` DDL

> 日期：2026-12-23
> 类型：功能增强（Phase 3 增量）
> 关联设计：`docs/designs/2026-12-22_slowquery-analysis-export-design.md` §3.7.5 / §10 Phase 3
> 关联变更：`docs/changelogs/2026-12-23_slowquery-phase3-batch-topn-progress.md`
> 验证环境：**134 dev**（唯一真跑场地）；**110 prod 零变更**

---

## 1. 背景与缺口

Phase 3 交付后复核「SQL 没索引时报告会不会体现」，实测结论是：

* ✅ 报告会**体现"该建索引"**（L1 规则 `M02_scan_amplify` + soar 静态规则 + 执行计划段的
  `type=ALL` / `key=NULL`）；
* ⛔ 但**给不出具体的 `ALTER TABLE ... ADD INDEX`**。

**根因**：慢日志表里**没有表结构/索引元数据**（只有 31 个指标列），
L1 规则拿不到"该建什么索引"；soar 的索引类规则（IDX.*）需要连库才能出，
而本项目的 soar 调用是**严禁连库**的（红线：`online-dsn` / `test-dsn` 一律禁）。

⇒ 本期补一个**自己的**索引顾问：**只读**查元数据 + 推断候选列 + 生成 DDL。

## 2. ★ 红线没有被破坏

本模块**不使用 soar 的任何连库模式**，也**不执行任何 DDL**。它只做三件事：

| 动作 | 性质 | 说明 |
|---|---|---|
| `SHOW INDEX FROM <db>.<table>` | **只读元数据** | 看表上已有哪些索引 |
| `SHOW COLUMNS FROM <db>.<table>` | **只读元数据** | 校验列真实存在 |
| 读 EXPLAIN 结果 | **只读** | 判断是不是全表扫描 |

**绝对不做**：`ALTER` / `CREATE`（只**生成** DDL 文本给人看）、
soar 的 `online-dsn` / `test-dsn` / `allow-online-as-test`、
把 DDL 写进任何地方或执行它。

## 3. 判据链（三段证据，缺一不给 DDL）

### 3.1 第一段：EXPLAIN 说这条 SQL 在**全表扫描**

从 L3 已经拿到的 EXPLAIN 行里找：

```
type = ALL            ← 全表扫描
possible_keys = NULL  ← ★ MySQL 自己都找不到可用候选索引
```

★ **`possible_keys` 非空的情况不给"缺索引"建议** ——
那种是"有索引但优化器不选"（选择性差 / 统计信息过期），加索引解决不了，
硬给 DDL 是**误导**。

### 3.2 第二段：表上**确实没有**覆盖候选列的索引

用 `SHOW INDEX` 拿到表上所有索引的列集合；
候选列若已在某个索引里 ⇒ 不再建议（否则就是重复建索引）。

### 3.3 第三段：候选列**真实存在**

用 `SHOW COLUMNS FROM <db>.<table>` 校验 ⇒ 表名、列名全部来自**校验过的元数据**，
**绝不把 SQL 文本里的字符串直接拼进 DDL**（防注入 + 防拼错）。

⇒ 三段全过 ⇒ 才生成 DDL。

## 4. 候选列怎么来

从 SQL 的 **WHERE / ON / ORDER BY / GROUP BY** 里提取（sqlparse 解析，不是正则硬啃）：

| 来源 | 优先级 | 理由（写进报告） |
|---|---|---|
| 等值条件（`col = const` / `col IN (...)`） | 1（最高） | 等值列最适合做索引前缀 |
| JOIN 条件（`a.col = b.col`） | 2 | 连接列 |
| 范围条件（`col > const`） | 3 | 范围列单独建索引效果有限 |
| `ORDER BY` 列 | 4 | 排序列可借索引免排序 |
| `GROUP BY` 列 | 5 | 分组列 |

**只建议单列索引**：没有统计信息（选择性/cardinality）就无法判断复合索引的列序，
硬给复合索引 DDL 是**拍脑袋**。其它候选列会作为"可考虑组成复合索引"写在文字里，**不给 DDL**。

**排除**：函数包裹的列（`YEAR(create_time) = '...'` ⇒ 列本身不可直接建索引）、
表别名（复合索引用真实列名）、子查询派生表（`<derived2>` 不是真实表）。

## 5. DDL 长什么样

```sql
ALTER TABLE `appdb`.`t_noindex_demo`
  ADD INDEX `idx_t_noindex_demo_biz_no` (`biz_no`),
  ALGORITHM=INPLACE;
```

* 索引名 `idx_<表>_<列…>`，长度 ≤ 64，只用 `[A-Za-z0-9_]`；
* **索引名若已存在**（`SHOW INDEX` 的 `Key_name` 集合里）⇒ 换名或放弃；
* 带 `ALGORITHM=INPLACE`（MySQL 5.7/8.0 加二级索引默认就是 INPLACE，
  显式写出来是提醒 DBA"这会重建表、耗时长"，而不是让它静悄悄发生）。

## 6. 报告里怎么呈现

放在 **「四、待确认项（规则推断）」** 里，但**排在最前面**并带 ⭐ 标记：

```
### [待确认] ⭐ 缺少索引：t_noindex_demo.biz_no

- **来源**：索引顾问（只读元数据）（实测支撑 + 推断）
- **规则码**：`IDX.missing_index`

这条 SQL 在 `appdb`.`t_noindex_demo` 上做**全表扫描**
（EXPLAIN：type=ALL，possible_keys 为空，预计扫描 49,970 行），
而该表现有索引只有 `PRIMARY`，**没有覆盖过滤列 `biz_no`**（等值过滤）。
其它同样可考虑的候选列：`user_id`、`update_time`。
若这几个列常一起出现在条件里，可评估建**复合索引**，
但列序取决于各列的选择性，本平台没有统计信息，**不给出复合索引 DDL**。
⚠️ 加索引会**重建表、占用额外磁盘空间、每次写入都要维护索引**；
请先评估写入频率、磁盘余量与该列的选择性再执行。

**索引建议（DDL）**：

```sql
ALTER TABLE `appdb`.`t_noindex_demo` ADD INDEX `idx_t_noindex_demo_biz_no` (`biz_no`), ALGORITHM=INPLACE;
```

> ⚠️ 这条 DDL **只是建议、平台未执行任何 DDL**。执行前请先评估写入频率、磁盘余量与该列的选择性。

> 本条依据**实测执行计划（EXPLAIN）+ 表结构元数据**得出，不是静态规则匹配：
> 「表上没有可用索引」是实测事实，「该建哪个索引」是推断 ⇒
> 请先确认该列的选择性、复合索引的列序、写入放大与磁盘余量再动手。

**证据**：
- 表：appdb.t_noindex_demo
- explain_type：ALL
- explain_possible_keys：（空）
- explain_rows_estimate：49,970
- existing_indexes：PRIMARY
- candidate_column：biz_no
- candidate_reason：等值过滤
```

**为什么放「待确认项」而不是「待整改项」**：
「没有这个索引」是实测事实，但「**该建什么索引**」是**推断** ——
索引设计要看选择性、组合列序、写放大、磁盘余量，必须由人拍板。
⇒ 归到推断类（最高 P1），但证据里把**实测那部分**写清楚。

## 7. 改动文件

| 文件 | 改什么 |
|---|---|
| `sql/extensions/slowquery_analyzer/services/index_advisor.py` | **新增** —— 索引顾问（候选列提取 / 元数据只读采集 / DDL 生成） |
| `sql/extensions/slowquery_analyzer/services/online.py` | `run_online()` 里接入索引顾问（异常只 warning，不挡主流程） |
| `sql/extensions/slowquery_analyzer/services/reporter.py` | 渲染「索引建议（DDL）」块 + 新来源标签 + 索引建议排序提前 + **按来源分流页脚措辞**（见 §10.9） |
| `tests/test_slowquery_index_advisor.py` | **新增** —— 单测（纯函数 + 假 engine + 报告渲染断言） |

## 8. 验证

> 验收结果见 §9，踩坑记录见 §10。

## 9. 验收结果

**环境**：134 dev（`172.20.2.134`，唯一真跑场地）· sqlparse 0.5.5 · MySQL 8.0.22 · Django 4.x
**110 prod**：**零变更**（未传文件、未改配置、未重启）。

### 9.1 单元测试

```
pytest tests/test_slowquery_analyzer.py tests/test_slowquery_l3.py
       tests/test_slowquery_batch.py tests/test_slowquery_rewrite_guard.py
       tests/test_slowquery_index_advisor.py --reuse-db -q
⇒ 152 passed（149 旧 + 3 新增渲染断言）
```

其中索引顾问 **19 项**：候选列提取 / EXPLAIN 判定 / DDL 生成 / 防注入 / 只读保证 / 报告渲染。

### 9.2 dev 真跑：A/B 对照 + 落地核对

探针 `scripts/_probe_134_index_advisor.py`（以应用用户 `archery` 跑）⇒ **8 / 8 通过**：

| # | 场景 | EXPLAIN 实测 | 期望 | 实测 |
|---|---|---|---|---|
| 1 | 无索引表 + 全表扫描 | `type=ALL, possible_keys=NULL, key=NULL` | 给 DDL | ✅ 给出 `ADD INDEX idx_t_noindex_demo_biz_no (biz_no)` |
| 2 | 表上已有该列索引 | `type=ALL, possible_keys=NULL` | 不建议 | ✅ 0 条 |
| 2b | OR 拖垮索引、候选列本身没索引 | `type=ALL, possible_keys=idx_biz_no` | **不得**建议 | ✅ 0 条（真问题是 OR，不是缺索引） |
| 3 | 优化器直接用上了索引 | `type=ref, key=idx_biz_no` | 不建议 | ✅ 0 条 |
| 4 | 走真实链路 `engine.analyze()` | — | 报告含 DDL 块 + 未执行警示 | ✅ 全部命中 |
| 4′ | 同上 | — | 措辞不误称「静态规则匹配」 | ✅ 「实测支撑 + 推断」 |
| 5 | **落地核对** | — | 索引**没被创建** | ✅ `t_noindex_demo` 仍只有 `PRIMARY` |

> 场景 2b 是本设计的**关键反例**：EXPLAIN 显示全表扫描，但 `possible_keys` 非空 ⇒
> MySQL 自己都认为有候选索引 ⇒ 真问题是 OR / 统计信息，**加索引解决不了** ⇒
> 此时若给未建索引的 `user_id` 提"加索引"就是**误导**。这一段判据在真实链路上被验证到了。

### 9.3 浏览器 E2E

`slowquery_index_advisor_e2e.js`（真实登录表单 → 勾选 N02 → 一键分析 → 批次详情 → 看报告）
⇒ **PASS 17 / FAIL 0**，含：

* 报告弹窗**真的可见**（计算样式 `display:block` + 渲染盒 `1680x1050`）；
* 报告里有「缺少索引：t_noindex_demo.biz_no」「索引建议（DDL）」；
* DDL **真的渲染成 `<code>` 代码块**（不是纯文本）；
* 有「未执行任何 DDL」警示；来源标签写「实测支撑 + 推断」。

### 9.4 回归

| 套件 | 结果 |
|---|---|
| 改写产物守卫 E2E | PASS 19 / FAIL 0 |
| Phase 3 批量分析 E2E | PASS 48 / FAIL 0 |
| 慢查全量单测 | 152 passed |

### 9.5 110 prod

**零变更** —— 本次未向 110 传任何文件、未改配置、未重启服务。

## 10. 踩坑记录

### 10.1 ★ sqlparse 0.5.5 **没有 `is_child` 属性** ⇒ 递归条件恒假，WHERE 全丢

最初的 `_walk` 用 `getattr(tok, "is_child", False)` 判断"要不要递归进这个分组"，
结果 **WHERE 里的比较一条都没提取到**（只有 ORDER BY / GROUP BY 的列被拿到）。

* **根因**：`sqlparse.sql.Token` 在 0.5.5 里只有 `is_group` / `is_child_of`，
  **`is_child` 是老版本（0.1.x）的 API** ⇒ `getattr` 永远拿到 `False` ⇒ 从未进入 `Where` 组。
* **正解**：用 `isinstance(tok, TokenList)`（或 `tok.is_group`）判断"是不是分组"。
* **教训**：**不要凭印象用第三方库的 API** —— 老代码里的 `is_child` 很容易是"记忆里的 API"。
  取证方式：本地 `dir(sqlparse.sql.Token)` 打印属性 + 逐层 dump token 树。

### 10.2 `WHERE ...` 整段被包成一个 `Where` token，**它的 `ttype` 是 `None`**

不是 `T.Keyword` 任何子类 ⇒ 靠 `tok.ttype is T.Keyword` 判 clause 必然漏掉整个 WHERE。
必须 `isinstance(tok, Where)` 单独识别。（`sqlparse` 0.4+ 一直如此。）

### 10.3 `Comparison` 组的 `ttype` 也是 `None`，**运算符在组内**且 ttype 是 `Token.Operator.Comparison`

`T.Comparison` 与 `T.Operator.Comparison` 在 0.5.5 里**是同一个对象**（`T.Comparison == T.Operator.Comparison` 为 `True`），
所以按 `t.ttype is T.Comparison` 找运算符是对的 —— 但必须遍历**组内** token，组的 ttype 本身没用。

### 10.4 `IN` / `BETWEEN` **不生成 `Comparison` 组**

`col IN (1,2)` / `col BETWEEN 1 AND 5` 在 sqlparse 里是「Identifier + Keyword + 字面量」的平铺结构。
⇒ 只能靠"Identifier 后面紧跟 `IN` / `BETWEEN` 关键字"来配对（代码里用 `pending` 变量）。

### 10.5 ★ 空白 token 会把"期待下一个列"的标记提前清掉

`ORDER BY` 关键字与它后面的列之间隔着空白 → 空白 token 先被处理 →
"期待列"标记被清掉 ⇒ **排序列/分组列全丢**。
⇒ 循环开头必须**先 `continue` 掉空白**。

### 10.6 `db.tbl.col` 三段式：`get_real_name()` 返回的是**中间那段**（`tbl`）

sqlparse 0.5.5 的 `get_real_name()` 取"第一个 `.` 之后的第一个名字" ⇒ 三段式会拿到 `tbl`。
⇒ 必须**先按点数（`.` 的个数 > 1）把三段式剔掉**，再取列名。

### 10.7 子查询里的列属于**内层表** ⇒ 整个括号要跳过

`WHERE biz_no IN (SELECT ... FROM t_other WHERE flag = 1)` 里，
子查询的 `flag` 属于 `t_other`，不能记到外层表头上。
⇒ 递归进 `Parenthesis` 前先判断"里面有没有嵌套 SELECT"，有就整段跳过。

### 10.8 `FROM t x` 时，表名本身也要映射到自己

只把别名映射到真表名的话，`WHERE t.col = 1`（用**真表名**限定）会被判成"不属于该表"而丢掉。
⇒ `aliases.setdefault(real, real)`。

### 10.9 ★ 报告页脚不能把索引顾问说成"静态规则匹配得出"

"待确认项"原本统一写「本条由静态规则匹配得出，**未经实测验证**」——
但索引顾问的依据是**实测 EXPLAIN + 表结构元数据**，这么写是**事实错误**（会让人以为索引建议没实测依据）。
⇒ 改为按来源分流的措辞：
* `index_advisor` ⇒ 「本条依据**实测执行计划（EXPLAIN）+ 表结构元数据**得出，不是静态规则匹配……」
* 其余 ⇒ 保持原文。

来源标签同步改为「（实测支撑 + 推断）」。

### 10.10 MySQL 很少出现「`type=ALL` 且 `possible_keys` 非空」

第一轮想造这个反例时用 `LIKE '%x%'`，实测 `possible_keys` 是**空的**（MySQL 不把它当候选索引），
压根没打到 `possible_keys` 判据 ⇒ 那条用例其实验的是"已有索引不重复建议"。
**真正能打到的写法是 OR 拖垮索引**：`WHERE user_id = 88888 OR biz_no = '...'`
⇒ `type=ALL` + `possible_keys=idx_biz_no` + 候选列 `user_id` 没索引
⇒ 顾问正确地**不给**建议（真问题是 OR）。这条已补进 §9.2 场景 2b。

