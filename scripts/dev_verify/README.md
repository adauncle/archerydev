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

---

# `_b54_*` —— gh-ost 连到只读副本（DBA-bug 54）

> 背景：`docs/changelogs/2026-11-10_dba-bug-54-ghost-proxy-port-to-replica.md`
> 根因：`db.py:_get_creds()` 在「探测到的 `@@port` != instance 配置端口」时把**连接端口换成 `@@port`**，
> 在 MySQL 群（proxy/端口转发）实例上会把连接从 **master 掉到只读副本** → gh-ost 递归找 master →
> 解析群内部 hostname → `no such host`。
>
> ⚠️ 脚本会**在 134 dev 上起两个独立 mysqld 实例**（X=master 角色 / Y=只读副本角色）+ TCP 转发器，
> 跑完必须执行 `_b54_cleanup.sh` 收场。

## 拓扑（与生产同构）

```
127.0.0.9:16446 -> 127.0.0.2:3307   X, master 角色    (read_only=0, super_read_only=0, @@port=3307, 有测试表+5000行)
127.0.0.9:3307  -> 127.0.0.3:3308   Y, 只读副本 角色  (read_only=1, super_read_only=1, Master_Host=b54ghostmaster, 也有同构表+5000行)

instance 配置 = host 127.0.0.9, port 16446
b54ghostmaster = 故意不可解析的名字（复刻生产的 logisticsdbm）
```

## 用法

```bash
# 1) 搭现场（起 X/Y 两个 mysqld + 转发器 + 测试表）
# 1) 搭现场（起 X/Y 两个 mysqld + 转发器 + 测试表）
#    setup2.sh 自带幂等重置：先停掉上一轮实例 / kill 转发器 / rm -rf /tmp/b54，
#    再从零建 —— 所以可以反复直接跑，不用手工收场。
scp -o StrictHostKeyChecking=no scripts/dev_verify/_b54_setup2.sh root@172.20.2.134:/tmp/
python scripts/_ssh.py 134 "bash /tmp/_b54_setup2.sh" 500

# 2) 端到端 A/B 真跑（两条命令只差 --port）
scp -o StrictHostKeyChecking=no scripts/dev_verify/_b54_gen_cmd.py root@172.20.2.134:/tmp/
scp -o StrictHostKeyChecking=no scripts/dev_verify/_b54_final_ab.sh root@172.20.2.134:/tmp/
python scripts/_ssh.py 134 "bash /tmp/_b54_final_ab.sh" 400

# 3) 收场（停实例/转发器/删目录/删主库上误建的 b54_test）
scp -o StrictHostKeyChecking=no scripts/dev_verify/_b54_cleanup.sh root@172.20.2.134:/tmp/
python scripts/_ssh.py 134 "bash /tmp/_b54_cleanup.sh" 300
```

| 文件 | 作用 |
|------|------|
| `_b54_setup2.sh` | 起 X/Y 两个 mysqld 实例 + 复制源(不可解析名) + 转发器 + 测试表；**自带幂等重置，可从零反复跑** |
| `_b54_gen_cmd.py` | Django shell：生成 A/B 两条 gh-ost 命令 + 跑预检对照 |
| `_b54_final_ab.sh` | 跑 A（旧行为，应失败）+ B（新行为，应成功）+ 结果核验 |
| `_b54_cleanup.sh` | 收场：停实例、kill 转发器、删目录、删主 dev MySQL 上的 b54_test |
| `_b54_push_110.sh` | **110 prod 发布脚本**（暂存校验 → Py3.9 预检 → 备份 → 替换 → 只读验证 → 重启 → 日志） |
| `_b54_verify_110.py` | **110 prod 发布后只读验证**（6 组断言，全程不建表不写库） |

> TCP 转发器（复刻「同一 IP 不同端口 → 不同后端」）的源码**内联在 `_b54_setup2.sh` 第 5 节**，
> 不单独入库 —— setup2 会 `rm -rf /tmp/b54`，外置文件会被一起删掉导致转发器起不来。

## 搭现场踩过的坑（别再踩）

