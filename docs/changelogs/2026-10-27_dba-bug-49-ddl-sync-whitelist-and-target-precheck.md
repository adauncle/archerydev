# DBA-bug 49：DDL 跨库同步 —— 白名单真正生效 + 目标库表存在性预检

- 日期：2026-10-27
- 拍板人：产品负责人（2026-10-27 18:05，三项决策）
- 关联：[[2026-09-16_v0-gh-ost-smart-mode]]（无）、[[2026-09-01_ddl-sync-w2-d9-sync-trigger]]（白/黑名单初版）

## 现象

2026-10-27 17:58，业务方 wf#5020（`#25458 【ETC】展期代扣方式变更记录优化`，
实例 `prod core for etc变更` / 库 `hly_whitebar`）审批通过后，
自动生成历史库镜像工单 **wf#5021**，执行时失败：

```
表 'hly_whitebar.deduct_way_change_record' 不存在
```

wf#5021 `status=workflow_exception` → `DdlSyncHistory` 联动切 `failed`。

## 根因（生产只读诊断确认）

### 根因 1：黑名单语义 = "不在黑名单就同步"

`sql/extensions/ddl_sync/services/sync_trigger.py::_should_sync()` 原逻辑：

```python
if pair.sync_mode == "blacklist":
    in_blacklist = DdlSyncTable.objects.filter(
        pair=pair, table_name=table_name, sync_type="blacklist"
    ).exists()
    return not in_blacklist        # ← 不在黑名单 = 要同步
else:
    in_whitelist = DdlSyncTable.objects.filter(
        pair=pair, table_name=table_name, sync_type="whitelist"
    ).exists()
    return in_whitelist
```

**blacklist 模式下 `sync_type="whitelist"` 的条目完全不被查询** —— 白名单是死条目。

生产 19 个库对**全部是 blacklist 模式**，但清单里绝大多数是 whitelist 条目：

| 库对 | 清单总数 | 白名单 | 黑名单 |
|---|---|---|---|
| hly_accesscard | 607 | 439 | 168 |
| hly_usercenter | 209 | 159 | 50 |
| hly_whitebar | 108 | 69 | 39（当时） |

DBA 在「同步表清单」里配的白名单条目**一条都不生效**，而页面把它们和黑名单条目
混在一起展示、不说明哪个模式哪个清单权威 → DBA 误判"没配 = 不同步"，实际"没配 = 同步"。

### 根因 2：目标历史库根本没有这张表

| | 表数 | `deduct_way_change_record` |
|---|---|---|
| 源库 `hly_whitebar` | 109 | ✅ 存在 |
| 目标历史库 `hly_whitebar` | **70** | ❌ **不存在** |

业务库表比历史库多 39~40 张（历史库是定期归档快照，新表不会自动建过去）。
这类表的 DDL 同步，生成的镜像工单 **100% 失败**。

### 时间线（审计日志 + 工单时间戳确认）

| 时间 | 事件 |
|---|---|
| 16:52:14 | 源工单 wf#5020 发起 |
| 17:58:39 | 镜像工单 wf#5021 生成 → 执行失败（目标库无表） |
| **18:05:52** | DBA 用「一键配」把该表补加进黑名单（`DdlSyncAuditLog` #19，operator=mkq，白69/黑40） |

→ 触发时该表**确实不在黑名单**（当时黑名单 39 条），根因 1 成立。

## 三项拍板（2026-10-27 18:05）

1. **目标历史库没有这张表 → 不生成镜像工单**，记 `sync_status="skipped"` + 明确原因
2. **让白名单真正生效**（白名单强制同步 + 黑名单强制排除）
3. 先 134 dev 验证再上生产

## 影响面分析（生产实测，2026-10-27）

"改成必须白名单才同步" vs 旧逻辑：

