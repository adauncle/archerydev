# 慢查分析 —— 改写产物守卫（语义守卫 + EXPLAIN 试跑）

> 日期：2026-12-23
> 类型：缺陷修复（Phase 2/3 交付物的质量缺口）
> 关联变更：`docs/changelogs/2026-12-23_slowquery-phase3-batch-topn-progress.md`
> 关联设计：`docs/designs/2026-12-22_slowquery-analysis-export-design.md` §3.7.5
> 验证环境：**134 dev**（唯一真跑场地）；**110 prod 零变更**

---

## 1. 症状

Phase 2 交付的「soar 改写建议」会把 soar 的改写产物**原样**放进报告的 ```sql 代码块，
交付给开发的就是**可直接复制执行**的 SQL。

2026-12-23 在 134 dev 用真实无索引表实跑（`appdb.t_noindex_demo`，5 万行）复核时，
发现 **2 条 rewrite 规则的产物有问题**：

| 规则 | soar 的原始产物 | 问题 |
|---|---|---|
| `having` | `select biz_no, COUNT(*) as c from t_noindex_demo where (update_time > '2026-12-01 00:00:00') and c > 10 group by biz_no` | **MySQL 直接拒绝**：`1054 Unknown column 'c' in 'where clause'`（WHERE 不能引用 SELECT 别名） |
| `distinctstar` | `SELECT * FROM t_noindex_demo WHERE user_id = 88888` | **能跑，但语义变了**：原文的 `DISTINCT` 被删掉 ⇒ 去重失效 |

复现（134 dev，`/opt/archery/bin/soar` 原始输出，非平台代码）：

```
$ soar -report-type=rewrite -rewrite-rules=having -query="SELECT biz_no, COUNT(*) AS c FROM ... GROUP BY biz_no HAVING c > 10"
select biz_no, COUNT(*) as c from t_noindex_demo where (update_time > '2026-12-01 00:00:00') and c > 10 group by biz_no

