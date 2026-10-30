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
