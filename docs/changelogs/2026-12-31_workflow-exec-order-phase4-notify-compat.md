# 上线批次 Phase 4 —— 通知通道取值：既有通道保持上游写法，只有批次事件容错

> **日期**：2026-12-31
> **阶段**：Phase 4（110 prod 发布）—— 发布前的**行为修正**
> **关联变更**：`docs/changelogs/2026-12-28_workflow-exec-order-phase2.md` §3.5（当初引入容错写法的地方）
> **关联文档**：`docs/changelogs/2026-12-31_workflow-exec-order-phase4-precheck.md` §4.1

---

## 1. 症状

110 prod 的只读预检（Phase 4 步 1）逐行核对 `sql/notify.py` 时发现：
三个 webhook 通道（钉钉群 / 飞书群 / 企微群）取资源组的方式，与 110 prod 现网**不一样**：

| | 110 prod 现网（上游） | 发布候选版 |
|---|---|---|
| 取资源组 | `ResourceGroup.objects.get(group_id=self.audit.group_id)` | `ResourceGroup.objects.filter(group_id=...).first()` |
| 资源组已被删时 | 抛 `DoesNotExist` ⇒ `auto_notify` 记一条 **ERROR** | **静默跳过**（不记错） |
| `group_id` 为 0 / 空 | 照常 `get()` ⇒ 抛异常 | 直接 `return`（静默） |

⇒ 这不是「批次功能顺带改的」，而是**把既有通知通道的行为一起改了**，
且**降低了既有场景的可观测性**（原来有 ERROR 日志，改完没有了）。

## 2. 根因

Phase 2（2026-12-28）为了让**批次事件**能复用既有通道，把三个通道的 webhook 取值
从 `send()` 里的「急切 `get()`」改成了「惰性 `filter().first()`」，
理由是批次事件的 `group_id` 可能为 0 或指向已删除的资源组。

问题是：这个改法**作用在通道本身上**，而不是作用在「批次事件」上 ⇒ 既有工单事件被一起改了。

## 3. 修法（只对批次事件容错）

取值逻辑收进 `Notifier.group_webhook(field_name)`，**按事件类型分叉**：

```python
def group_webhook(self, field_name: str) -> str:
    if self.release_batch_event is not None:          # 批次事件 ⇒ 容错
        group_id = getattr(self.audit, "group_id", 0) or 0
        if not group_id:
            return ""
        resource_group = ResourceGroup.objects.filter(group_id=group_id).first()
        return getattr(resource_group, field_name) if resource_group else ""
    # 既有工单事件 ⇒ 保持上游写法（取不到抛 DoesNotExist ⇒ auto_notify 记 ERROR）
    return getattr(ResourceGroup.objects.get(group_id=self.audit.group_id), field_name)
```

三个通道的 `send()` 统一改成 `self.group_webhook("...")`，
**既有路径的语义与上游逐字等价**（同一条 `get()`、同一个异常、同一个记错位置）。

### 与 110 prod 现网的最终差异

`git diff --no-index`（prod 现网副本 vs 本地）显示：三个 webhook 通道的**既有路径**已
**完全回到上游写法**；相对 prod 现网的改动**只剩新增**（批次事件支持），
不再有任何「既有逻辑被改」的部分 ⇒ **prod 冒烟不必再单独验既有通知通道**
（原冒烟清单第 7 项随之作废，见 §5）。

## 4. 验证

新增 `tests/test_release_batch_notify_webhook.py`（12 条用例）：

| 维度 | 断言 |
|---|---|
| **走的哪条 API** | 既有事件 ⇒ 只调 `objects.get`（**不是** `filter().first()`）；批次事件 ⇒ `filter().first()` |
| **既有事件 + 资源组已删** | 仍抛 `ResourceGroup.DoesNotExist`（上游原行为） |
| **批次事件 + 资源组已删** | 静默跳过（不抛异常、不发送） |
| **批次事件 + group_id=0** | 静默跳过（连查库都不查） |
| **既有事件 + 资源组存在** | 照常发送（钉钉 webhook 内容逐字断言） |
| **批次事件 + 资源组存在** | 照常发送（容错写法没把正常场景弄坏） |
| **既有事件 + webhook 为空** | 不发也不抛（上游原行为） |

> 用「**走的哪个 API**」这条断言的原因：光断言「抛不抛异常」区分不了两条实现
> —— 只要容错写法也让它抛，就测不出区别；反过来也一样。
> 所以两层断言一起上：**API 层**（`get` vs `filter().first()`）+ **语义层**（抛 / 不抛 / 发 / 不发）。

## 5. 连带影响

| 项 | 变化 |
|---|---|
| `docs/changelogs/2026-12-31_workflow-exec-order-phase4-precheck.md` §4.1 | 已同步改写（原描述有误：webhook 取值在**各通道的 `send()`** 里，不在 `__post_init__`） |
| 同上 §6 冒烟清单 | 第 7 项「既有通知通道」**作废** —— 既有通道已回到上游写法，无需单独验 |
| 同上 §8 遗留与风险 | 「`sql/notify.py` 行为改变」一项**关闭** |
| 同上 §3 差异表 | `sql/notify.py` 的处置从「整体覆盖 + 单独冒烟既有通知」改为「**整体覆盖即可**」 |
| 110 prod 段 1 发布 | 不受影响（本次改动在发布**之前**完成，段 1 落位的仍是修正后的版本） |
