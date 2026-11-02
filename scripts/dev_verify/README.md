# dev_verify —— 会话管理「事务信息 / 锁信息」修复的验证脚本

> ⚠️ **仅限 134 dev 使用，禁止在生产环境执行。**
> 这些脚本会在目标 MySQL 上建 `ddtest` schema、建临时 MySQL 账号、
> 并制造长事务与锁等待。生产库上跑会造成脏数据和会话堆积。

## 背景

`docs/changelogs/2026-10-30_db-diagnostic-trx-lock-display-fix.md`（第一轮：恒空表修复）与
`docs/changelogs/2026-10-30_db-diagnostic-trx-align-dba-daily-view.md`（第二轮：对齐 DBA 日常口径）
记录了这两轮修复的根因分析、A/B 对照证据与验收结论。这些脚本是那套验证流程的可复现版本。

## 用法

```bash
# 1) 造现场（后台常驻 1500 秒，退出时自动回滚 + DROP SCHEMA）
scp -o StrictHostKeyChecking=no scripts/dev_verify/_dd_hold.py root@172.20.2.134:/tmp/
python scripts/_ssh.py 134 "nohup bash -c 'cd /opt/archery/prod && PYTHONIOENCODING=utf-8 \
  venv/bin/python manage.py shell < /tmp/_dd_hold.py > /tmp/_dd_hold_stdout.log 2>&1' &"

# 2) A/B 对照（新旧口径同一时刻同一实例）
scp -o StrictHostKeyChecking=no scripts/dev_verify/_dd_ab.py root@172.20.2.134:/tmp/
python scripts/_ssh.py 134 "cd /opt/archery/prod && PYTHONIOENCODING=utf-8 \
  venv/bin/python manage.py shell < /tmp/_dd_ab.py >/dev/null 2>&1; cat /tmp/_dd_ab_out.txt"

# 2b) 三口径对照（第二轮口径对齐专用：日常语句 / 旧版已发布 / 新版）
scp -o StrictHostKeyChecking=no scripts/dev_verify/_dd_trx_align.py root@172.20.2.134:/tmp/
python scripts/_ssh.py 134 "cd /opt/archery/prod && PYTHONIOENCODING=utf-8 \
  venv/bin/python manage.py shell < /tmp/_dd_trx_align.py >/dev/null 2>&1; cat /tmp/_trx_abc_out.json"

# 3) 真实 HTTP 打三个端点（走完整中间件栈，含 CSRF）
scp -o StrictHostKeyChecking=no scripts/dev_verify/_dd_http_check.py root@172.20.2.134:/tmp/
python scripts/_ssh.py 134 "cd /opt/archery/prod && PYTHONIOENCODING=utf-8 \
  venv/bin/python manage.py shell < /tmp/_dd_http_check.py >/dev/null 2>&1; cat /tmp/_dd_http_out.txt"

# 4) 造「权限不足」实例（复现生产 1227 / 1142）
scp -o StrictHostKeyChecking=no scripts/dev_verify/_dd_lowpriv.py root@172.20.2.134:/tmp/
python scripts/_ssh.py 134 "cd /opt/archery/prod && PYTHONIOENCODING=utf-8 \
  venv/bin/python manage.py shell < /tmp/_dd_lowpriv.py >/dev/null 2>&1; cat /tmp/_dd_priv_out.txt"

# 5) 清理现场（schema / 临时账号 / 临时实例）
scp -o StrictHostKeyChecking=no scripts/dev_verify/_dd_cleanup.py root@172.20.2.134:/tmp/
scp -o StrictHostKeyChecking=no scripts/dev_verify/_dd_cleanup.sh   root@172.20.2.134:/tmp/
python scripts/_ssh.py 134 "cd /opt/archery/prod && PYTHONIOENCODING=utf-8 \
  venv/bin/python manage.py shell < /tmp/_dd_cleanup.py >/dev/null 2>&1; bash /tmp/_dd_cleanup.sh"
```

## 文件

| 文件 | 作用 |
|------|------|
| `_dd_hold.py` | 造 4 种现场：C1 Query 型长事务 / C2 Sleep 型长事务 / A 持锁方 / B 等待方 |
| `_dd_ab.py` | A/B 对照：同一时刻跑新旧两条口径 + 锁等待 + 持有锁 |
| `_dd_trx_align.py` | 三口径对照：日常语句 vs 旧版已发布 vs 新版 + 字段落地与类型核对 |
| `_dd_http_check.py` | 真实 HTTP 打 `/db_diagnostic/{process,innodb_trx,trxandlocks}/` + 口径参数生效验证 |
| `_dd_lowpriv.py` | 建低权限 MySQL 账号 + Archery 实例，复现 1227 / 1142 |
| `_dd_cleanup.py` | 清理 schema / 账号 / 实例，并做残留检查 |
| `_dd_cleanup.sh` | 停一次性 Cookie 桥、删临时文件、检查服务状态 |

## 注意

- 阻塞类语句（`SELECT SLEEP` / 等待行锁）必须放线程里，否则主线程被卡住、就绪标记写不出来
- `innodb_lock_wait_timeout` 默认 50s，等待方会话要调大，否则锁等待很快超时断开
- `manage.py shell` 不接受额外位置参数，脚本统一用 `< file` 喂 stdin

---

# `_b53_*` —— 数据导出工单「审批组选错资源组」修复（DBA-bug 53）

> 背景：`docs/changelogs/2026-11-02_sql-export-audit-group-pick-fix.md`
> 根因：后端按 `group_id` 升序取**第一个**配了导出审批流的资源组 → 静默送错审批组。
>
> ⚠️ **分组**：`_b53_setup.py` / `_b53_http_ab.py` / `_b53_full_flow.py` 会**造数据**，
> 只能在 **134 dev** 跑；`_b53_baseline_check.py` / `_b53_push_110.sh` /
> `_b53_verify_110.py` / `_b53_finalize_110.sh` 是**生产发布流程**，
> 见下方「110 prod 发布」小节。

