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

见 `docs/changelogs/2026-11-20_ddl-sync-one-click-overwrite-guard.md` §4（同批交付）。

## 5. 关联文件

- `sql/extensions/ddl_sync/services/compute_diff.py` —— Doris 分支 + 3 个新字段
- `sql/extensions/ddl_sync/views/api_views.py` —— `compute_diff_view` 用真实张数
- `sql/extensions/ddl_sync/static/ddl_sync/pair_detail.js` —— 真实张数 + hint 展示
- `sql/extensions/ddl_sync/templates/ddl_sync/partials/_one_click_modal.html` —— hint 展示位 + Doris 文案
- `tests/test_ddl_sync_compute_diff_doris.py` —— 新增单测
- `scripts/_doris_p2_e5_fix_id23.py` —— 生产 id=23 简称与清单修正脚本
