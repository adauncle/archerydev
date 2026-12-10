# 同步历史的「错误信息」写的是联动动作说明，不是真正的失败原因

> 日期：2026-12-10
> 类型：bugfix（审计字段语义 / 排障可见性）
> 影响模块：`sql/extensions/ddl_sync/models.py`、`sql/extensions/ddl_sync/services/sync_trigger.py`、`sql/extensions/ddl_sync/migrations/0007_ddlsynchistory_sync_note.py`、`sql/templates/detail.html`
> 关联：`docs/changelogs/2026-09-03_ddl-sync-w2-d25-error-message-semantics.md`（D25 字段语义）、`docs/changelogs/2026-12-10_ddl-sync-doris-modify-column-strip.md`（同批修的翻译层缺陷）
> 触发工单：生产 **#5233**

---

## 1. 症状

生产工单 **#5233** 详情页顶部红条：

```
错误信息: 镜像工单 #5233 status=workflow_exception → DdlSyncHistory 联动切 failed
```

DBA 看到的是一句**描述平台自己做了什么**的话（"镜像工单 #5233 状态变了 ⇒ 同步记录切 failed"），
**看不到任何失败原因**。真正的 Doris 报错
（`Can not change from nullable to non-nullable`）躺在页面下方「执行记录」表格里，
要自己翻才看得见。

**这条红字本身没有错**（联动确实发生了），错的是**占着「错误信息」这个位置却不是错误信息**。

---

## 2. 根因

### 2.1 D25 当时只解决了「成功时别写」

2026-09-03 D25 把 `error_message` 的语义收紧成「只在 failed / skipped 时写」，
并在**视图层**加了状态守卫（`detail.html` 只对 `failed` / `skipped` / `rolled_back` 渲染）。
但**写入的内容**一直没改 —— 写的仍然是那句联动说明：

`sql/extensions/ddl_sync/services/sync_trigger.py::target_workflow_status_handler()`

```python
if new_sync_status != 'synced':
    h.error_message = (
        (h.error_message + '\n') if h.error_message else ''
    ) + f'镜像工单 #{instance.id} status={instance.status} → DdlSyncHistory 联动切 {new_sync_status}'
```

⇒ 字段名叫「失败信息」，装的却是「联动说明」。
D25 解决的是**噪音**（成功时不该报错），没解决**内容**（失败时该报什么）。

### 2.2 真实失败原因其实拿得到

镜像工单的 `SqlWorkflowContent.execute_result` 里存着逐条语句的执行结果，
包含引擎原始报错（`errormessage` 字段）：

```json
[{"id": 1, "errlevel": 2, "stagestatus": "Execute Failed",
  "errormessage": "异常信息：(1105, 'errCode = 2, detailMessage = Can not change from nullable to non-nullable')",
  "sql": "ALTER TABLE `ods_agcy_agency_commission_detail_new_df` ADD COLUMN ..."}]
```

联动 handler 手里就有镜像工单对象（`instance`），**只是从来没去读它**。

---

## 3. 修法（产品负责人 2026-12-10 拍板）

> 拍板原文：「改：DdlSyncHistory 写真实失败原因，联动说明另放」

### 改动 1：`DdlSyncHistory` 新增 `sync_note` 字段

```python
sync_note = models.TextField(_("联动说明"), blank=True, default="")
```

- `error_message` ⇒ **真正的失败原因**（Doris / MySQL 引擎原始报错）
- `sync_note` ⇒ **联动说明**（"镜像工单 #5233 status=workflow_exception → DdlSyncHistory 联动切 failed"）

**零行数据变更**：新增列带 `default=""`，历史行不受影响。

迁移文件：`sql/extensions/ddl_sync/migrations/0007_ddlsynchistory_sync_note.py`（AddField，可回滚）。

### 改动 2：联动 handler 写真实失败原因

新增 `_extract_target_failure_reason(target_workflow)`：

1. 读镜像工单的 `SqlWorkflowContent.execute_result`，`json.loads` 出一组逐条结果
2. 取**第一条** `errlevel` 非 0（或 `errormessage` 非空）的记录，返回它的 `errormessage`
3. 解析失败 / 没有执行记录 / 没有报错行 ⇒ 退回按状态说话
   （`workflow_exception` → 「镜像工单执行异常，未取到具体报错」；
   `workflow_reject` → 「镜像工单被拒绝」；`workflow_abort` → 「镜像工单被中止」）