1. **`--defaults-file` 会完全替换配置链** —— 不 `!include /etc/my.cnf` 的话
   `innodb_data_file_path` / `basedir` / `lc-messages-dir` 全丢 → InnoDB 表空间头对不上 → 起不来。
   正确写法：`!include /etc/my.cnf` + 覆盖关键项，且**初始化与启动用同一个 `--defaults-file`**。
2. **`!include` 会把主库的专属配置带进来** —— `admin_address=127.0.0.1`（admin 端口 33062）、
   `mysqlx`（33060 + socket）都冲突，必须覆盖：
   `admin_address=127.0.0.2`（**不能置空**，8.0.22 报 "Invalid value"）、`mysqlx=OFF`。
3. **`super_read_only` 不会被 `read-only` 覆盖** —— `/etc/my.cnf` 里有 `super_read_only = OFF`，
   只设 `read-only=ON` 的话 root 仍可写，gh-ost 会「意外成功」，复现不出故障。
   但**不能一上来就 `super_read_only=ON`**（见第 10 条）—— 正确顺序是
   **启动时可写 → 建账号/复制关系/库表 → `SET GLOBAL read_only=ON; SET GLOBAL super_read_only=ON` 锁死**。
4. **主 dev MySQL 绑 `0.0.0.0:3306`** —— 同 IP 的 3306 抢不到，
   所以「`host:@@port` 指向副本」这条必须靠**另一个空闲端口**的独立实例来扮演 master。
5. **`performance_schema` 必须 ON** —— gh-ost 的 metadata lock 自检需要它，
   否则会先挂在 "metadata lock instrument not enabled"，走不到真正的失败点。
6. **`cte_max_recursion_depth` 默认 1001** —— 造 5000 行数据要先 `SET SESSION cte_max_recursion_depth=100000`。
7. **`DROP INDEX IF EXISTS` 在 MySQL 8.0.22 不支持** —— 要幂等就重建表，别用这个语法。
8. **只读实例上 `SET GLOBAL` 会被拒(1290)** —— `super_read_only=ON` 的实例连
   `SET GLOBAL general_log=ON` 都执行不了，general_log 之类**必须写进 my.cnf**，
   脚本里就不能靠 `SET GLOBAL` 现开现关。
9. **`rm -rf /tmp/b54` 会把外置的转发器脚本一起删掉** —— 转发器源码必须**内联生成**
   在 setup2.sh 里，或者重置时避开 `$FWD` 目录。
10. **`super_read_only=ON` 连账号管理都挡** —— `CREATE USER 'root'@'%'` 直接 `ERROR 1290`，
    账号建不出来 → 后面走 TCP 一律 `1130 Host '127.0.0.1' is not allowed`。
    所以副本侧账号/库表都要在**锁只读之前**建好。
11. **副本上必须也有同构数据** —— 否则 gh-ost 落在副本上时早退在
    `FATAL Error 1049 Unknown database 'b54_test'`，**走不到生产的失败点**
    （递归找 master → DNS 解析），general log 也是空的。副本本该有和 master 一样的数据。
12. **演练脚本的报错很容易被吞** —— `cmd 2>&1 | grep -E "关键字"` 会把 `ERROR 1130` 一起滤掉，
    看起来「跑通了」其实没跑到关键分支。正确写法：**先捕获到变量 → 显式判错 → 断言失败即 `exit 1`**，
    列值判断用 `awk` 按列取（bash 双引号里 `\t` 不展开，`grep -P "\t"` 这类写法会恒假）。

## 发 110 prod

