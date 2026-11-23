# 一键配差集计算不认 Doris 表名映射 —— Doris 库对的建议白/黑名单全反

> **日期**：2026-11-20
> **发现场景**：Doris 试点库对上线后，DBA 在库对列表页点「一键配 (按历史库)」，发现建议白名单恒为 0 张
> **影响面**：**所有 Doris 目标库的库对**（生产现网 2 个：Doris id=22 / id=23）
> **数据影响**：本身不产生错数据，但一键配的**建议结果方向完全相反**，DBA 照着点会把该同步的表拉黑

## 1. 现象

生产上对 `doris_ods_hly_billing` 点「一键配 (按历史库)」，弹窗显示：

```
业务库 hly_billing: 106 张表
历史库 ods: 334 张表

白名单 (业务库 ∩ 历史库)  0 张   ✅ 推荐全选
黑名单 (业务库 - 历史库)  106 张 ✅ 推荐全选
孤儿 (历史库 - 业务库)    334 张
```

白名单 **0 张**、黑名单 **106 张（全部源表）**。而生产 `ods` 库里明明有
`ods_bill_invoice_account_df` 这类对应表。

## 2. 根因

`services/compute_diff.py` 的差集计算是**纯表名字符串运算**：

```python
whitelist = sorted(source_set & target_set)  # 业务库 ∩ 历史库
blacklist = sorted(source_set - target_set)  # 业务库 - 历史库
orphans   = sorted(target_set - source_set)  # 历史库 - 业务库
```

这套算法隐含一个前提：**源库表名 == 目标库表名**。

MySQL→MySQL 路线成立（历史库是源库的同构快照，表名一致）。
**Doris 路线不成立** —— Doris 目标表名是 `ods_<库简称>_<源表名>_<后缀>`
（如 `ods_bill_invoice_account_df` ↔ 源表 `invoice_account`），**跟源表名永远不相等**。

⇒ 交集恒为空 ⇒ 建议白名单恒为 0 张；差集恒为全集 ⇒ 建议黑名单 = 全部源表。

### 2.1 生产实测对照（id=22，已配好 144 张白名单）

| | compute_diff 算的 | 按 Doris 规则实算 |
|---|---|---|
| 建议白名单 | **0 张** | **144 张**源表在 Doris 有对应表 |
| 建议黑名单 | **640 张**（全部源表） | — |
| 其中「Doris 里其实有对应表」却被建议拉黑的 | **144 张** | 方向完全反了 |

即：**该同步的 144 张表，一张都进不了白名单，反而全部被建议拉黑。**

### 2.2 连带放大：目标库是「多业务库共用」

生产 `ods` 库 334 张表横跨 **12 个业务库**（按前缀分组：accard 144 / user 50 / bill 29 /
wbar 27 / agcy 20 / wms 12 / pay 11 / factor 11 / act 9 / msg 6 / cert 6 / adv 6 / plat 3）。
所以即使把表名改成相等比较，`orphans` 也会把**别的业务库的 305 张表**算成「孤儿」。

### 2.3 还有一个配置侧的坑（本 bug 的孪生兄弟）

`doris_ods_hly_billing` 的 `target_table_prefix` 配成了 **`ods`**，正确值是 **`bill`**。
配错时候选表名变成 `ods_ods_<表名>_df` → 命中率 **0/106**；改成 `bill` 后命中 **29/106**。

⇒ 即便把 compute_diff 修好，**简称配错也会让建议白名单为 0**。
所以修法必须同时具备「算出结果」和「告诉 DBA 哪里配错了」两件事。

## 3. 修法

### 3.1 Doris 分支改用映射规则算差集

`services/compute_diff.py` 新增 Doris 分支：目标库表名集合已知，直接按
`ods_<简称>_<源表名>_<后缀>` 求交，不再依赖表名相等。

| 集合 | Doris 语义 | MySQL 语义（不变） |
|---|---|---|
| whitelist | 源表在 Doris **有对应表** → 该同步 | 业务库 ∩ 历史库 |
| blacklist | 源表在 Doris **无对应表** → 不同步 | 业务库 - 历史库 |
| orphans | **本库简称前缀下**、但源库无对应源表的 Doris 表（真孤儿） | 历史库 - 业务库 |

Doris 的 orphans **只算本库前缀下的**，不把别的业务库的表倒进来。

映射规则**直接复用生产代码** `sync_trigger._doris_target_candidates`，
不另写一套推导 —— 保证「差集算出来的」和「真正同步时用的」是同一份规则。

### 3.2 响应新增 3 个字段

| 字段 | 用途 |
|---|---|
| `source_count` | 源库真实表数（前端显示，不再靠 whitelist+blacklist 反推） |
| `target_count` | 目标库真实表数（前端显示，不再靠 whitelist+orphans 反推） |
| `hint` | 配置异常的提示（详见 3.3） |

### 3.3 简称配错要能被看见（防同类事故）

Doris 分支在两种情况下给 `hint`：

