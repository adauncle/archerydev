# 一键配是覆盖模式但没有二次确认 —— 误点一次就毁掉已配好的清单

> **日期**：2026-11-20
> **关联**：`docs/changelogs/2026-11-20_ddl-sync-compute-diff-doris.md`（同一批交付）
> **影响面**：所有库对的「一键配」按钮（生产 20 个库对）
> **数据影响**：点错一次 → 该库对的**同步清单被清空重建** → 该库对彻底不同步

## 1. 现象

Doris 试点库对 `doris_ods_hly_accesscard`（id=22）配好了 **144 张白名单**，
在库对详情页点「一键配 (640 张)」就会：

1. `one_click_setup` 第一步 `DdlSyncTable.objects.filter(pair=pair).delete()` → **144 张白名单全没了**
2. 再 bulk_create 640 张**黑名单**（因为 compute_diff 算错了，见关联 changelog）
3. 结果：该库对**一条都不会再同步**，而且 DBA 从界面上看不出发生了什么

弹窗里只有「预览: 白名单 0 张 + 黑名单单 106 张 = 106 条记录」这种字样，
**没有任何「现有 N 张配置会被删除」的提示**，也没有二次确认。

## 2. 根因

### 2.1 覆盖是硬编码的，且前端无确认

`services/one_click_setup.py`：

```python
with transaction.atomic():
    # 1. DELETE 现有 DdlSyncTable (覆盖模式, D8 阶段 2 modal UX 提示 "覆盖现有配置")
    deleted_count, _ = DdlSyncTable.objects.filter(pair=pair).delete()
```

`static/ddl_sync/pair_detail.js` 的 `confirmOneClickSetup()` 直接 POST，
**中间没有任何确认步骤**，DBA 点「🎯 一键配 (N 张)」就直接执行。

后端也没有闸口：只要请求带了 `accept_whitelist` / `accept_blacklist` 就直接删。

### 2.2 附带发现：「增量添加」单选项是个摆设

弹窗里有个单选项：

```html
<input type="radio" name="one-click-mode" value="overwrite" checked> 覆盖现有配置 (DELETE 现有 DdlSyncTable + bulk_create)
<input type="radio" name="one-click-mode" value="incremental"> 增量添加 (保留现有, 只 add 新表)
```

但**前端 JS 从来不读 `one-click-mode`，后端也没有 mode 参数** ——
不管 DBA 选哪个，端点永远是覆盖。

⇒ 界面上给了一个「非破坏性」的选项，实际行为却是破坏性的。
这比没有这个选项更危险：DBA 为了「保险」选了增量添加，结果照样被清空。

## 3. 修法

### 3.1 「增量添加」真实现（mode 参数贯通前后端）

`services/one_click_setup.py` 加 `mode` 参数：

| mode | 行为 |
|---|---|
| `overwrite`（默认，保持向后兼容） | 原行为：DELETE 现有清单后重建 |
| `incremental` | **不删现有**，只 add 清单里没有的；已存在的跳过并计入 `skipped_count` |

增量模式下黑名单优先语义与 `_should_sync` 对齐：同一张表同时出现在白/黑名单里时，
按黑名单算（`_should_sync` 第 1 条就是「在黑名单 → 不同步」）。

### 3.2 覆盖模式加二次确认（前后端两道）

**前端**（`pair_detail.js`）：覆盖模式且该库对已有配置时，弹确认框，
**明确写出将删除的条数**：

```
当前库对已有 144 张同步表配置。
一键配【覆盖模式】会先删除现有 144 条配置, 再写入白名单 29 张 + 黑名单 77 张。
确认覆盖？
```

**后端**（`views/api_views.py`）：覆盖模式 + 库对已有配置 + 请求没带
`confirm_overwrite=true` → 直接 **400 拒绝**，并把「将删除 N 条」写进错误消息。

⇒ 光靠前端绕过不了；直接调 API 也会被明确拒绝，不会静默删数据。

增量模式**不需要**确认（不破坏现有配置）。

## 4. 验证

### 4.1 单测（134 dev）

新增 `tests/test_ddl_sync_one_click_overwrite.py`（12 项），全过：

| 用例 | 覆盖 |
|---|---|
| `test_overwrite_without_confirm_is_rejected` | ★ 未确认 → 400 且一行没删 |
| `test_reject_message_states_how_many_will_be_deleted` | ★ 消息写明将删除几条 + 怎么绕过 |
| `test_overwrite_with_confirm_works` | 带确认 → 正常覆盖 |
| `test_overwrite_without_existing_config_needs_no_confirm` | 原本没配置时不需要确认（老调用方不受影响） |
| `test_incremental_does_not_delete_existing` | ★ 增量不删现有 |
| `test_incremental_skips_existing` | 已存在跳过、计入 skipped |
| `test_incremental_blacklist_wins` | 同表既白又黑 → 按黑名单 |
| `test_incremental_does_not_touch_existing_sync_type` | 增量不修改已有行 |
| `test_invalid_mode_is_rejected` / `test_non_array_input_is_rejected` | 参数校验 |
| `test_overwrite_is_default_mode` | 不传 mode 默认覆盖（向后兼容） |
| `test_duplicate_input_does_not_crash` | 重复勾选不撞 unique_together |

### 4.2 134 dev 端到端真跑（打真实路由，25/25）

| 断言 | 结果 |
|---|---|
| 覆盖模式未确认 → 400 | ✅ |
| **未确认时现有配置一行都没删** | ✅ |
| 未确认时白名单内容没变 | ✅ |
| 拒绝响应是 JSON（不是错误页）且带业务消息 | ✅ |
| 增量模式 → 200，`deleted_count = 0` | ✅ |
| 增量模式保留原有白名单 + 新增新表 | ✅ |
| 覆盖模式已确认 → 正常覆盖，清单 == 真值 | ✅ |
| `_should_sync` 与 compute_diff 建议白名单一致 | ✅ |
| 演练产物清理干净 | ✅ |

### 4.3 110 prod 上线后复验

覆盖闸口的验证**整体包在外层 `transaction.atomic()` 里、测完强制回滚** ——
万一闸口没生效，DELETE 也只在事务里发生，不会落库。

| 断言 | 结果 |
|---|---|
| 闸口响应是 JSON（不是错误页） | ✅ |
| 覆盖未确认 → 400 | ✅ |
| 错误消息写明将删除的条数（144 条） | ✅ |
| 错误消息提示 `confirm_overwrite` / `incremental` | ✅ |
| 事务回滚后 id=22 清单**逐条一致** | ✅ 144 → 144 |
| 没有多出探针表名 | ✅ |

### 4.4 回归

ddl_sync 相关全量 **128 passed**（原 106 + 新增 22）；真实 HTTP 打运行中的 gunicorn **9/9**。

## 5. 关联文件

- `sql/extensions/ddl_sync/services/one_click_setup.py` —— `mode` 参数 + 增量分支
- `sql/extensions/ddl_sync/views/api_views.py` —— `confirm_overwrite` 闸口
- `sql/extensions/ddl_sync/static/ddl_sync/pair_detail.js` —— 读 mode + 二次确认弹框
- `sql/extensions/ddl_sync/templates/ddl_sync/pair_detail.html` —— 按钮带 `data-existing-count`
- `tests/test_ddl_sync_one_click_overwrite.py` —— 新增单测