```bash
# 1) 推 3 个代码文件到暂存区 + 验证脚本 + 发布脚本
ssh root@172.20.2.110 "mkdir -p /tmp/_b54_push_20261110/sql/extensions/ddl_gh_ost/services"
scp -o StrictHostKeyChecking=no sql/extensions/ddl_gh_ost/services/db.py       root@172.20.2.110:/tmp/_b54_push_20261110/sql/extensions/ddl_gh_ost/services/db.py
scp -o StrictHostKeyChecking=no sql/extensions/ddl_gh_ost/services/precheck.py root@172.20.2.110:/tmp/_b54_push_20261110/sql/extensions/ddl_gh_ost/services/precheck.py
scp -o StrictHostKeyChecking=no sql/extensions/ddl_gh_ost/views.py             root@172.20.2.110:/tmp/_b54_push_20261110/sql/extensions/ddl_gh_ost/views.py
scp -o StrictHostKeyChecking=no scripts/dev_verify/_b54_verify_110.py        root@172.20.2.110:/tmp/_b54_verify_110.py
scp -o StrictHostKeyChecking=no scripts/dev_verify/_b54_push_110.sh          root@172.20.2.110:/tmp/_b54_push_110.sh

# 2) 执行发布
python scripts/_ssh.py 110 "bash /tmp/_b54_push_110.sh" 900
```

> ⚠️ **110 prod 的任何发布动作都要产品负责人当轮明确点头**。
> `runner.py` 本次**不发**（DBA-bug 46 的 `--skip-port-validation` 必须保留），
> 发布脚本 Phase 0 会先检查这个 flag 还在，不在直接中止。

---

# `_b57_*` —— 可写入库被误判成「只读副本」（DBA-bug 57）

> 背景：`docs/changelogs/2026-11-10_dba-bug-57-writable-node-misjudged-as-replica.md`
> 根因：预检第 6 关把「配了复制关系」当成了「落点是副本」——
> 生产 cluster1 明明 `@@read_only=0`（写入节点），只因残留着一条 2025-03-30 就断了的
> 复制通道（`Slave_IO_Running=No`），预检就报「目标实例落点是只读副本」，写入节点的工单被拦死。
>
> ⚠️ 脚本依赖 `_b54_setup2.sh` 搭好的 X/Y 现场（**可写 X + 只读 Y**），
> 跑完照 `_b54_cleanup.sh` 收场。

## 用法

```bash
# 1) 搭现场（可重复跑，setup2 自带幂等重置）
scp -o StrictHostKeyChecking=no scripts/dev_verify/_b54_setup2.sh root@172.20.2.134:/tmp/
python scripts/_ssh.py 134 "bash /tmp/_b54_setup2.sh" 500

# 2) 复刻「可写 + 残留复制配置」，真跑 gh-ost
scp -o StrictHostKeyChecking=no scripts/dev_verify/_b57_gen.py root@172.20.2.134:/tmp/_b57_gen.py
scp -o StrictHostKeyChecking=no scripts/dev_verify/_b57_stale_replica_drill.sh root@172.20.2.134:/tmp/
python scripts/_ssh.py 134 "bash /tmp/_b57_stale_replica_drill.sh" 400

# 3) 收场
scp -o StrictHostKeyChecking=no scripts/dev_verify/_b54_cleanup.sh root@172.20.2.134:/tmp/
python scripts/_ssh.py 134 "bash /tmp/_b54_cleanup.sh" 300
```

| 文件 | 作用 |
|------|------|
| `_b57_stale_replica_drill.sh` | 给可写的 X 挂上指向只读 Y 的**残留**复制配置（线程全 No），真跑 gh-ost 看会不会被带跑 |
| `_b57_gen.py` | Django shell：生成落点 = X 的 gh-ost 命令 |
| `_b57_verify_precheck.py` | Django shell：用**新代码**在残留复制配置的落点上跑第 6 关（应 PASS + 残留配置提示） |

## 结论（实测）

gh-ost 落在**可写**节点上时，即使配了残留复制关系，也**不会被带跑到副本**：
exit 0 / Copy 5000/5000 / magic cut-over / `idx_c2` 落地（日志里那句
`Recursively searching for replication master` 只是探测，不影响执行）。
⇒ 预检第 6 关判据收紧为「只拦落点不可写（`@@read_only` / `@@super_read_only`）」是安全的。

## 发 110 prod