- 库对没配 `target_table_prefix` → 「请先配 Doris 库简称」
- 源库有表但**一张都没命中** → 「按 `ods_<简称>_<表名>_<后缀>` 规则一张都没命中，
  请检查『Doris 库简称』是否配对」

这正是 `doris_ods_hly_billing` 这次的配置错误 —— 有提示的话，DBA 当场就能发现，
不用等到「同步不了一条都没有」再去反推。

## 4. 验证

### 4.1 单测（134 dev）

新增 `tests/test_ddl_sync_compute_diff_doris.py`（10 项），全过：

| 用例 | 覆盖 |
|---|---|
| `test_doris_whitelist_is_not_empty` | ★ 白名单不再是空集 |
| `test_doris_blacklist_is_only_tables_without_counterpart` | ★ 黑名单不再��全集 |
| `test_doris_whitelist_and_blacklist_partition_source` | 白+黑恰好划分源表 |
| `test_doris_orphans_only_own_prefix` | 别的业务库的表不进孤儿 |
| `test_doris_orphans_lists_unclaimed_own_prefix_tables` | 真孤儿算得对 |
| `test_counts_are_real_numbers` | source_count / target_count 是真实张数 |
| `test_hint_when_prefix_not_configured` | 简称没配 → 有提示 |
| `test_hint_when_nothing_matched` | 简称配错 → 提示里写出现在配的简称 |
| `test_no_hint_when_all_good` | 正常时无提示 |
| `test_mysql_pair_behavior_unchanged` | **MySQL 路线行为逐条不变** |

### 4.2 134 dev 端到端真跑（25/25）

连真实 dev MySQL 源库 + 真实 dev Doris，用平台自己的 `compute_diff`：

| 断言 | 结果 |
|---|---|
| compute_diff 白名单 == 用生产映射函数独立算的真值 | ✅ 2 / 2 |
| compute_diff 黑名单 == 真值 | ✅ 9 / 9 |
| 白名单非空（老代码恒为 0） | ✅ 2 张 |
| 黑名单小于源表总数（老代码恒为全集） | ✅ 9 / 11 |
| source_count / target_count == 真实张数 | ✅ |
| orphans 只含本库前缀 | ✅ |
| 两次 compute_diff 结果一致（幂等） | ✅ |
| 演练产物清理干净（库对/清单/审计日志/镜像工单数全回基线） | ✅ |

### 4.3 110 prod 上线后复验（37/37）

| 组 | 结果 |
|---|---|
| id=22 建议白名单 == 真值 == 当前已配白名单（集合相等） | ✅ 144 / 144 / 144 |
| id=22 建议黑名单 == 真值 | ✅ 496 / 496 |
| id=23 建议白名单 == 真值 == 当前已配白名单 | ✅ 29 / 29 / 29 |
| id=23 建议黑名单 == 真值 | ✅ 77 / 77 |
| 简称配错 → 白名单 0 张 + 给出 hint | ✅ |
| 库对总数 21（19 MySQL + 2 Doris）、history 50、镜像工单 34 无增 | ✅ |

### 4.4 回归

- **ddl_sync 相关全量**（134 dev）：**128 passed**（原 106 + 新增 22）
- **真实 HTTP**（打运行中的 gunicorn，9/9）：Doris 库对详情页新文案、
  `data-existing-count` 携带现有条数（id=22 = 144 / id=23 = 106）、
  hint 位存在、静态 JS 为新版本；
  **MySQL 库对详情页文案未被串改**（标题仍是「按历史库」、白名单标签仍是「业务库 ∩ 历史库」）。

### 4.5 连带的生产配置修正

`doris_ods_hly_billing`（id=23）的 `target_table_prefix` 配成了 `ods`（应为 `bill`），
命中 0/106，该库对一条都同步不了。已按映射规则修正并重建清单：

| 项 | 修正前 | 修正后 |
|---|---|---|
| `target_table_prefix` | `ods` | **`bill`** |
| 白名单 | 0 张 | **29 张**（与 `ods_bill_*` 严格 1:1） |
| 黑名单 | 106 张（其中 29 张本该同步） | **77 张**（真正无对应表的） |

修正后 `_should_sync` 实判：29 张白名单全部放行、77 张黑名单全部不放行；
`invoice_account` → `ods_bill_invoice_account_df` ✅。

## 5. 关联文件

- `sql/extensions/ddl_sync/services/compute_diff.py` —— Doris 分支 + 3 个新字段
- `sql/extensions/ddl_sync/views/api_views.py` —— `compute_diff_view` 用真实张数
- `sql/extensions/ddl_sync/static/ddl_sync/pair_detail.js` —— 真实张数 + hint 展示
- `sql/extensions/ddl_sync/templates/ddl_sync/partials/_one_click_modal.html` —— hint 展示位 + Doris 文案
- `tests/test_ddl_sync_compute_diff_doris.py` —— 新增单测
- `scripts/_doris_p2_e5_fix_id23.py` —— 生产 id=23 简称与清单修正脚本