| 库对 | 源表 | 目标表 | 白 | 黑 | 冲突 | 旧同步 | 新同步 | 减少 |
|---|---|---|---|---|---|---|---|---|
| hly_accesscard | 620 | 445 | 439 | 168 | 0 | 454 | 439 | **15** |
| hly_crontab | 21 | 18 | 18 | 2 | 0 | 19 | 18 | **1** |
| 其余 17 个 | | | | | 0 | | | **0** |
| **合计** | 1430 | 1111 | 1098 | 318 | **0** | 1114 | 1098 | **16** |

**关键结论**：
- 19 个库对里 **17 个行为完全不变**，总同步量只减少 **16 张表**
- **白名单表 100% 在目标库存在**（1098/1098）→ 白名单本来就是 DBA 精心配的"两边都有的表"
- **白/黑名单冲突 0 条** → 不存在优先级争议
- 现有配置实际上已经是"白名单等价"的（靠黑名单兜住所有目标库没有的表）

→ 改动风险远低于预期，可以放心做。

## 设计

### 一、白名单成为同步范围（两种模式统一）

```
判定顺序:
  1. 在黑名单        → 不同步   (显式排除, 优先级最高)
  2. 不在白名单      → 不同步   (★ 本次核心变化: 清单成为真正的同步范围)
  3. 在白名单        → 同步     (显式确认)
```

`pair.sync_mode` 保留但不再影响判定结果（blacklist / whitelist 行为一致）。
白名单 = 同步范围，黑名单 = 从范围里排除。

### 二、目标库表存在性预检

生成镜像工单**之前**查目标历史库有没有这张表：

- 有 → 正常生成镜像工单
- 没有 → **不生成**，记 `sync_status="skipped"`，`error_message` 写明
  「目标历史库无此表（源库有/历史库无），跳过同步」
- 目标库连不上（查询失败）→ 同样跳过（保守，不能确认就不生成）

预检是只读 `information_schema.TABLES` 查询，开销极低。

## 四处改动

| 文件 | 改动 |
|---|---|
| `services/sync_trigger.py` | `_should_sync()` 白名单范围语义；新增 `_target_table_exists()`；`workflow_passed_handler` 加预检 |
| `views/__init__.py` | pair_detail 传白/黑名单生效数给模板 |
| `templates/ddl_sync/pair_detail.html` | 显示当前模式实际语义说明 + 生效计数 |
| `tests/test_ddl_sync_bug49.py` | **新增**：16 条回归测试（含 A/B 证明能抓住预检自毁 bug） |

## 向后兼容

- 现有 19 个库对行为变化：仅 16 张表不再同步（见上表）
- 需要同步新表时，DBA 用「一键配」把表加进白名单即可（该流程已存在且被使用过）
- `DdlSyncHistory` 新增 skipped 记录，不影响既有数据
- 页面新增语义说明，不改任何现有字段名

## 验证结果（134 dev 真跑，2026-10-27 18:20）

脚本 `scripts/_b49_e2e.py`（跑完自动清理所有演练残留），
**21 PASS / 0 FAIL**，6 个场景全绿：

