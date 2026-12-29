# 上线批次 —— 删除确认加固（写明「不可撤销」）

> **日期**：2026-12-29
> **功能**：删除批次的确认弹窗与删除后提示，明写「不可撤销」
> **关联**：
> - `docs/changelogs/2026-12-29_release-batch-delete.md`（本功能本体；§6.2 根因、§6.7 改进建议 A/B）
> - `docs/manuals/2026-12-28_release-batch-usage.html` §3.7.1
> **影响范围**：仅 `sql/extensions/release_batch/`（本项目自有 app）+ 使用手册；
> **不涉及**模型、迁移、权限码、路由。
> **生产环境**：**零改动** —— 本轮只在 134 dev 验收，生产发布未授权。

---

## 1. 背景

Phase 7 的浏览器实拍出过一次误删真实批次的事故（详见
`docs/changelogs/2026-12-29_release-batch-delete.md` §6）。事后复盘把根因归到三层，
其中**交互层**的问题是：删除的确认弹窗只说了"会清除顺序记录、工单不受影响"，
**没有把"这一步撤不回来"写死**；删除成功后的提示也没把这层意思说透。

本轮做 §6.7 里的 A、B 两项（用户 2026-12-29 确认）：
A = 确认弹窗写明「此操作不可撤销」，B = 删除后提示强化。
C（软删除 + 回收页）与 D（流程纪律）**本轮不做**，理由见 §6。

## 2. 改动内容

### 2.1 A —— 确认弹窗写明「不可撤销」

两处入口（批次列表页行内「删除」、批次看板工具栏「删除批次」）共用同一个
`window.prompt` 弹窗，提示文案**各改一处，两处必须保持一致**。

改前：

```
删除上线批次「20261230 阿萨」（含 3 个工单）
删除后该批次的上线顺序记录会一并清除，工单本身不受影响。

请输入删除原因（必填）：
```

改后：

```
删除上线批次「20261230 阿萨」（含 3 个工单）
此操作不可撤销。
删除后该批次的上线顺序记录会一并清除，工单本身不受影响。

请输入删除原因（必填）：
```

「此操作不可撤销。」放在**批次名之后第一行** —— 弹窗正文在输入框上方，
读到的第一眼就该是"撤不回来"，而不是埋在说明文字末尾。

### 2.2 B —— 删除后的提示强化

后端 `views.delete` 成功后的跳转提示（跳回批次列表页，提示条渲染）：

| | 文案 |
|---|---|
| 改前 | `已删除批次「X」（N 个工单）。批次内的工单不再受上线顺序约束。` |
| 改后 | `已删除批次「X」（N 个工单）。删除不可撤销；批次内的工单不再受上线顺序约束。` |

三件事说全：**删的是哪个批次**（名字）、**带了几个工单**、**撤不回来了**，
最后再说工单本身没事（只是不再受顺序约束）。

> 提示条是模板里的 `{{ flash_msg }}` ⇒ Django 自动转义，**只能传纯文本**，
> 不能塞 `<strong>` 之类标签。

## 3. 改动文件清单

| 文件 | 改动 |
|---|---|
| `sql/extensions/release_batch/templates/release_batch/list.html` | 确认弹窗提示加「此操作不可撤销。」 |
| `sql/extensions/release_batch/templates/release_batch/detail.html` | 同上（两处文案必须一致） |
| `sql/extensions/release_batch/views.py` | 删除成功提示强化 |
| `docs/manuals/2026-12-28_release-batch-usage.html` | §3.7.1 与验收清单补「弹窗会明写不可撤销」 |
| `tests/test_release_batch_delete.py` | 补文案断言（列表页 / 看板 / 删除后跳转提示） |

**无迁移、无模型变更、无权限码变更、无路由变更** ⇒ 架构图不动。

## 4. 影响面

| 项 | 影响 |
|---|---|
| 已有批次 | 零影响 —— 只改文案 |
| 已有工单 | 零影响 |
| 权限 | 零影响 —— `sql.delete_releasebatch` 的判定逻辑没动 |
| 数据库 | 零影响 —— 不写库、不改表 |
| 留痕 | 零影响 —— 留痕内容（批次名 / 原因 / 工单号 / 操作人）格式不变 |
| 生产环境 | **零改动** —— 本轮只在 134 dev 验收 |

## 5. 验证（134 dev 真跑）

> 环境：134 dev（`172.20.2.134`，`/opt/archery/prod`，gunicorn 9003）—— 唯一真跑场地。
> 全部证据来自**真实 HTTP 打运行中的 gunicorn:9003**。

### 5.1 单元测试

