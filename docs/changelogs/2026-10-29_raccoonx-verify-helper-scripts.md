# RaccoonX 巡检 · 验收期只读探查脚本

- 日期：2026-10-29
- 范围：`scripts/`（工具类，无业务代码改动）
- 决策人：产品负责人
- 执行：mavis

## 背景

Phase 1 实施 + 134 dev 全量 E2E 验证（commit `42857c8` / `7b563c6`）完成后，产品负责人要**自己**在 134 dev 前台页面走一遍功能验收。

后台断言全绿 ≠ 前台能看见东西。验收前必须先搞清楚三件事，否则用户会遇到「菜单不见了 / 实例选不中 / 看不到 DDL」这类误判：

1. **菜单可见性判据是什么** —— 是不是所有账号都能看到「数据库巡检」菜单？
2. **实例下拉框里到底有哪几个实例** —— 有没有半成品 / 不可连的实例混在里面？
3. **资源组 → 实例的映射** —— 非超管用户看到的实例范围由什么决定？

这三个问题在 `sql_inspect` 扩展里没有现成的一次性查询入口，逐条手写 shell + ORM 太慢，且**用 Django ORM 直查才能看到真实判据**（复用上游 `sql.utils.resource_group.user_instances`，跟页面上跑的完全是同一条路径）。

## 改动

新增两个**纯只读**探查脚本（不写库、不改任何业务代码、不碰凭据）：

| 文件 | 用途 |
|---|---|
| `scripts/_who_can_see_134.py` | 账号 × 菜单可见性 × 可见实例数 × 所属组；实例清单（id/名称/host/port/db_type）；资源组 → 实例 → 用户 映射 |
| `scripts/_status_snapshot_134.py` | 巡检任务总览（状态/实例/创建人/健康分/建议数/完成时间）；最近一条成功任务的建议明细（DDL / 证据 SQL / 扫描行数 / 过滤率 / 执行次数）；排除原因抽样；findings / advice 累计 |

两个脚本都通过 `manage.py shell < script` 执行（**不接受额外位置参数**，见下方坑位），只读 ORM 查询。

## 坑位（本次实测记录）

1. **`manage.py shell` 不接受额外位置参数** —— 想传模式只能用环境变量（如 `POLL_PROBE_MODE=create`），不能 `manage.py shell script.py create`。
2. **模型类名别猜** —— `IndexAdvice` 实际叫 `InspectIndexAdvice`；等级字段叫 `level`（不是 `severity`）；外键叫 `created_by`（不是 `creator`）；排除原因落在 `index_skips`（JSONField）而不是独立的 `exclude_reasons` 关系表。写探查脚本前先 `grep '^class ' models.py` 对一遍，否则 `ImportError` 一把。
3. **实例可见性判据在上游，不在扩展里** —— 页面上的实例下拉走 `sql.utils.resource_group.user_instances`；`instancepermission` 这个 model 在上游**不存在**（曾经踩过）。
4. **菜单可见 ≠ 有权限** —— 菜单守卫是后端单一布尔量 `sql_inspect_menu_visible`（超管 **或** 有 `sql_inspect.view_inspecttask`），跟 `is_inspect_admin`（DBA 白名单）是两套判据，白名单用户**可能看不到菜单**（实测 `gyf` 就是这种）。

## 验证

```
# 134 dev
scp scripts/_who_can_see_134.py scripts/_status_snapshot_134.py root@172.20.2.134:/root/
cd /opt/archery/prod && source venv/bin/activate
python manage.py shell < /root/_who_can_see_134.py
python manage.py shell < /root/_status_snapshot_134.py
```

两个脚本均只读、均一次跑通。产出的账号矩阵与实例清单已用于前端验收指引。

## 清理

远端 `/root/_who_can_see_134.py` / `/root/_status_snapshot_134.py` 用完即删（134 `/root` 保持干净）。

## 关联

- `docs/changelogs/2026-10-29_raccoonx-phase1-implementation.md`（Phase 1 实施 + §16 完整调试验证证据）
- `scripts/_e2e_full_134.py` / `scripts/_e2e_fail_134.py`（72 项 + 10 项 E2E 断言）