| # | 场景 | 期望 | 实测 |
|---|---|---|---|
| S1 | 白名单内、目标库有表 | 生成镜像工单 | ✅ `syncing`，镜像工单 `db_name=b49_tgt`、`status=workflow_manreviewing`、SQL 内容正确 |
| S2 | 白名单外、目标库有表 | 不生成 | ✅ `skipped`（白/黑名单不匹配 orphan） |
| S3 | 黑名单内 | 不生成 | ✅ `skipped` |
| S4 | 白+黑名单冲突 | 黑名单优先，不生成 | ✅ `skipped` |
| S5 | 白名单内、**目标库无表** | 不生成 | ✅ `skipped`，原因「目标历史库 b49_tgt.t_no_tgt 无此表 (源库有/历史库无), 跳过同步」 |
| S6 | **目标库连不上** | 保守跳过 | ✅ `skipped`，原因「查目标历史库 b49_tgt.t_in_wl 失败 ((2003, Connection refused), 保守跳过同步」 |

**A/B 对照（整条流水线口径）**：老流水线 = 只看黑名单、无预检；新流水线 = 白名单圈范围 + 目标库预检。

| 表 | 老流水线 | 新流水线 | 变化 | 目标库有表 |
|---|---|---|---|---|
| t_in_wl | 生成工单 | 生成工单 | 不变 | 有 |
| t_not_in_wl | 生成工单 | 不生成 | ★变了 | 有 |
| t_in_bl | 不生成 | 不生成 | 不变 | 有 |
| t_both | 不生成 | 不生成 | 不变 | 有 |
| t_no_tgt | 生成工单 | 不生成 | ★变了 | 无 |

→ **只有 2 张表行为变化**（与生产影响面分析的"只差 16 张表"同向、量级一致）。

**真实故障复现**：直接对目标库执行 `ALTER TABLE b49_tgt.t_no_tgt ADD COLUMN c_new INT NULL`
→ MySQL 返回 `errno=1146 Table 'b49_tgt.t_no_tgt' doesn't exist`，
与生产 wf#5021 的报错同款 —— 证明预检拦下的确实是**必然失败**的操作。

**残留检查**：MySQL 库 `b49*` = 无；库对 / 清单 / 工单 / history / 实例 = 0。

### UI 渲染检查（134 dev，脚本 `scripts/_b49_ui_check.py`）

**7 PASS / 0 FAIL**。用 Django test client 真实 GET `/ddl_sync/pair/<id>/`（HTTP 200，len≈57.9KB），
断言页面确实渲染出「同步范围说明」alert，且白/黑名单生效数正确：

```
同步范围说明： 只有白名单里的 3 张表会同步到历史库；
黑名单里的 2 张表被排除； 清单里没有的表一律不同步。
另：即使在白名单里，若目标历史库没有对应的表，也不会生成镜像工单
（历史库同步的前提是两边有对应的表）。
```

> 踩坑：断言必须对**去标签后的纯文本**做。模板里 `没有对应的表` 被 `<strong>` 包着，
> 原始 HTML 里不连续，直接 `in html` 会误判 FAIL。

### E2E 抓到的真 bug（已修）

第一轮 E2E 里 S1 失败：`history=(no history)` —— 白名单内的表**一条 history 都没写**，
说明 handler 提前 return 了。定位到预检这段代码：

```python
kept_alters, target_missing_alters = [], []   # ← 把 kept_alters 清空了
for alter in kept_alters:                       # ← 遍历空列表
    ...
    kept_alters.append(alter)                   # ← 永远执行不到
```

清空 → 遍历空列表 → `kept_alters` 恒为空 → `if not kept_alters: continue`
→ **一个镜像工单都不会生成，100% 静默失效**（连 history 都不写，问题完全不可见）。

修法：用新变量 `still_kept` 收集，最后再赋回 `kept_alters`：

```python
target_missing_alters = []
still_kept = []
for alter in kept_alters:
    _exists, _reason = _target_table_exists(pair, alter["table"])
    if _exists:
        still_kept.append(alter)
    else:
        target_missing_alters.append((alter, _reason))
kept_alters = still_kept
```

> 这只 bug 如果只做 dry-run / 只看代码是发现不了的 —— 单测断言的是
> `_should_sync()` 的返回值，跟 handler 内部的列表流转无关。
> 只有真跑完整链路才会暴露。**这就是必须端到端真跑的原因。**

### 回归测试（新增 `tests/test_ddl_sync_bug49.py`）

按项目规则「关键业务逻辑必须有覆盖」，补了 16 条 pytest（全部 mock，不依赖真实 MySQL）：

| 组 | 条数 | 覆盖 |
|---|---|---|
| `_should_sync()` | 5 | 白名单成员同步 / 清单外不同步 / 黑名单不同步 / 白+黑冲突黑名单优先 / 空表名 |
| `_target_table_exists()` | 4 | 目标库有表 / 无表 / 查不动（连接异常）/ 表名为空 |
| `workflow_passed_handler()` | 7 | 白名单内生成镜像工单 ★ / 白名单外跳过 / 目标库无表跳过 ★ / 查不动跳过 / created=True 不触发 / 非 PASSED 不触发 / 多 ALTER 只拼通过的 ALTER |

**134 dev 跑通：`16 passed in 0.30s`。**

**A/B 证明测试真能抓住那只 bug**（把部署文件临时换回初版坏代码）：

| 版本 | sync_trigger.py md5 | pytest 结果 |
|---|---|---|
| 初版坏代码（kept 自毁） | `eb5affb7b7ac66fde4f2f5b6ba96b08d` | **4 failed** / 12 passed |
| 修复后 | `f3a6de72c7fb18fc3d417d8fe0328494` | **16 passed** |

失败的 4 条正是覆盖预检流程的用例（`test_handler_creates_mirror_workflow_for_whitelisted_table`
等），证明测试对目标缺陷敏感。验证后远端文件已按 md5 还原。

> 踩坑（写测试时）：把 mock patch 拆成独立 fixture 后，测试函数忘了请求它 → patch 从未生效 →
> 真实 ORM 拿假对象当主键查 → `TypeError: Field 'id' expected a number`。
> 修法：把 patch 跟"控制清单"的 fixture 绑在一起，只要请求就一定生效。

### 部署校验（134 dev）

| 文件 | md5 | 标记数 |
|---|---|---|
| `services/sync_trigger.py` | `f3a6de72c7fb18fc3d417d8fe0328494` | `DBA-bug-49` × 5 |
| `views/__init__.py` | `56976f0f326d22b373a3255832e85de1` | × 2 |
| `templates/ddl_sync/pair_detail.html` | `7dcca0f443d7024a2436abeeeb058ae1` | × 1 |

本地与远端 md5 逐字节一致；`archery-prod-gunicorn` / `archery-prod-qcluster` 均 `active`。

### 生产只读复核（110 prod，部署前，2026-10-27）

用新逻辑对生产 19 个库对重算同步范围（纯 SELECT，不写数据、不改配置）：

| 项 | 实测 |
|---|---|
| 库对总数（enabled） | 19（`sync_mode` 全部 blacklist） |
| 源库表合计 / 目标库表合计 | 1430 / 1111（目标库全部可连，0 个取不到） |
| 白/黑名单冲突 | **0** |
| 白名单表总数 | 1098 |
| **白名单表在目标库缺失** | **0** → 预检当前额外拦掉 **0 张** |
| 老逻辑同步量 | 1114 |
| 新逻辑同步量（判定口径） | 1098（−16） |
| 新逻辑同步量（预检后） | 1098（预检不额外减少） |

逐库对差异只有 2 个：

| 库对 | 老逻辑多同步 | 新逻辑多同步 |
|---|---|---|
| pair#1 `hly_accesscard` | 15 | 0 |
| pair#14 `hly_crontab` | 1 | 0 |

**结论**：与前面的影响面分析逐项吻合，差异仅 16 张表。
预检在**当前配置**下一张都拦不到（因为现有白名单正好就是"两边都有的表"），
它的价值是**兜住以后新增的源库新表** —— 也就是 10/27 这次事故的形态。
（争议表 `deduct_way_change_record` 触发时本来就在黑名单外，现已补进黑名单；
新逻辑下即使它还在白名单，也会被预检拦下。）

## 遗留

- 目标库预检每次同步多一次 `information_schema` 查询；19 个库对每次工单触发 1 次，
  开销可忽略。若未来库对数量增长到几百，可加短 TTL 缓存。
- 白名单需要 DBA 定期用「一键配」维护；新表默认不同步（符合"没配就不同步"预期）。