```bash
# 1) 推 2 个代码文件到暂存区 + 验证脚本 + 发布脚本
ssh root@172.20.2.110 "mkdir -p /tmp/_b57_push_20261110/sql/extensions/ddl_gh_ost/services"
scp -o StrictHostKeyChecking=no sql/extensions/ddl_gh_ost/services/db.py       root@172.20.2.110:/tmp/_b57_push_20261110/sql/extensions/ddl_gh_ost/services/db.py
scp -o StrictHostKeyChecking=no sql/extensions/ddl_gh_ost/services/precheck.py root@172.20.2.110:/tmp/_b57_push_20261110/sql/extensions/ddl_gh_ost/services/precheck.py
scp -o StrictHostKeyChecking=no scripts/dev_verify/_b57_verify_110.py root@172.20.2.110:/tmp/_b57_verify_110.py
scp -o StrictHostKeyChecking=no scripts/dev_verify/_b57_push_110.sh   root@172.20.2.110:/tmp/

# 2) 执行发布
python scripts/_ssh.py 110 "bash /tmp/_b57_push_110.sh" 900
```

| 文件 | 作用 |
|------|------|
| `_b57_push_110.sh` | **110 prod 发布脚本**（暂存校验 → Py3.9 预检 → 基线 md5 核对 → 备份 → 替换 → 只读验证 → 重启 → 日志；失败**自动回滚**）|
| `_b57_verify_110.py` | **110 prod 发布后只读验证**（实例 5 写入节点放行 / 实例 32 只读副本仍拦 / 实例 31 回归 6/6；全程不建表不写库）|

> ⚠️ **110 prod 的任何发布动作都要产品负责人当轮明确点头**。
> `runner.py` 本次**不发**（DBA-bug 46 的 `--skip-port-validation` 必须保留），
> 发布脚本 Phase 0 会先检查这个 flag 还在，不在直接中止；
> Phase D 还会核对现网 md5 必须等于 `e24feaf` 基线，不符直接中止（防覆盖别人的改动）。

---

# `_doris_*` —— DDL 跨库同步 · Doris 目标库支持（设计阶段实测脚本）

> 背景：`docs/designs/2026-11-20_doris-sync-design.md`
> 目的：把「Doris 能不能吃这条 SQL」和「Doris 表名怎么从源表名推出来」**实测出来**，
> 而不是靠推测写设计。全部脚本只读；能力矩阵脚本只碰自造靶子表，跑完即删。

## 现状统计（prod / dev 通用，参数化）

```bash
# 134 dev (本地 Doris id=13 + 测试 MySQL id=2)
scp -o StrictHostKeyChecking=no scripts/dev_verify/_doris_sync_stat.py root@172.20.2.134:/tmp/
python scripts/_ssh.py 134 "cd /opt/archery/prod && \
  DORIS_INST_ID=13 SRC_INST_ID=2 cat /tmp/_doris_sync_stat.py | DORIS_INST_ID=13 SRC_INST_ID=2 \
  PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell"

# 110 prod (Doris id=39 + 业务库 id=5)
scp -o StrictHostKeyChecking=no scripts/dev_verify/_doris_sync_stat.py root@172.20.2.110:/tmp/
python scripts/_ssh.py 110 "cd /dbdata/archery_v114_c9236a0 && \
  DORIS_INST_ID=39 SRC_INST_ID=5 cat /tmp/_doris_sync_stat.py | DORIS_INST_ID=39 SRC_INST_ID=5 \
  PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell"
```

## 134 dev 清单

```bash
scp -o StrictHostKeyChecking=no scripts/dev_verify/_doris_dev_list.py root@172.20.2.134:/tmp/
python scripts/_ssh.py 134 "cd /opt/archery/prod && cat /tmp/_doris_dev_list.py | \
  PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell"
```

## Doris 语句能力矩阵

```bash
scp -o StrictHostKeyChecking=no scripts/dev_verify/_doris_cap_probe.py  root@172.20.2.134:/tmp/
scp -o StrictHostKeyChecking=no scripts/dev_verify/_doris_cap_probe2.py root@172.20.2.134:/tmp/
python scripts/_ssh.py 134 "cd /opt/archery/prod && venv/bin/python /tmp/_doris_cap_probe.py"
python scripts/_ssh.py 134 "cd /opt/archery/prod && venv/bin/python /tmp/_doris_cap_probe2.py"
```

