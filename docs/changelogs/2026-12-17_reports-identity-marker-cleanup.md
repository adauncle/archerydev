# 清掉 reports 下最后 2 处身份标识：演示稿标题与「负责人」取值列

> 日期：2026-12-17
> 类型：docs（交付物用词清理）+ refactor（脚本取值常量同步）
> 影响模块：`docs/reports/2026-08-24_review-demo-ghost-diff.html`（改名）、`docs/reports/README.md`、`scripts/record_feature.py`
> 关联：`docs/changelogs/2026-12-17_docs-index-backfill-and-identity-doc-removal.md`（§5.1 遗留项，本次收尾）
> 说明：本文档按交付纪律**不出现**被清理的禁用词（个人昵称 / 指代具体人的称谓），
> 相应位置一律用中性描述（〈昵称〉/〈称谓〉）标注。

---

## 1. 背景

上一笔（`9ffae98`）在删掉 7 个 2026-09-18 交付文档后，测出 `docs/reports/` 下还剩 2 个
**只有 1 行命中**禁用标识的文件，位置与改法都已明确。本轮按当轮指示处理。

## 2. 改动清单

| # | 文件 | 位置 | 改动 |
|---|---|---|---|
| 1 | `docs/reports/2026-08-24_review-demo-ghost-diff.html` | L6 `<title>` | 标题里的〈称谓〉改成中性说法 |
| 2 | 同上 | **文件名** | 原文件名里的同义英文词 → `review-demo` |
| 3 | `docs/reports/README.md` | L52「负责人」列取值 | 〈昵称〉改成角色词 `产品负责人` |
| 4 | `scripts/record_feature.py` | L57 `VALID_OWNER` | 同上，**必须与 #3 同步**（见 §3）|
| 5 | 同上 | L141 `OWNER_FILLS` / L144 `OWNER_FONTS` | 字典键同上 |

### 2.1 为什么连文件名一起改

原文件名 `2026-08-24_leadership-demo-ghost-diff.html` 里的英文词与被清理的中文称谓
是**同一个概念的两种写法**。只改标题、留着文件名，等于把同一个词留在文件路径上 ——
交付纪律要求的是「全篇清干净，不只改被点名的那一处」。

重命名的安全性已核实：**全仓除本轮 changelog 外，零引用**
（`git grep leadership-demo` 只命中 changelog 里的历史描述），改名不破坏任何链接。

### 2.2 为什么脚本必须跟着改

`docs/reports/README.md` L52 那一行不是随手写的举例，它列的是
`scripts/record_feature.py` 里 `VALID_OWNER` 这个**取值白名单**：

```
VALID_OWNER = ("mavis", "产品负责人", "DBA", "TBD（独立项目）")
```

文档表头写着「列 | 必填 | 取值」，即**这张表在描述脚本的接口契约**。
只改文档不改代码，README 就会与实际行为不符 —— 文档从「准确」变成「说谎」。

⇒ 文档与实现一起改，两边保持逐字一致。

## 3. 改动前的安全核查

改 `VALID_OWNER` 之前先确认「改了不会坏」：

| 核查项 | 结果 |
|---|---|
| 3 个 xlsx（`功能开发计划` / `_v2` / `_v3` / `_v3_172831`）内是否含〈昵称〉 | 解包全部 xml + sharedStrings 逐个搜 —— **全部 0 命中**（含公式）|
| 「按负责人」sheet 的 COUNTIF 公式是否硬编码该值 | 同上，**0 命中** |
| `OWNER_FILLS` / `OWNER_FONTS` 的取值方式 | `.get(val, 默认值)` —— 查不到只掉默认样式，**不会 KeyError** |
| `VALID_OWNER` 的使用点 | 仅 `record_feature.py` 内的 argparse `choices`（`git grep` 确认无外部引用）|
| 导入 `append_row_to_xlsx` 的两个脚本 | `scripts/batch_record_v030b_week.py`、`scripts/_fix_quotes.py` —— owner 取自各自的条目表，**不经过 argparse 校验**，不受影响 |