| 范围 | 结果 |
|---|---|
| `tests/test_release_batch_delete.py` | **29 passed**（新增 2 个用例 + 4 处文案断言） |
| release_batch 全量（8 个测试文件） | **164 passed**（Phase 7 基线 162 + 本轮 2） |

新增 / 改动的断言：

| 用例 | 断言 |
|---|---|
| `test_delete_prompt_identical_on_both_entries`（新增） | 两个入口的 `rbDeleteBatch` **JS 源码逐字一致**；含「此操作不可撤销。」 |
| `test_delete_success_message_says_irreversible`（新增） | 删除后的 `?msg=` 里写着批次名 + 「删除不可撤销」 |
| `test_list_page_shows_delete_button_with_permission` | 列表页含「此操作不可撤销。」 |
| `test_board_page_shows_delete_button_with_permission` | 看板含「此操作不可撤销。」 |
| `test_list_page_hides_delete_button_without_permission` | 无权限 ⇒ 页面**不含**「不可撤销」 |
| `test_board_page_hides_delete_button_without_permission` | 无权限 ⇒ 页面**不含**「不可撤销」 |

### 5.2 真实 HTTP 验证

> ⚠️ 本轮验证**严格遵守 Phase 7 事故后的隔离纪律**：破坏性验证只发生在
> **专用测试批次**（`rb_harden_测试批次`，id=64）上，
> **绝不碰用户自己的 3 个批次**（id=13 / 26 / 42）—— 那 3 个只做只读存在性断言。
> 账号是另建的 `rb_harden_bot`（超管）/ `rb_harden_plain`（非超管、无 delete 权限）。

**20 项断言，失败 0 项：**

| 断言 | 结果 |
|---|---|
| 列表页 HTTP 200 + 含测试批次 | PASS |
| 列表页含「此操作不可撤销。」 | PASS |
| 看板 HTTP 200 + 含「此操作不可撤销。」 | PASS |
| 两处弹窗文案**逐字一致**（len 550 / 550） | PASS |
| 弹窗里「不可撤销」**紧跟在批次名之后**（读到的第一眼就是"撤不回来"） | PASS |
| 删除请求返回 302 + 跳回列表页 | PASS |
| 提示原文：`已删除批次「rb_harden_测试批次」（0 个工单）。删除不可撤销；批次内的工单不再受上线顺序约束。` | PASS |
| 删除后列表页不再出现测试批次 | PASS |
| 无权限用户：列表页 / 看板均**不含**「不可撤销」，也不含 `rbDeleteBatch` | PASS |
| 用户的 3 个批次 id=13 / 26 / 42 **全程未动**（删完再取列表页，id 集合 = `[13, 26, 42]`） | PASS |

### 5.3 全仓回归（`pytest tests/`）

**8 failed / 2 skipped** —— 与 Phase 7 的基线**逐条一致**
（7 条钉钉 OA 既有夹具 bug + 1 条 `test_probe_403_upstream.py` 既有缺陷），**本轮无新增回归**。

### 5.4 残留清零

| 断言 | 结果 |
|---|---|
| Z1 验证用测试批次残留 = 0 | PASS |
| Z2 验证用测试成员残留 = 0 | PASS |
| Z3 验证用测试留痕残留 = 0 | PASS |
| Z4 用户的 3 个批次仍在（id=13 / 26 / 42） | PASS |
| Z5 用户的 `wf#10306` 仍在 | PASS |

验证用账号 `rb_harden_bot` / `rb_harden_plain` 已**停用 + 改随机密码**
（不硬删，避免会话等 FK 断裂）。

## 6. 本轮**不做**的事

| # | 项 | 原因 |
|---|---|---|
| C | 软删除 + 「已删除批次」回收页 | 唯一能根治"不可逆"的做法，但要改模型、加迁移、改列表页 —— 属于独立一轮功能，需要单独排期与授权 |
| D | 真跑验证的流程纪律（专用账号 + 独立筛选条件） | 不产生代码变更，已固化进 agent memory（`破坏性操作只在隔离面上做`） |
| — | 把两份模板里重复的 `rbDeleteBatch` 抽成公共模板片段 | 抽了能防两处漂移，但会改模板结构；本轮只做文案，两处一致由**单测断言**守住更省事 |

## 7. 关联文件

- `sql/extensions/release_batch/views.py`
- `sql/extensions/release_batch/templates/release_batch/{list,detail}.html`
- `tests/test_release_batch_delete.py`
- `docs/manuals/2026-12-28_release-batch-usage.html`
- `docs/changelogs/2026-12-29_release-batch-delete.md`（§6 事故、§6.7 建议清单）