$ soar -report-type=rewrite -rewrite-rules=distinctstar -query="SELECT DISTINCT * FROM t_noindex_demo WHERE user_id = 88888"
SELECT * FROM t_noindex_demo WHERE user_id = 88888
```

平台侧把这两条**原样转发 + 加一句免责说明**就交付了 ⇒ 等于把一条跑不了的 SQL
和一条语义变了的 SQL 交给开发。

## 2. 根因

**平台把 soar 当成可信来源，没有对它的产物做任何二次校验。**

Phase 2 的判据只有一条（`online.py::normalize_sql`）：「soar 有没有真的改写」——
即**归一化后与原文不同**才算改写。这条判据能挡住"原样回显"（噪声/格式差异），
但**挡不住"改写了，但改坏了"**：

* `having` 规则：soar 把 GROUP BY 的别名搬进 WHERE —— 归一化后确实变了 ⇒ 平台认为"改写了" ⇒ 产出建议。
* `distinctstar` 规则：soar 删掉 DISTINCT —— 归一化后确实变了 ⇒ 平台认为"改写了" ⇒ 产出建议。

⇒ **"改写了" ≠ "改得对"**。缺口在**产物可用性校验**这一层。

## 3. 修法

新增 `services/rewrite_guard.py`，对每条 rewrite 建议加**两道守卫**：

### 3.1 语义守卫（纯函数，不连库）

比较**原文**与**改写产物**的关键语义结构，改写后丢了就是拒绝：

| 语义结构 | 判据 | 不通过的后果 |
|---|---|---|
| 顶层 `DISTINCT` | 首个 `SELECT` 后面是否跟 `DISTINCT` | 去重失效 |
| `GROUP BY` | 关键字存在性 | 分组语义丢失 |
| `LIMIT` | 关键字存在性 | 返回行数上限丢失 |
| `UNION` | 关键字存在性 | 集合语义丢失 |
| `WHERE` | 关键字存在性 | 过滤条件丢失 |

> 顶层 DISTINCT 的判法：取**第一个** `SELECT` 关键字后的下一个 token
> （`SELECT COUNT(DISTINCT x)` 不会被误判成顶层 DISTINCT）。
> 判不出来时**保守放行**（不误杀）。

### 3.2 EXPLAIN 试跑（只读，不执行）

拿改写产物去目标库做一次 **`EXPLAIN`（不是执行）**：

* EXPLAIN 报错 ⇒ 产物在本库不可用 ⇒ 拒绝；
* EXPLAIN 通过 ⇒ 只说明**能被优化器接受**，语义是否等价仍由 3.1 兜底。

**只在两个条件下做**：
① 原 SQL 的 EXPLAIN 成功（否则说明是库/表本身的问题，判不了改写）；
② 语句类别是 **SELECT**（写语句不做 EXPLAIN 试跑 —— `EXPLAIN INSERT`
在某些场景会占用自增号，且写语句的改写产物由语义守卫兜底）。

### 3.3 不合格 ⇒ 降级为文字建议（不是丢弃）

* `rewrite_sql` **清空** ⇒ 报告里**不再出现**那段代码块；
* 规则码、标题、规则含义**保留**（soar 的规则本身仍有参考价值）；
* `evidence` 里写明 `rewrite_rejected` 与 `rewrite_reject_reason`；
* detail 改成说明「规则命中，但改写产物未通过校验（原因），故不给出具体改写 SQL」。

报告里额外渲染一行醒目提示：

```
> ⚠️ 该改写产物未通过校验（<原因>），**已不给出可直接执行的改写 SQL**，仅保留文字建议。
```

## 4. 改动文件

| 文件 | 改什么 |
|---|---|
| `sql/extensions/slowquery_analyzer/services/rewrite_guard.py` | **新增** —— 语义守卫（纯函数）+ EXPLAIN 试跑 + 降级逻辑 |
| `sql/extensions/slowquery_analyzer/services/online.py` | `run_online()` 里对 rewrite 建议**过守卫** |
| `sql/extensions/slowquery_analyzer/services/reporter.py` | 渲染降级提示行 |
| `tests/test_slowquery_rewrite_guard.py` | **新增** —— 单测（纯函数 + 假 engine） |

## 5. 验证

> 结果见 §6。

## 6. 验收结果（134 dev 真跑）

### 6.1 单元测试

| 文件 | 项数 | 结果 |
|---|---|---|
| `tests/test_slowquery_rewrite_guard.py` | **11** | 全过（新增） |
| `tests/test_slowquery_l3.py`（Phase 2 回归） | 44 | 全过 |
| `tests/test_slowquery_batch.py`（Phase 3 回归） | 21 | 全过 |
| `tests/test_slowquery_analyzer.py`（Phase 1 回归） | 57 | 全过 |
| **合计** | **133** | **全过** |

### 6.2 实跑：4 条 rewrite 规则逐条过守卫

夹具：`appdb.t_noindex_demo`（5 万行，只有 PK，过滤列 `biz_no`/`user_id` 无索引）。

| 用例 | 改写产物 | 守卫结果 | 报告里给不给改写 SQL |
|---|---|---|---|
| 同列 OR | `where biz_no in ('BIZ-000042','BIZ-000043')` | **通过**（语义没丢 + EXPLAIN 通过） | ✅ **给** |
| 异列 OR | （soar 本身就没改写） | —— | 不产出（正确：不能改成 IN） |
| `having` | `where (update_time > ...) and c > 10 group by biz_no` | **拦下**（EXPLAIN 试跑报 `1054 Unknown column 'c' in 'where clause'`） | ❌ **不给**（降级为文字建议） |
| `distinctstar` | `SELECT * FROM ...`（DISTINCT 没了） | **拦下**（语义守卫：丢了顶层 DISTINCT） | ❌ **不给**（降级为文字建议） |

### 6.3 浏览器 E2E（真实 Chrome + 真实 gunicorn + 真实登录）

脚本 `slowquery_rewrite_guard_e2e.js`，**PASS 19 / FAIL 0**：

* N01（HAVING）—— 报告弹窗**真的可见**；有 ⚠️ 降级提示；
  **没有**那条跑不了的改写 SQL；规则提示仍在（降级不是丢弃）；执行计划段仍在；
* N02（同列 OR）—— 报告弹窗**真的可见**；**保留了** `biz_no in ('BIZ-000042','BIZ-000043')`；
  没有降级提示；无 JS 报错。

### 6.4 A/B 对照

| | 改前 | 改后 |
|---|---|---|
| `having` 规则的报告 | 直接给出 `where (...) and c > 10 group by biz_no`（**MySQL 报 1054，跑不了**） | 只有文字建议 + ⚠️ 提示，**无代码块** |
| `distinctstar` 规则的报告 | 直接给出 `SELECT * ...`（**DISTINCT 没了，语义变了**） | 同上 |
| `or2in` / `orderbynull` 的报告 | 给改写 SQL | **不变**（仍给，没被误杀） |

### 6.5 顺带抓到的另一个缺陷

浏览器截图时发现「批次详情 → 看报告」**弹窗根本打不开**（报告内容加载了但弹窗是
`display:none`）—— 那是**另一个独立 bug**，已单独记 changelog：
`docs/changelogs/2026-12-23_slowquery-batch-report-modal-not-shown.md`。