| 文件 | 作用 |
|------|------|
| `_doris_sync_stat.py` | 参数化现状统计：库/表/KEY 模型/库简称映射/覆盖率/一对多清单 |
| `_doris_dev_list.py` | 134 dev 的 Doris + MySQL 全量清单 + 库对详情 |
| `_doris_cap_probe.py` | 能力矩阵：ADD COLUMN（裸/COMMENT/AFTER/FIRST/专有子句）+ 索引 + 列操作 |
| `_doris_cap_probe2.py` | 补测：`DELETE + LIMIT` 语义 / `DROP COLUMN` / DUPLICATE 表 DELETE+ADD COLUMN |

## Phase 1 演练脚本（实现落地后的端到端验证）

> 上面 4 个是**设计阶段**的只读实测脚本；下面这组是 **Phase 1 实现落地后**的演练脚本，
> 放在 `scripts/` 顶层（与既有的 `scripts/_w3_ddlsync_e2e_drill.py` 同款）。
> 记录：`docs/reports/2026-11-20_doris-sync-drill-report.md`

```bash
# 1) 部署校验（md5 双向 + 迁移状态 + 服务状态）
python scripts/_doris_p1e_check.py

# 2) 端到端演练 U1~U10（真跑：平台审核层 + 执行层 + Doris 落地核对）
python scripts/_deploy.py "G:\...\scripts\_doris_p1e_drill.py" "/tmp/_doris_p1e_drill.py" 172.20.2.134
python scripts/_ssh.py 134 "cd /opt/archery/prod && cat /tmp/_doris_p1e_drill.py | \
  DRILL_TAG=new DRILL_EXEC=1 PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell"

# 3) A/B 对照：抽出修复前版本换上去再跑一遍（跑完必须换回新版并校验 md5）
python scripts/_extract_old_sync_trigger.py
```

| 文件 | 作用 |
|------|------|
| `_doris_p1e_drill.py` | **主演练**：U1~U10 + 59 项断言 + Doris 真跑 + 落地核对 + 库对自动恢复 |
| `_doris_p1e_ui.py` | **UI 冒烟**：库对新建/编辑/详情页实访（新增 Doris 字段必须真的渲染出来）|
| `_doris_p1e_check.py` | 134 dev 部署 md5 双向校验 + 迁移状态 + 服务状态 |
| `_doris_p1e_probe.py` | 134 dev 现状探查（实例 / 库对 / 源表 / Doris 表清单） |
| `_doris_p1e_schema.py` | 取源表结构（造 Doris 靶表用） |
| `_extract_old_sync_trigger.py` | 抽出修复前版本（`git show c61ce0d:...`）供 A/B 部署 |
| `_fetch_drill_evidence.py` | 拉演练日志 / JSON 报告回本地存档 |

## 实测结论摘要（设计稿 §2 / §5.4 的证据来源）

- Doris **4.0.8-rc02**，生产 FE `.203/.192/.193:9030`，134 dev 本地 `.134:9030`（同版本）
- 表名规则：`ods_<库简称>_<源表名>_df` / `_di`；生产 `ods` 库 334 张表 **100% 可解析、100% 反查命中源表**
- 生产 `ods` 库内**严格 1:1**（源表 → Doris 表 张数分布 = {1: 334}，同一源表没有 `_df`+`_di` 两份）
- 库简称**非机械推导**（`agcy` → `hly_etc_agency`）→ 走库对级配置
- MySQL `hly_*` 源表 1664 张，**只有 334 张（20.1%）**在 `ods` 库有对应 → 「目标不存在」是常态，要跳过不是报错
- `ADD COLUMN ... FIRST` **被 Doris 拒**（`Can't add value column as First column`）→ 转换时剥离
- `ALGORITHM/LOCK/ENGINE/ROW_FORMAT/CHARSET` **全是语法错** → 转换时剥离
- `ADD INDEX` / `CREATE INDEX` 语法能过，但建的是 **inverted index**（≠ MySQL B-tree）→ 不同步
- `DELETE ... LIMIT n` Doris **尊重 LIMIT**，但两边删的行可能不同 → 转换时剥离 LIMIT
- Doris 4.0 里 **DUPLICATE KEY 表也支持 DELETE / ADD COLUMN** → 不设模型拦截
