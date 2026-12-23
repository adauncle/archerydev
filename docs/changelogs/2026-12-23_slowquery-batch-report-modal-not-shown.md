# 慢查分析 —— 批次详情里的「看报告」按钮打不开报告弹窗

> 日期：2026-12-23
> 类型：缺陷修复（Phase 3 交付物的交互缺陷）
> 关联变更：`docs/changelogs/2026-12-23_slowquery-phase3-batch-topn-progress.md`
> 验证环境：**134 dev**（唯一真跑场地）；**110 prod 零变更**

---

## 1. 症状

第三个 tab「分析报告」→ 点某批次的 **「详情」** → 弹窗里每条有个 **「看报告」** 按钮 →
点它之后：**报告内容确实加载了**（`#slowquery_report_body` 里有完整报告），
**但报告弹窗根本没显示** ⇒ 用户点了没反应，什么也看不到。

2026-12-23 在 134 dev 用浏览器探针实测（批次 46）：

```
=== 点「看报告」之前 ===
  batchModal : display=block  cls=modal fade in
  reportModal: display=none   cls=modal fade
  bodyClass  : modal-open

=== 点「看报告」之后 ===
  batchModal : display=none   cls=modal fade box=0x0
  reportModal: display=none   cls=modal fade box=0x0   ← ★ 弹窗没开
  bodyClass  : (空)
  reportLen  : 5117                                       ← ← 内容其实在
```

⇒ **报告渲染没问题，是弹窗没弹出来**。

## 2. 根因

**两个独立的小缺陷叠在一起**：

### 根因 ①（主因）：`slowquery_load_report()` **只填内容、从不 show 弹窗**

`slowquery_load_report()` 的职责只有「AJAX 取报告 → 填 `#slowquery_report_body`」，
**里面没有 `$('#slowquery_report_modal').modal('show')`**。

- 「单条分析」那条路（明细 tab 的 `.slowquery-analyze-btn`）之所以正常，
  是因为 `slowquery_analyze_single()` **自己**先 show 了弹窗（带"正在分析…"占位），
  拿到结果后再调 `slowquery_load_report()` 填内容 —— **顺手把 show 补上了**。
- 「批次详情 → 看报告」这条路**没有任何人 show 弹窗**
  ⇒ 内容填进去了，弹窗始终是 `display:none`。

### 根因 ②（叠加）：Bootstrap 3 的 modal show/hide **顺序坑**

批次详情按钮原本的 onclick 是：

```js
slowquery_load_report(it.id); $('#slowquery_batch_modal').modal('hide')
```

即使把 show 补上，**「先 show 报告、再 hide 批次」** 这个顺序在 Bootstrap 3.3.7 下
也会出问题：hide 的收尾会把 body 的 `modal-open` 摘掉、并影响刚 show 的那个弹窗。

## 3. 修法

### 3.1 `slowquery_load_report()` 自己负责 show 弹窗

任何人调它都能拿到一个**可见**的弹窗 ⇒ 以后新增调用点不会再踩同一个坑。
（单条分析路径重复 show 是幂等的，无副作用。）

### 3.2 新增 `slowquery_open_report_from_batch(itemId)`：**先关批次弹窗，关完再开报告弹窗**

```js
function slowquery_open_report_from_batch(itemId) {
    var $batch = $('#slowquery_batch_modal');
    var open = function () {
        slowquery_report_md = '';
        $('#slowquery_report_meta').text('');
        $('#slowquery_report_body').html('<p ...>正在加载报告…</p>');
        $('#slowquery_report_modal').modal('show');
        slowquery_load_report(itemId);
    };
    if ($batch.hasClass('in')) {
        $batch.one('hidden.bs.modal', open);   // ★ 等批次弹窗真的关掉再开报告
        $batch.modal('hide');
    } else {
        open();
    }
}
```

批次详情里的按钮改成调它。

## 4. 改动文件

| 文件 | 改什么 |
|---|---|
| `sql/templates/slowquery.html` | `slowquery_load_report()` 补 show；新增 `slowquery_open_report_from_batch()`；批次详情按钮改调它 |

## 5. 验证

> 结果见 §6。

## 6. 验收结果（134 dev 真跑）

### 6.1 浏览器探针（改前 → 改后）

同一段探针（`probe_report_modal.js`），点「看报告」之后读两个弹窗的计算样式：

| | 改前 | 改后 |
|---|---|---|
| `slowquery_report_modal` | `display=none` `cls=modal fade` `box=0x0` | **`display=block` `box=1680x1050`** |
| `slowquery_batch_modal` | `display=none` | `display=none`（正常关掉） |
| `body.modal-open` | 被摘掉 | 报告弹窗打开期间保持 |

### 6.2 浏览器 E2E

`slowquery_rewrite_guard_e2e.js`（真实 Chrome + 真实 gunicorn + 真实登录表单）
**PASS 19 / FAIL 0**，其中两条是本 bug 的回归断言：

```
PASS N01 报告弹窗**真的可见**  block 1680x1050
PASS N02 报告弹窗**真的可见**  block 1680x1050
```

（判据：报告弹窗 `display !== none` **且** 渲染盒尺寸 > 0 —— 只查 `innerText` 会漏，
因为 `innerText` 对隐藏元素也返回内容。）

### 6.3 回归

Phase 3 浏览器 E2E 重跑 **PASS 48 / FAIL 0**（模板改动没打破批量/进度/批次列表流程）。