`error_message` 与 `sync_note` **各自独立写入**，互不覆盖。

### 改动 3：详情页把两者分开显示

`sql/templates/detail.html` 镜像工单 alert 块：

- 「错误信息:」后面跟的是**真实失败原因**（`error_message`）
- 新增一行「联动说明:」跟的是 `sync_note`（状态守卫跟 `error_message` 一致）

源工单的「已配置」块（列出所有镜像工单）同样分开显示。

### 不改动的部分

- **联动逻辑本身一行不动** —— 什么时候切 failed / skipped / synced 的判定规则完全不变
- D25 的「synced 时不写 error_message」语义不变
- `skipped` 状态的行（白/黑名单不匹配、目标表不存在、语句不支持同步等）**不受影响** ——
  它们的 `error_message` 本来就是真实原因，`sync_note` 为空

---

## 4. 存量数据的处理

历史行的 `error_message` 里装的是旧的联动说明文案。
本次修复**只改写入、不改历史**（避免在没有逐行核对的情况下批量改生产审计数据）。

⇒ 历史行在页面上仍显示旧文案（`sync_note` 为空 ⇒ 「联动说明」行不显示）。
⇒ **#5233 这三条历史行**（DdlSyncHistory #452 / #453 / #454）由**一次性回填脚本**处理：
   从镜像工单 #5233 的 `execute_result` 抽出真实报错写进 `error_message`，
   把旧的联动说明搬进 `sync_note`。

回填脚本随 110 prod 发布一起执行（属生产数据写入，**需产品负责人当轮明确授权**）；
脚本是**幂等**的（只处理 `sync_note` 为空且 `error_message` 命中旧文案格式的行）。

---

## 5. 验证

> 环境：134 dev（`172.20.2.134`，`/opt/archery/prod`，端口 9003）—— 唯一真跑场地。

### 5.1 单测 —— 15/15 通过

新增 `tests/test_ddl_sync_error_message_real_reason.py`（15 项）：

| 组 | 覆盖点 |
|---|---|
| A | `_extract_target_failure_reason()` —— 从 `execute_result` 抽第一条 `errlevel != 0` 的 `errormessage`；没有 errlevel 行时取任何带报错文案的行；**三种退路**（执行记录为空 / JSON 非法 / 不是 list）；`workflow_reject` → 「被拒绝」、`workflow_abort` → 「被中止」 |
| B | 联动 handler —— `error_message` = 真实报错、`sync_note` = 联动说明、两者互不串位；**D25 语义保留**（synced 时两者都不写）；`workflow_reject` → `skipped` + 真实原因；模型上有 `sync_note` 字段 |
| C | 详情页 —— 镜像工单页与源工单页都把「错误信息」与「联动说明」分开渲染，**并断言两者位置不串**（真实原因在「错误信息」段内、联动说明不在该段内） |

```bash
python scripts/_pytest134.py "tests/test_ddl_sync_error_message_real_reason.py" --reuse-db
# 15 passed
```

### 5.2 134 dev 端到端 —— 真失败 + 真联动

脚本 `scripts/_e2e_doris_modify_column_134.py` 的 E5 组：**用 134 dev Doris 真跑出来的
`Can not change from nullable to non-nullable` 报错**（不是编造的字符串），
按 Archery 的执行记录格式写进镜像工单的 `execute_result`，再触发联动：

| 断言 | 结果 |
|---|---|
| E5.1 ★ 联动后 `sync_status=failed` | ✅ |
| **E5.2 ★ `error_message` = 真实 Doris 报错**（`Can not change from nullable to non-nullable`） | ✅ |
| **E5.3 ★ 联动说明挪进了 `sync_note`**（`镜像工单 #N status=workflow_exception → DdlSyncHistory 联动切 failed`） | ✅ |
| **E5.4 ★ `error_message` 里不再有联动说明** | ✅ |

DB 侧测试数据在 `transaction.atomic()` 内造，收尾显式 `transaction.set_rollback(True)` 回滚。