## 134 dev 演练脚本

```bash
# 1) 造现场（多资源组实例 + 权限组 + 用户）
scp -o StrictHostKeyChecking=no scripts/dev_verify/_b53_setup.py root@172.20.2.134:/tmp/
python scripts/_ssh.py 134 "cd /opt/archery/prod && PYTHONIOENCODING=utf-8 \
  venv/bin/python manage.py shell < /tmp/_b53_setup.py"

# 2) A/B 对照（改前送错组 / 改后送对组；越权与不指定都应被拒）
scp -o StrictHostKeyChecking=no scripts/dev_verify/_b53_http_ab.py root@172.20.2.134:/tmp/
python scripts/_ssh.py 134 "cd /opt/archery/prod && PYTHONIOENCODING=utf-8 \
  venv/bin/python manage.py shell < /tmp/_b53_http_ab.py >/dev/null 2>&1; cat /tmp/_b53_ab_out.txt"

# 3) 端到端闭环（提单 → 研发组长审 → 副总审 → 异步导出真跑）
scp -o StrictHostKeyChecking=no scripts/dev_verify/_b53_full_flow.py root@172.20.2.134:/tmp/
python scripts/_ssh.py 134 "cd /opt/archery/prod && PYTHONIOENCODING=utf-8 \
  venv/bin/python manage.py shell < /tmp/_b53_full_flow.py >/dev/null 2>&1; cat /tmp/_b53_flow_out.txt"
```

## 110 prod 发布（2026-11-02 已执行一次，见 changelog §11）

```bash
# 0) 基线核对：现网文件是否逐字节等于仓库 HEAD~1（防覆盖别人的改动）
python scripts/dev_verify/_b53_baseline_check.py

# 1) 上传 5 个文件到暂存区 + 发布脚本
scp -o StrictHostKeyChecking=no sql/utils/sql_export.py        root@172.20.2.110:/tmp/_b53_push_20261102/sql/utils/
scp -o StrictHostKeyChecking=no sql/views.py                    root@172.20.2.110:/tmp/_b53_push_20261102/sql/
scp -o StrictHostKeyChecking=no sql/urls.py                     root@172.20.2.110:/tmp/_b53_push_20261102/sql/
scp -o StrictHostKeyChecking=no sql/templates/sqlexportsubmit_v0.html        root@172.20.2.110:/tmp/_b53_push_20261102/sql/templates/
scp -o StrictHostKeyChecking=no sql/templates/sqlexportworkflow_detail.html root@172.20.2.110:/tmp/_b53_push_20261102/sql/templates/
scp -o StrictHostKeyChecking=no scripts/dev_verify/_b53_push_110.sh   root@172.20.2.110:/tmp/
scp -o StrictHostKeyChecking=no scripts/dev_verify/_b53_verify_110.py root@172.20.2.110:/tmp/

# 2) 执行发布（校验→语法预检→基线 check→备份→替换→check→只读验证→重启→HTTP→日志）
#    任一步失败**自动回滚**并重启服务
python scripts/_ssh.py 110 "bash /tmp/_b53_push_110.sh" 420

# 3) 收尾（清暂存 + 最终核对 + 打印回滚命令）
scp -o StrictHostKeyChecking=no scripts/dev_verify/_b53_finalize_110.sh root@172.20.2.110:/tmp/
python scripts/_ssh.py 110 "bash /tmp/_b53_finalize_110.sh" 180
```

| 文件 | 作用 |
|------|------|
| `_b53_setup.py` | 造现场：多资源组实例 + 权限组 + 用户 |
| `_b53_http_ab.py` | A/B 对照：新旧代码同一套请求的落组结果 |
| `_b53_full_flow.py` | 端到端闭环：提单 → 两级审批 → 异步导出真跑 |
| `_b53_baseline_check.py` | 基线核对：110 prod 现网 md5 vs 仓库 HEAD~1 |
| `_b53_push_110.sh` | 生产发布脚本（**自带自动回滚**） |
| `_b53_verify_110.py` | 生产只读验证（模板编译 / 路由 resolve / 真实实例候选 / API） |
| `_b53_finalize_110.sh` | 收尾：清暂存 + 最终核对 + 打印回滚命令 |

## `_b53_verify_110.py` 踩过的坑（别再踩）

- **判路由用 `resolve()`，不要用 `reverse()`**
  `archery/urls.py` 是 `path("", include(("sql.urls","sql"), namespace="sql"))` 挂载的；
  而 `path("sqlexportsubmit_groups/", views.sqlexportsubmit_groups)` **没写 `name=`** →
  Django 4.x 下不可 `reverse()`。**这不代表路由没生效** ——
  `resolve("/sqlexportsubmit_groups/")` 直接给出 URL → 视图函数映射，才是权威判据。
- **用户模型是 `sql.Users`，不是 `django.contrib.auth.models.User`**
  本项目 `AUTH_USER_MODEL` 指向 `sql.Users`；import 后者会报
  `Manager isn't available; 'auth.User' has been swapped for 'sql.Users'`。
- **验证脚本先在 134 dev 跑通再上生产**（本次首次上生产就是脚本写法错 → 自动回滚 → 改完先在 dev 验 → 再发）。
- **110 prod 有中间件把未登录请求统一 302** —— 连不存在的路径也 302，
  所以 HTTP 层**不能**靠状态码区分「路由存在 / 不存在」，要靠 Django 层 `resolve()`。
