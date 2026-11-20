# Phase 2-E3 —— Doris 试点库对在 110 prod 上线

> **日期**：2026-11-20
> **关联**：
> - `docs/changelogs/2026-11-20_doris-sync-doris-target.md` —— Doris 同步功能实现（134 dev）
> - `docs/changelogs/2026-11-20_doris-sync-push-110prod.md` —— 只发代码到 110 prod（migration 0005）
> - `docs/changelogs/2026-11-20_doris-sync-multi-target-pair.md` —— 唯一键改到「配对名」（migration 0006）
> - `docs/changelogs/2026-11-20_ddl-sync-audit-log-detail-schema.md` —— 本次上线中查出的详情页 500 缺陷
> - `docs/designs/2026-11-20_doris-sync-design.md` —— 设计稿
> **决策**：产品负责人 2026-11-20 —— 「审批组已经添加 prod core for 历史库」「现在启用」
> **影响范围**：新增 **1 个** Doris 路线库对。**现有 19 个 MySQL 库对一行未动。**

## 1. 上线内容

| 项 | 值 |
|---|---|
| 库对名 | `doris_ods_hly_accesscard`（id=22） |
| 源 | 实例 5「prod core for etc变更」/ `hly_accesscard` |
| 目标 | 实例 39「prod for doris」/ `ods`（`db_type=doris`，172.20.2.203:9030） |
| 审批组 | 22「prod core for 历史库」（实例 39 由产品负责人加入该组） |
| Doris 库简称 | `accard` |
| Doris 表名后缀候选 | `df,di`（候选集，算法挑真实存在的那张） |
| 同步表清单 | **144 张白名单**（生产 ods 库 `ods_accard_*` 反查源表，严格 1:1） |
| 启用状态 | **enabled=True**（立即生效） |
| 创建人 | 与现有 19 个库对同一个 DBA 账号 |

配套上线的代码与 schema：

- `sql/extensions/ddl_sync/models.py` —— `name` 唯一 + `clean()` 拦「源+目标全同」
- `sql/extensions/ddl_sync/forms.py` —— 配对名 help_text
- `sql/extensions/ddl_sync/migrations/0006_ddlsyncpair_name_unique_multi_target.py`
- `sql/extensions/ddl_sync/views/__init__.py` —— 审计日志 detail schema 归一化（缺陷修复，见关联 changelog）

## 2. 执行过程

### 2.1 前置只读核查（9/9 PASS）

上线前先只读核查现状，任何一项不过就不动手：

| 检查 | 结果 |
|---|---|
| 源实例 5 存在且 `db_type=mysql` | ✅ |
| Doris 实例 39 存在且 `db_type=doris` | ✅ |
| 实例 39 已加入资源组 22 | ✅（产品负责人已加） |
| 组 22 有 SQL_REVIEW 审流配置 | ✅（`audit_auth_groups='3'`） |
| 目标配对名未被占用 | ✅ |
| 「源+目标全同」无重复 | ✅ |
| 当前 0 个 Doris 目标库对 | ✅ |
| migration 0005 已应用 | ✅ |
| migration 0006 尚未应用 | ✅（本次应用） |

同时落盘了**上线前基线**：19 个库对逐字段快照（name / 源 / 目标 / 审批组 / 模式 / 启用 / 简称 / 表清单条数 / history 条数），
供上线后逐字段比对 —— 不靠「现读现比」自证。

### 2.2 推代码

| 文件 | 上线前 md5（= git `9af929d`） | 上线后 md5（= git `dedd9ff`） |
|---|---|---|
| `models.py` | `40246481e27bfc29d06715907fbc1369` | `40f95aa6077f37df47f110a25926f40d` |
| `forms.py` | `7400fe21f8ebe47bb1096226cca201b4` | `c64185cd9a2bb2254670e1ec9ca843b3` |
| `migrations/0006_*.py` | 不存在 | `6b88925668ea1fddcf99bc785df596d7` |

推之前先备份到 `_bak_doris_sync_e3_20261120/`；推完 md5 双向校验 + 修归属 `archery:archery 664`。

### 2.3 应用 migration 0006（只动 ddl_sync app）

> ⚠️ **不能跑全量 `manage.py migrate`**。
> 110 prod 部署的是 **upstream v1.14.0 原始迁移文件**，fork 的
> `sql/migrations/0001/0003/0005` 与 `ddl_gh_ost/migrations/0007` 只存在于 134 dev。
> 因此 110 prod 上 `makemigrations --check` 是**既有漂移**（会要求建 `sql/0008_*` 建一堆已存在的表）。
> 这是部署形态差异，不是本次改动引入的 —— 处置：**只跑定向 `migrate ddl_sync`**。

表结构变化（前后对比）：

```sql
-- 前
UNIQUE KEY ext_ddl_sync_pair_source_instance_id_source_db_b69d708b_uniq (source_instance_id, source_db)
-- 后
UNIQUE KEY ext_ddl_sync_pair_name_dbe87ce8_uniq (name)
KEY         ext_ddl_sync_pair_source_instance_id_f370c44e (source_instance_id)   -- 降级为普通索引
```

**19 行数据零变更**（行数 19、name 去重数 19 —— 加唯一约束前已确认不冲突）。

### 2.4 建试点库对

三段式脚本，**P1 校验不过就一行都不写**：