⇒ 没有历史数据依赖该取值，替换是安全的。

## 4. 验证

| 检查项 | 结果 |
|---|---|
| 三个文件的禁用词命中数 | **0 / 0 / 0** |
| 演示稿完整性 | 1,020 行、`</html>` 正常闭合、title = 「Archery gh-ost 无锁 DDL + 字段 diff 检测 · 评审演示稿 · 2026-08-24」|
| README「负责人」行 vs 代码 `VALID_OWNER` | **逐字一致** |
| `python scripts/record_feature.py --list-groups` | 正常输出 5 个分组，exit 0 |
| `--owner` 校验仍然生效 | 传入非法值仍被 argparse 拒绝，报错里可选值已是新列表 |
| 三个文件的换行符 / BOM | LF、无 BOM（与原文件一致）|

## 5. 连带处理：2 个未跟踪的口述指南

盘点工作区时又测出 `docs/reports/` 下还有 2 个**未跟踪**的本地文件命中禁用标识
（`2026-09-30_6大功能口述指南.md` 6 处 / `.txt` 4 处）—— 同属用户可见交付物、同属同一违规，
按「永久去除」这条常驻纪律一并清掉（〈称谓〉→ 宣讲要求 / 实战反馈；〈昵称〉→ 产品负责人）。

这两个文件**未纳入本次 commit**（本来就没被 git 跟踪），改动只在本地工作区。

## 6. 遗留

### 6.1 `docs/reports/` 已清零

| 目录 | 清理前命中 | 清理后 |
|---|---|---|
| `docs/reports/` | 11（含未跟踪 2 个）| **0** ✅ |

### 6.2 `docs/` 下仍有 112 个文件命中禁用标识

| 目录 | 数量 | 性质 |
|---|---|---|
| `docs/changelogs/` | 98 | 历史 changelog 的拍板记录 —— **历史记录，按口径保留不改写** |
| `docs/designs/` | 9 | 设计稿正文 |
| `docs/plans/` | 3 | 计划文档 |
| `docs/runbooks/` | 2 | 操作手册 |

### 6.3 应用代码里的命中 —— 已核实**界面不显示**

89 处命中逐条分类（脚本 `scripts/_probe_marker_visibility.py`，含 HTML 注释块状态机
与 docstring 状态机）：

| 判定 | 处数 | 位置 |
|---|---|---|
| 注释 / docstring / 模板注释 | **87** | `sql/views.py`(18)、`sql/extensions/ddl_gh_ost/views.py`(7)、`sql/templates/*`(7 文件 15 处，全在 HTML/JS/Django 注释内)、`archery/settings.py`(2) 等 |
| 可能界面可见 | **0** | —— |

⇒ 应用代码里的禁用词**全部不在渲染输出里**，模板那几处也在注释块内。

### 6.4 测试样本数据里的 4 处 —— 保留

`tests/test_ddl_sync_detail_reason_and_table.py` 与 `tests/test_ddl_sync_doris_comment_semicolon.py`
里的〈称谓〉是**生产业务审批意见的样本文本**，例如：

> 「已咨询研发，无法处理，只能走数据优化审批请〈称谓〉批准，谢谢」

其中 `WF5113` 常量是 **2026-11-23 从 110 prod 只读导出的真实工单 SQL 原样副本**
（含真实姓名与车牌号）。两点理由保留：

1. 那个词在这段样本里是**通用收件称呼**，不是指代某个具体的人 —— 不构成身份标识；
2. fixture 的价值在于**原样**，改字会破坏其真实性。

> ⚠️ 顺带发现（与本次无关，另行处理）：该 fixture 把**真实生产工单的 SQL 与个人信息**
> 复制进了仓库。AGENTS.md 的「不要往仓库提交 —— *.sql 数据、真实的 SQL 审核日志」这条
> 规则对它适用。是否要脱敏或替换成构造数据，需要单独决定。