### 5.3 A/B 对照

把 134 dev 的 `sync_trigger.py` 换回改动前版本跑同一套脚本 ⇒
**E5.2 / E5.3 / E5.4 三项失败**（`error_message` 里装的是联动说明、`sync_note` 是空串），
改动后三项全过。

### 5.4 全仓回归 —— 零回归

改动前基线 **747 passed / 7 failed** ⇒ 改动后 **786 passed / 7 failed**
（= 基线 747 + 新增单测 24 + 24），7 个 failed 与改动前**逐条一致**
（钉钉 OA 线既有夹具 bug `ext_group_dingtalk_auditor` 外键 1452）。

### 5.5 迁移

`ddl_sync.0007_ddlsynchistory_sync_note` —— `AddField`，可空 + `default=""`，
**零行数据变更**（Django 在 MySQL 上生成 `longtext NOT NULL`，不带 DEFAULT）。

134 dev 已执行：`Applying ddl_sync.0007_ddlsynchistory_sync_note... OK`，
`showmigrations ddl_sync` 全部 `[X]`。

110 prod 已执行（2026-12-10 17:15，MySQL 5.7.44 通过）：`Applying ... OK`。

> 踩坑：`pytest --reuse-db` 复用的旧测试库**不会自动加新列**
> ⇒ 报 `Unknown column 'sync_note' in 'field list'`。
> ⇒ 补列要照抄 Django 生成的真实定义（MySQL 的 TEXT **不能带 DEFAULT**，
> 写 `DEFAULT ''` 会报 `BLOB, TEXT, GEOMETRY or JSON column 'sync_note' can't have a default value`）。

### 5.6 上线与历史行回填（110 prod，2026-12-10 17:15~17:16）

> 产品负责人当轮明确授权「发布 + 一起跑历史行回填」。
> 部署明细与回滚命令见 `docs/changelogs/2026-12-10_ddl-sync-doris-modify-column-strip.md` §6。

**生产复验 26/26 通过**（`scripts/_doris_modify_prod_verify_110.py`，不写任何生产业务数据）：

| 断言 | 结果 |
|---|---|
| P3 #452/#453/#454 `error_message` = 真实 Doris 报错、`sync_note` = 联动说明、两者不串 | ✅ |
| **P4 `/detail/5233/` HTTP 200：「错误信息:」后面是真实报错、「联动说明:」后面是联动文案** | ✅ |
| P5 零副作用对账（DdlSyncHistory 464 / SqlWorkflow 5224 / DdlSyncAuditLog 39） | ✅ |
| 部署后 journal 0 条 error / traceback / exception / critical | ✅ |

**历史行回填**（`scripts/_backfill_sync_note_110.py`，**幂等、只 UPDATE、不删行**）：
共命中 **6 行**（#5233 的 3 行 + #34 / #35 / #42 三行同样是老文案），真实原因全部成功抽出：

| history id | 回填后的真实失败原因 |
|---|---|
| 34 | `列 'factoring_capital_user_pay.rebate_service_base' 已存在.` |
| 35 | `列 'factoring_capital_repayment_schedule.hly_rebate_service_base' 已存在.` |
| 42 | `表 'hly_whitebar.deduct_way_change_record' 不存在.` |
| 452 / 453 / 454 | `异常信息：(1105, 'errCode = 2, detailMessage = Can not change from nullable to non-nullable')` |

回填后复核：`remaining_old_style_failed_rows` = **0**；
`DdlSyncHistory` 总数 464 **不变**（只 UPDATE，不 INSERT / 不 DELETE）。

---

## 6. 踩坑

1. **字段名不副实比缺字段更糟** —— `error_message` 装着联动说明，
   DBA 会以为平台报错了但看不出错在哪。⇒ 字段语义要对齐名字，
   装不下就**另开一个字段**（`sync_note`），不要硬塞。
2. **「成功时别写」不等于「失败时写对了」** —— D25 只修了前半截，
   页面守卫再严也挡不住「显示的是一句废话」。
3. **真实原因往往就在手边** —— 联动 handler 手里就有镜像工单对象，
   `execute_result` 里存着引擎原始报错，只是没人去读。
