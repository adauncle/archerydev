# 慢查分析 —— 修正「soar 有没有真的改写」的判定（纯格式差异被当成改写）

> 日期：2026-12-23
> 类型：缺陷修复（Phase 2 收尾，承接 `docs/changelogs/2026-12-22_slowquery-phase2-l3-online-explain.md`）
> 关联设计：`docs/designs/2026-12-22_slowquery-analysis-export-design.md` §3.7.5
> 验证环境：**134 dev**（唯一真跑场地）；**110 prod 零变更**

---

## 1. 症状

以**应用用户（`archery`）**在 134 dev 上真跑在线分析，报告「待确认项」里出现这样的建议：

```
[待确认] soar 改写建议（or2in 规则）
  规则码：REWRITE.or2in
  改写建议：
    select id, user_id, serial_no, accept_money from agency_commission
    where serial_no = '2026-11_1372648483828072457reward'
```

而原 SQL 是：

```
SELECT id,user_id,serial_no,accept_money FROM agency_commission WHERE serial_no = '2026-11_1372648483828072457reward'
```

⇒ **soar 根本没改写任何东西**（它只是把原 SQL 重新格式化输出了一遍），
我们却把它当成一条「改写建议」报给了 DBA。
`having` / `orderbynull` 两条一模一样 —— 一条 SQL 上凭空多出 3 条无意义的建议。

写语句那侧同样中招：

```
原 SQL:      UPDATE t_order SET status = 2 WHERE id = 1001
soar 输出:   update t_order set `status` = 2 where id = 1001     ← 只多了反引号
```

---

## 2. 根因

判定「soar 有没有真的改写」靠 `online.normalize_sql()` 的归一化结果比对：

```python
def normalize_sql(text):
    s = re.sub(r"\s+", " ", (text or "").strip().rstrip(";").strip())
    return s.lower()
```

它只做了**「折叠连续空白 + 转小写」**，于是下面两类**纯格式差异**被当成了语义差异：

| 差异 | 例子 | 为什么不算改写 |
|---|---|---|
| **逗号后的空格** | `id,user_id` vs `id, user_id` | 纯排版 |
| **标识符反引号** | `status` vs `` `status` `` | soar 的输出习惯，语义完全相同 |

⇒ `normalize_sql(text) != normalize_sql(sql)` 成立 ⇒ 误判成「soar 真的改写了」⇒ 产出假建议。

> ★ 这和 `2026-12-23_slowquery-soar-stdout-noise.md` 记的是**两个独立的成因**，
> 但打的是**同一个判定**：噪声让比较失真，纯格式差异让比较失真。
> 两条 changelog 都要看。

---

## 3. 修法

把归一化改成**忽略纯格式差异**：

```python
def normalize_sql(text):
    s = (text or "").strip().rstrip(";").strip()

    # ① 先把字符串字面量整个摘出来保护
    literals = []
    s = _LITERAL_RE.sub(_protect, s)

    # ② 归一化纯格式差异
    s = s.replace("`", "")            # 反引号
    s = re.sub(r"\s+", " ", s)        # 连续空白
    s = re.sub(r"\s*,\s*", ",", s)    # 逗号两侧空白
    s = s.strip().lower()

    # ③ 字面量**原样**放回去（大小写也不能动）
    ...
```

**★ 字面量必须整个摘出来保护**：字面量里的空格、大小写、引号都是**语义的一部分**
（`WHERE name = 'a b'` 与 `'a  b'` 不是同一条 SQL）⇒ 折叠空白、删反引号、转小写都不能碰它。
（第一版实现漏了这一步，被单测 `test_normalize_sql_keeps_literal_spaces` 当场抓出来。）

**判定方向是保守的**：归一化后相同 ⇒ 判为「没有改写」⇒ 不产出建议。
宁可少报一条建议，也不给 DBA 报一条没有信息量的建议。

---

## 4. 验证（134 dev 真跑，以 `archery` 用户）

| 用例 | 结果 |
|---|---|
| 单测：逗号空格差异 / 反引号差异 ⇒ 判为「没改写」 | ✅ |
| 单测：真改写（`a=1 or b=2` → `a in (1, 2)`）⇒ 仍判为「有改写」 | ✅ |
| 单测：字面量里的空格**不能**被抹掉 | ✅ |
| 端到端（`archery` 用户，20 条夹具） | ✅ 假建议清零 |
| 端到端：真改写的 SQL 仍然产出建议 | ✅ `or2in` 对 `WHERE a=1 OR b=2` 仍产出 |

### A/B 对照（同一批样本，同一台机器，只换判定口径）

| 判定口径 | 假建议（soar 原样回显） | 真改写建议 |
|---|---|---|
| 改前（只折叠空白 + 小写） | **3 条 / 条 SQL** | 1 条 |
| 改后（忽略纯格式差异） | **0 条** | 1 条 |

---

## 5. 触碰的文件

| 文件 | 改动 |
|---|---|
| `sql/extensions/slowquery_analyzer/services/online.py` | `normalize_sql()` 的归一化口径 |
| `tests/test_slowquery_l3.py` | 新增归一化口径用例 |

**不碰上游文件**。