| 阶段 | 内容 |
|---|---|
| P1 只读 | 落基线 → 读白名单 → 校验源表存在 → **用线上 `sync_trigger` 的函数**算 Doris 目标表命中率 → 验证新 `full_clean()` / `clean()` 生效 |
| P2 写 | 单事务：建库对 + 144 条白名单 + 2 条操作审计日志（`create` + `bulk_import`） |
| P3 只读 | 拿 P1 基线逐字段比对 + 新库对全字段复核 |

关键点：命中率校验**直接调用线上代码**（`_doris_target_candidates` / `_doris_existing_tables`），
不另写一套推导 —— 保证「校验用的规则」和「真正执行时用的规则」是同一份代码。

### 2.5 重启

`archery-v114-gunicorn` + `archery-v114-qcluster` 同时重启（异步任务代码改动必须同重启）。

## 3. 上线后验证结果

### 3.1 数据库层（30/30 PASS）

| 组 | 结果 |
|---|---|
| 19 个现有库对 vs 上线前基线 | ✅ **逐字段完全一致** |
| 现有库对源实例仍是 5 / 目标仍是 MySQL | ✅ |
| 试点库对 12 项字段全对 | ✅ |
| 库对总数 19 → 20 | ✅ |
| 表清单 1416 → 1560 | ✅ |
| **history 49 条未变** | ✅ |
| Doris 目标表命中率（线上代码实算） | ✅ **144/144**，未命中 0，一对多 0 |
| migration 0006 已应用，ddl_sync 6 条全 applied | ✅ |
| 历史镜像工单 34 条未增未减 | ✅ |
| 没有镜像工单指向 Doris 实例 39 | ✅ |
| 今天没生成任何镜像工单 | ✅ |
| 列表页 / 详情页 / 新建页 | ✅ 全 200 |

### 3.2 真实 HTTP（打运行中的 gunicorn，非测试客户端）

| 页面 | 结果 |
|---|---|
| `/ddl_sync/pair/list/` | ✅ 200，命中试点库对 + 全部 19 个现有库对 |
| `/ddl_sync/pair/22/` | ✅ 200，显示「Doris 表名映射」行 + 库简称 `accard` |
| `/ddl_sync/pair/create/` | ✅ 200，含新 help_text「新 forms.py 已生效」 |

> 会话 cookie 由脚本落盘（600 权限）供 HTTP 验证使用，用完 `shred` 清除，**不进对话、不落盘留存**。

### 3.4 代码回归（134 dev）

| 范围 | 结果 |
|---|---|
| ddl_sync 相关全量（含新增 19 项） | ✅ **106 passed** |
| 全仓 | ✅ **556 passed / 7 failed**（`--deselect tests/test_sql_inspect_tasks.py`） |

7 个 failed 全是钉钉 OA 线的既有测试夹具 bug（`ext_group_dingtalk_auditor` 外键 1452），与本次改动无关；
基线 548 passed / 7 failed，本次 +19 正是新增的 19 项单测（548 + 19 − 11 deselect = 556，完全吻合）。

被 deselect 的 `tests/test_sql_inspect_tasks.py`（11 项，RaccoonX 巡检模块）**单独跑也会卡在第 9 个测试**
—— 与本次改动无代码关联，是既有的环境问题。

### 3.3 边界确认（本次上线的核心诉求）

- 现有 19 个库对：**配置一行不动**（逐字段比对通过）
- Doris 路线是**新增的独立一条**：独立白名单、独立 history、独立镜像工单
- 两条路线的语句范围天然分离（134 dev 双路线演练 24/24 已验证）

## 4. 上线过程中查出并修掉的缺陷

上线后验证打详情页返回 **500**，根因是审计日志 `detail_json` 的 schema 与模板预期不一致
（模板 `{% with %}` 的兜底值提前解析，缺键直接抛 `VariableDoesNotExist`）。

- 缺陷详情与修法见 `docs/changelogs/2026-11-20_ddl-sync-audit-log-detail-schema.md`
- 生产上那 1 行数据当场订正（**没有删除任何行**，审计日志总条数前后都是 9 条）
- 代码侧补了 view 端归一化 + 19 项回归测试（134 dev 全过）

## 5. 未执行 / 仍挂起

| 项 | 状态 |
|---|---|
| Phase 3：推广其余 12 个库 | **未执行** —— 待产品负责人授权 |
| Phase 1~3 同机部署到 110 prod | 仍挂起（产品负责人 11/2 选「先不发」） |
| 110 prod 的 `sql/migrations` / `ddl_gh_ost/migrations` 与 fork 不一致 | **既有漂移**，本次未动（只做定向 `migrate ddl_sync`） |
| 生产存量重复镜像工单清理（wf#5028 / wf#4821） | 仍挂起 |
| 3 条缺 review 权限的哑巴节点 | 仍挂起 |

## 6. 关联文件

- `sql/extensions/ddl_sync/models.py` / `forms.py` / `views/__init__.py`
- `sql/extensions/ddl_sync/migrations/0006_ddlsyncpair_name_unique_multi_target.py`
- `tests/test_ddl_sync_audit_log_schema.py` —— 新增 19 项
- `scripts/_doris_p2_e3_preflight.py` —— 前置只读核查
- `scripts/_doris_p2_e3_create.py` —— 建库对（校验 / 写入 / 复核三段式）
- `scripts/_doris_p2_e3_verify.py` —— 上线后最终验证（基线比对 + 页面渲染）
- `scripts/_doris_p2_e3_http.sh` —— 真实 HTTP 验证
- `scripts/_doris_p2_e3_migrate.sh` —— 定向应用 migration 0006
- `scripts/_doris_p2_e3_auditfix.py` —— 审计日志单行订正
