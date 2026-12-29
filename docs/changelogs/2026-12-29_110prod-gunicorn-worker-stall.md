# 110 prod —— 「网站打不开」诊断：gunicorn sync worker 被半开连接钉死

> **日期**：2026-12-29
> **事件**：钉钉告警「DBA·数据库审核平台 · 服务异常 · timeout of 16000ms exceeded」，
> 监控地址 `http://prodarchery.ahggwl.com:9123/`，告警时间 2026-12-29 17:11:00
> **处置**：**110 prod 零改动**（只读排查 + 方案留档 + 上线前只读预检，等排期）
> **补充**：17:27 追加一轮上线前只读预检（§7）—— 确认故障**仍在持续复发**、
>           worker class 仍是 `sync`、方案与复现结论**无需修正**
> **134 dev**：**已切 gthread 并验证通过**（本轮唯一的变更，dev 非 prod）
> **关联**：无（本条不涉及本项目代码变更）

---

## 1. 症状

用户反馈「110prod 打不开网页」，同时收到钉钉告警：

```
消息类型：🔴 服务异常
告警时间：2026-12-29 17:11:00
监控地址：http://prodarchery.ahggwl.com:9123/
返回值：timeout of 16000ms exceeded
```

监控方是 **Uptime-Kuma**（172.20.2.5，每分钟探一次 `GET /` 与 `GET /login/`）。

## 2. 排查（全部只读）

### 2.1 现场快照

| 项 | 实测值 | 判断 |
|---|---|---|
| `archery-v114-gunicorn` | active（自 2026-12-25 10:47 起，未重启） | 服务单元活着 |
| `archery-v114-qcluster` | active | |
| 9123 端口 | LISTEN，5 个 gunicorn 进程持有 | 端口在 |
| `curl http://127.0.0.1:9123/login/`（首次） | **code=000**（连接建立但无响应） | **请求不回** |
| load average | 0.05 / 0.13 / 0.19 | **不忙** |
| vmstat | cpu id **97%**、si/so **0** | **不忙、也不在换页** |
| 内存 | 7802 总 / 5640 已用 / **1773 available** / **swap 已用 6867 MB** | 余量偏紧（独立隐患，见 §6） |
| 磁盘 | /dbdata 27% | 正常 |
| MySQL / Redis | 本机 3306、6379 均在听，应用库 `127.0.0.1:3306` | 正常 |
| dmesg oom-kill | **无** | 不是 OOM |
| 到 9123 的连接 | **29 条**，其中 20+ 条 **Recv-Q 积着 500~12000 字节未读**，并有多条 **CLOSE-WAIT** | 半开 / 被弃用的连接堆积 |

### 2.2 排除项

| 猜测 | 排除依据 |
|---|---|
| 是本项目改动引起的 | 110 prod 上 **`sql/extensions/release_batch` 根本不存在**（本项目对 prod 零部署）；prod 代码最后一次改动是 2026-12-25 10:46（= 上次重启时间点），12-24 装的是 slowquery_analyzer |
| 负载高 / 机器卡 | cpu 97% 空闲、load 0.05 |
| 内存不足被 OOM | dmesg 无 oom-kill；`Perhaps out of memory?` 是 gunicorn 的**固定文案**（SIGABRT 后补一刀 SIGKILL 就打这句），**不是** OOM 诊断 |
| MySQL / Redis 挂了 | 都在听，应用库连接正常（`max_connections=2000`、`Threads_connected=21`） |
| 磁盘满 | 27% |
| 服务进程死了 | 进程在、端口在，只是**不回响应** |

### 2.3 真正的机制

gunicorn 的 **sync worker 一次只服务一条连接**。unit 里是：

```
ExecStart=.../venv/bin/gunicorn archery.wsgi:application -w 4 -b 0.0.0.0:9123 \
          --access-logfile - --error-logfile - --timeout 120
```

worker 卡住的位置（prod journal 原文）：

```
gunicorn/http/message.py:269 in parse   → self.get_data(unreader, buf, stop=True)
gunicorn/http/message.py:260 in get_data → data = unreader.read()
gunicorn/http/unreader.py:37  in read    → d = self.chunk()
gunicorn/http/unreader.py:64  in chunk   → return self.sock.recv(self.mxchunk)
gunicorn/workers/base.py:203  in handle_abort → sys.exit(1)
```

即 **worker 阻塞在 `sock.recv()` 等请求的第一行**。prod 的 `message.py:269` 是 `parse()` 里的**第一次** `get_data`，
配合 `Error handling request (no URI read)` ⇒ **客户端连上了但一个字节都没发**，worker 就一直等。

它会等多久？`--timeout 120` ⇒ **120 秒**。这 120 秒里这个 worker **一条请求都不服务**。

**4 个 worker 全被占住 ⇒ 整个站点对正常请求假死**（进程在、端口在、CPU 空闲、就是不回）。

时间线对得非常死：

```
17:09:58  最后一条成功请求（POST /api/v1/sqlquery/execute/）
17:10:00  WORKER TIMEOUT ×2 → SIGKILL → 补新 worker（每个启动要 ~5s CPU 重新 import Django）
17:11:00  ★ 钉钉告警（Uptime-Kuma 16s 超时）
17:13:01 / 17:13:04 ×2 / 17:13:08  又连着 4 次 WORKER TIMEOUT
```

arbiter 的处置链：`WORKER TIMEOUT` → SIGABRT → worker 在 `handle_abort` 里 `sys.exit(1)`
→ master 判定没死透 → `SIGKILL` → `Booting worker with pid: XXXX`。

### 2.4 这是慢性病，不是今天才有

| 日期 | SIGKILL 次数 |
|---|---|
| 2026-12-28（昨天） | **23** |
| 2026-12-29（今天，截至 17:13） | **14** |

平时只死 1~2 个 worker，剩下 2~3 个还能扛；**17:11 恰好 4 个同时被钉死**才炸出来。

紧邻每次爆发前的请求全是 `POST /api/v1/sqlquery/execute/`（50.10.1.7 今天 2459 次、50.10.1.35 438 次），
请求体 8~12KB。**注意**：这是**相关性**不是因果 —— 真正卡住 worker 的是"连上不发数据"的连接，
`sock.recv` 卡在等**请求行**（不是等 body）。

## 3. 复现（134 dev，1:1 同构）

134 dev 的 unit 与 prod **完全一致**（`-w 4 --timeout 120`，gunicorn 22.0.0 相同、
`unreader.py` / `message.py` 源码相同）⇒ 可直接在 dev 复现。

探针：开 N 条**只 TCP 连接、一个字节都不发**的连接，然后发一个正常 `GET /login/`，量响应时间。

**A. 现状（sync，`-w 4`）**：

```
4 条半开连接 → 正常请求耗时 8.00s  ★ 无响应    RESULT=BLOCKED
（再测一次）  → 正常请求耗时 8.01s  ★ 无响应    RESULT=BLOCKED
```

**这与 prod 现场完全一致**（进程在、端口在、CPU 空闲、就是不回）。

> 复现的关键在于「连上不发字节」。如果探针把请求头发全、只发一半 body，
> **dev 上不会复现**（gunicorn 22 的 `Unreader.read()` 只读一个 chunk 就返回，不等 body 收全）——
> 这也是为什么第一次探针没复现出来。

**B. 方案（gthread，`-w 4 --threads 8`）**：

| 半开连接数 | 正常请求 | 结果 |
|---|---|---|
| 4 | 1.86s → 200 OK | PASS |
| 16 | 1.99s → 200 OK | PASS |
| **32**（占满总并发） | **0.01s → 200 OK** | PASS |
| **40**（超过总并发） | **0.01s → 200 OK** | PASS |

gthread 是**每进程多线程并发**，单条卡住的连接只占一个线程，不再独占整个 worker ⇒
站点不会再被几条半开连接整体拖死。

> B1 / B2 那 1.9s 是**线程池预热 + 首次建连**的一次性开销：
> 预热后串行复测为 **0.006 ~ 0.010s**（与 sync 持平）。

## 4. 方案：换 gthread + 8 线程

```
ExecStart=.../venv/bin/gunicorn archery.wsgi:application \
          -w 4 --worker-class gthread --threads 8 \
          -b 0.0.0.0:9123 --access-logfile - --error-logfile - --timeout 120
```

**为什么是它**（三个候选里挑的）：

| 候选 | 结论 |
|---|---|
| **`--worker-class gthread --threads 8`** | **采纳**。根治「单条连接独占 worker」；**不增加常驻内存**（线程共享进程内存，dev 实测 4 个进程 RSS 与 sync 完全相同：~329MB vs ~325MB） |
| `-w 4 → -w 10` | 不采纳。只摊薄概率不治本；prod 可用内存仅 1773MB、swap 已用 6.8GB，**加 6 个 worker 撑不住** |
| `--timeout 120 → 30` | 不采纳。会**误杀超 30 秒的慢 SQL 查询**（`/api/v1/sqlquery/execute/` 是同步 HTTP，业务库慢查询确实可能超 30s） |

**代价与核查**（都在 dev 上实测）：

| 项 | 实测 | 结论 |
|---|---|---|
| 常驻内存 | 4 进程 RSS 与 sync 相同 | 无额外内存开销 |
| 响应时间（预热后） | 0.006~0.010s | 与 sync 持平 |
| DB 连接 | 20 并发时 gunicorn 持有 **22 条**（`CONN_MAX_AGE=50` ⇒ 持久连接，每线程至多 1 条） | 上限约 32 条；prod `max_connections=2000`、当前 21、峰值 56 ⇒ **吃得下** |
| release_batch 单测 | **209 passed** | 无回归 |
| 上线批次 HTTP 真跑 | **31/31 PASS** | 无回归 |
| 页面冒烟 | `/login/` 200、`/release_batch/list/` 302、`/sqlworkflow/` 302 | 正常 |
| WORKER TIMEOUT（gthread 期间） | **0** | 根治有效 |

### 4.1 变更落地状态

| 环境 | 状态 |
|---|---|
| **110 prod** | **未动**（unit 未改、服务未重启、配置未改）。等排期 |
| **134 dev** | **已切 gthread**（unit 已改并重启验证通过）。dev 是"未来 prod 的预演环境"，先跑在这里 |

### 4.2 prod 上线步骤（待授权时执行）

```bash
# 1. 备份 unit
cp -a /etc/systemd/system/archery-v114-gunicorn.service \
      /etc/systemd/system/archery-v114-gunicorn.service.bak.$(date +%Y%m%d%H%M)

# 2. 改 ExecStart：加 --worker-class gthread --threads 8（-w 4 / --timeout 120 不动）

# 3. 重启 + 就绪探测（★ 生产模式不热加载，不重启等于没改）
systemctl daemon-reload
systemctl restart archery-v114-gunicorn archery-v114-qcluster
for i in $(seq 1 30); do
  code=$(curl -s -o /dev/null -w "%{http_code}" --max-time 3 http://127.0.0.1:9123/login/)
  [ "$code" = "200" ] && break; sleep 1
done

# 4. 冒烟 + 观察
curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:9123/login/
journalctl -u archery-v114-gunicorn --since "-10 min" | grep -cE "WORKER TIMEOUT"
```

**回滚**：把 unit 改回 `ExecStart`（去掉 `--worker-class gthread --threads 8`）+ `daemon-reload` + `restart`。

### 4.3 建议的排期方式

不要在业务高峰直接切。挑一个**低峰窗口**（例如晚间），按 §4.2 执行，
并在切换后 30 分钟内盯 `WORKER TIMEOUT` 计数与 `Threads_connected`。

## 5. 遗留与配套

1. **★ gthread 下被卡住的「线程」不会被超时回收**：
   gthread 的 `--timeout` 变成 worker 心跳语义 —— 只要还有别的线程在动，worker 就活着，
   那条卡住的线程会**一直占着**。所以 **gthread 是"不让站点整体假死"，不是"消灭半开连接"**。
   ⇒ 仍需从客户端侧减少「连上就挂着不发数据」的连接（浏览器预连接、扫描器、
   写了一半就放弃的脚本）。
2. **客户端侧（零成本缓解）**：让那几台机器上的 SQL 查询工具
   （50.10.1.7 / 50.10.1.35 / 50.10.1.45 / 50.10.1.18，今天请求量分别 2459 / 438 / 1839 / 3489）
   **降低并发**（串行化查询），可显著减少同时占住 worker 的连接数。
   具体方向见 §8.4 —— 采样显示这些客户端**并没有复用 keep-alive**，
   所以「关掉多余的 keep-alive」对它们无效，方向应该是**限并发**。
3. **prod 内存余量偏紧**：available 仅 1773MB、**swap 已用 6867MB**。
   这是独立于本次故障的隐患，建议单独排一次内存体检（当前 vmstat 显示 si/so=0，暂时没在换页）。
4. **监控口径**：Uptime-Kuma 探的是 `/` 与 `/login/`，16s 超时偏紧（gunicorn 新 worker 冷启动就要 ~5s）。
   换 gthread 后 worker 不再被整体杀掉，这 16s 超时基本不会再误报。

## 6. 本轮的验证纪律

- **110 prod 全程只读**：只跑了 `systemctl status/show`、`journalctl`、`ps`、`ss`、`curl`、
  `find -newermt`、`SHOW VARIABLES/STATUS`；**没有**改 unit、没有重启、没有装任何东西、没有传代码。
- 110 prod 的临时诊断脚本（`/tmp/_diag_110prod_*.sh` 等）已清理干净。
- 134 dev 的临时脚本与 `/tmp` 里的历史遗留（`_rb_p6_*` / `_rb_void_*` / `_rb_harden_*` / `_rb_lbl_*` 等）
  一并清零。
- 134 dev 的验证夹具（`rb_lbl_bot` / `rb_lbl_viewer` / `rb_lbl_other` / `rb_lbl_测试批次` / 4 张工单）
  已删除，账号停用 + 改随机口令，残留核对为 0。

---

## 7. 上线前只读预检（2026-12-29 17:27）

在正式动手前又跑了一轮**纯只读**的预检（本地辅助脚本 `scripts/_prod_gthread_precheck.sh`，
通过 stdin 送到远端 `bash -s` 执行，**不在 prod 落任何文件**，不构成状态变更）。

### 7.1 基线快照

| 项 | 实测值 | 判断 |
|---|---|---|
| `archery-v114-gunicorn` / `qcluster` | active / active；master 自 2026-12-25 10:47 起**未重启** | 与 §2.1 一致 |
| `ExecStart` | `-w 4 -b 0.0.0.0:9123 ... --timeout 120`（**无 `--worker-class`**） | **仍是 sync，零改动属实** |
| unit 文件指纹 | `md5 = 0a5227ece680fdac4da172377ff6b0a1` | 回滚参照物 |
| `/etc/systemd/system` 可写 | `WRITABLE=yes` | 备份能落盘 |
| 内存 | 7802 总 / 5646 已用 / **1768 available** / swap 已用 **6867 MB** | 与 §2.1 基本持平，余量偏紧 |
| 磁盘 | `/dbdata` 27%、`/` 16% | 正常 |
| MySQL | `max_connections=2000`、`Threads_connected=22`、`Threads_cached=34`、`Max_used_connections=56`、`thread_cache_size=256`、`Aborted_connects=1697` | **吃得下 gthread 的 ~32 条持久连接** |
| 到 9123 的连接 | ESTABLISHED=0、CLOSE_WAIT=0 | 采样瞬间没有半开连接 |
| `/login/` | 200，0.013 ~ 0.018s | 正常 |
| 版本 | Python 3.9.10 / gunicorn 22.0.0 | 与 dev 同 gunicorn 版本 |

### 7.2 ★ 故障仍在持续（这条最重要）

预检时刻（17:27）的计数：

| 窗口 | WORKER TIMEOUT | no URI read | SIGKILL |
|---|---|---|---|
| 近 1 小时 | **10** | **7** | **9** |
| 近 24 小时 | **23** | — | — |

⇒ 17:13 之后**故障仍在复发**，prod 此刻仍处于「随时会假死」的状态。
§2.4 里「今天 14 次」只是截至 17:13 的快照，实际到 17:27 已达 **10 次/小时**。
**这不是已经过去的事故，是一条还在流水的慢性故障线。**

### 7.3 worker class 取证（排除「prod 其实早就在跑 gthread」）

预检时发现每个 worker 有 **9 个线程**（纯 sync 应该是 1），一度怀疑 prod 早已通过配置文件跑 gthread。
**三条独立证据否定**：

1. unit 全文里**没有 `--worker-class`**；
2. `/etc/gunicorn.conf.py`、`/etc/gunicorn/gunicorn.conf.py`、工作目录 `./gunicorn.conf.py`、
   `conf/gunicorn.conf.py` **全部不存在** —— 其中**工作目录下的 `gunicorn.conf.py` 最容易漏**
   （gunicorn 会自动读 cwd 里的它，而 unit 的 `WorkingDirectory` 决定了 cwd）；
3. 进程环境变量里**没有 `GUNICORN_CMD_ARGS`**。

⇒ gunicorn 默认 worker class 只能是 `sync`。

线程构成（`/proc/<pid>/task/*/wchan` 直读，不是 `ps -T` 的猜测）：

| 线程 | 数量 | wchan | 判读 |
|---|---|---|---|
| 主线程 | 1 | `poll_schedule_timeout` | sync 的 accept 轮询 |
| 附加 | 7 | `futex_wait_queue_me` | **应用层启动池**，空闲等活，与请求处理无关 |
| `jemalloc_bg_thd` | 1 | `futex_wait_queue_me` | 内存分配器后台线程 |

### 7.4 与 134 dev 的交叉验证（证明 dev 的验证结论可平移 prod）

134 dev 跑的是**同一套 Archery 代码**，但已切 `--worker-class gthread --threads 8`：

| | prod（sync） | dev（gthread --threads 8） |
|---|---|---|
| worker 主线程 wchan | `poll_schedule_timeout` | **`ep_poll`**（gthread 换成了 epoll 调度） |
| 启动即建的线程 | 7 | **15 = 7 + 8**（多出的 8 个就是 `--threads 8` 的线程池） |
| 运行时增长的应用线程 | 0（采样时 worker 才起 9~14 分钟） | 7~10（TID 分散，运行中陆续创建） |
| jemalloc 后台线程 | 1 | 1 |

⇒ 那 7 个线程属于**应用层、与 worker class 无关**；prod 从未跑过 gthread；
dev 切 gthread 后确实换了请求调度机制 ⇒ **§3 的复现结论与 §4 的方案在 prod 上成立，无需修正**。

### 7.5 一处自我更正：不能用 PID 大小判断进程亲缘

预检时看到 4 个 worker 的 PID（30767 / 30768 / 42705 / 64773）**全都小于** master 的 PID（109660），
据此判断它们是「上一代 master 遗留的孤儿进程」，并担心这些孤儿会绕过 gthread 方案。

**这个判断是错的。** `/proc/<pid>/status` 显示它们的 **PPID 都是 109660**，就是当前 master 的子进程。
PID 之所以小，是因为**内核 PID 空间会回绕**（`pid_max` 达到上限后回绕并重新随机化起点）。

worker 的真实生命周期（`ps -o lstart`）：

```
109660  Dec 25 10:47:01  master（自 12-25 起未重启）
30767   Dec 29 17:13:04  worker
30768   Dec 29 17:13:04  worker
42705   Dec 29 17:15:07  worker
64773   Dec 29 17:18:55  worker
```

⇒ 这 4 个 worker 是被 `WORKER TIMEOUT → SIGKILL` 打死后由 arbiter 补上的，
**全部是当前 master 的子进程** ⇒ `systemctl restart` 会连同它们一起收掉，
**不存在"孤儿绕过方案"的风险**。

### 7.6 预检带来的两点操作调整

1. **切换时机的判据要变**：故障是**阵发性**的（§7.1 采样瞬间 `wchan` 全是 `poll_schedule_timeout`、
   ESTABLISHED=0，说明那一刻没有 worker 被钉住）。⇒ 切换窗口内一旦看到
   `WORKER TIMEOUT` 计数上涨，要先判断是"切换引起"还是"本来就在复发"——
   建议**切之前先记下计数基线**（本轮基线：近 1 小时 10 次），切后按同一口径对比。
2. **建议切换前跑一次半开连接来源采样**（`scripts/_prod_halfopen_sampler.sh`，同样走 stdin 不落文件）：
   定位到底是哪些来源 IP 在"连上不发数据"，把 §5 第 2 条「客户端侧缓解」从泛泛提醒变成可点名的对象。

---

## 8. 半开连接来源采样（2026-12-29 17:30~17:36，生产现场实时取证）

脚本 `scripts/_prod_halfopen_sampler.sh`（同样走 stdin，远端不落文件、不留残留），采样间隔 2 秒。
实际跑了 **381 秒 / 约 190 个采样点**（17:30:18 ~ 17:36:39）—— 之后 ssh 传输被断开，
脚本的收尾汇总段没跑到，但逐点数据完整，不影响结论。

### 8.1 ★ 直接抓到 worker 阻塞在 socket 读上

```
17:36:14 EST 0  0  172.20.2.110:9123   50.10.1.35:61851
17:36:14 WORKER pid=30767 wchan=sk_wait_data threads=9
17:36:16 WORKER pid=30767 wchan=poll_schedule_timeout threads=9
```

`sk_wait_data` = 阻塞在 `sock.recv()`（内核等待对端数据）⇒ **生产现场的阻塞点被直接抓到**，
且与连接建立发生在**同一秒**，下一次采样即恢复。
这补上了此前只能靠 journal 栈回溯推断的最后一环。

### 8.2 采样窗口内 worker 没有重启

4 个 worker 的 PID（30767 / 30768 / 42705 / 64773）与 master（109660）**全程 185 个采样点未变**
⇒ 这 6 分钟内没有发生 `WORKER TIMEOUT → SIGKILL`。
与 §7.2 的「仍在复发」并不矛盾：故障是**阵发性**的（攒够一批就打满 4 个 worker，然后缓一阵）。

### 8.3 ★ 流量形态：每个请求独占一个 worker，常态已占掉一半

窗口内各来源的请求数：

| 来源 IP | 请求数 | 说明 |
|---|---|---|
| 172.20.2.5 | 90 | Uptime-Kuma 探活（每分钟探 `/` 与 `/login/`） |
| 50.10.1.35 | 88 | SQL 查询工具 |
| 50.10.1.7 | 41 | SQL 查询工具 |

合计 **219 次 / 370 秒 ≈ 0.6 请求/秒**。

连接形态（同一 IP 的不同源端口）：

| 连接 | 存活区间 | 持续采样点 |
|---|---|---|
| 50.10.1.7:62415 | 17:30:20 → 17:30:24 | 3 |
| 50.10.1.7:50259 | 17:30:28 → 17:30:33 | 3 |
| 50.10.1.7:64465 | 17:30:39 → 17:30:41 | 2 |
| 50.10.1.7:54252 | 17:30:45 → 17:30:51 | 4 |
| 50.10.1.35:61851 | 17:36:14 | 1 |

⇒ **50.10.1.7 在 31 秒内新建了 4 条连接**（4 个不同源端口），每条只活 2~6 秒。

**换算成 worker 占用**：sync worker 从 accept 到响应完成，**全程独占一个 worker**。
按每条连接占用 2~6 秒估算，219 个请求 × ~4 秒 ≈ 876 worker-秒 / 370 秒 ≈
**平均 2.4 / 4 个 worker 常驻被占（≈60%）**。常态已经贴着天花板，
任何一次突发（几个客户端同时发查询）就能打满 4/4 ⇒ 站点对所有请求假死。

这比「恶意半开连接」更朴素、也更有解释力：
**根因是 sync worker 的并发度只有 4，而每个请求都要独占一个 worker 长达数秒。**
§2.3 描述的「连上不发字节」是这个机制的**极端形态**（把占用时间拉满到 120 秒上限），
而**常态形态是慢查询本身**（`POST /api/v1/sqlquery/execute/` 执行数秒）。

### 8.4 §5 第 2 条的客户端侧建议要改方向

原建议是「让那几台机器上的 SQL 查询工具关掉多余的 keep-alive」——
采样显示 **50.10.1.7 压根没有复用连接**（31 秒内 4 条全新连接），
所以「关 keep-alive」对它无效。方向改成：

1. **限制并发查询数**（客户端侧串行化），而不是关 keep-alive；
2. 慢查询尽量走 Archery 的**异步执行**路径，别让同步 HTTP 请求长时间占住 worker；
3. 真正的兜底仍是 §4 的 gthread —— **32 个并发槽位 vs 现在的 4 个**。

---

## 9. 现场闭环：故障此刻正在发生（2026-12-29 17:47 ~ 17:48）

17:48 做就绪探测时，连续 5 次里 **2 次 8 秒超时**（curl code=000）⇒ **站点此刻正在 flapping**，
不是"已经过去的事故"。

### 9.1 4 个 worker 全部卡在 socket 读上

| pid | 状态 | wchan | 出生时间 |
|---|---|---|---|
| 30767 | S | **`sk_wait_data`** | 17:13:04 |
| 42705 | S | **`sk_wait_data`** | 17:15:07 |
| 105970 | S | **`sk_wait_data`** | 17:47:00（刚补的） |
| 105976 | S | **`sk_wait_data`** | 17:47:00（刚补的） |
| 109660（master） | S | `poll_schedule_timeout` | 12-25 10:47 |

探测结果：

```
try1 login=200 time=2.900
try2 login=000 time=8.001   ← 8 秒超时，不回响应
try3 login=200 time=1.137
try4 login=200 time=4.821
try5 login=000 time=8.002   ← 又超时
```

### 9.2 ★ 完整因果链在生产现场闭合

同一时刻到 9123 的已建立连接：

| 对端 | 条数 | Recv-Q | 判读 |
|---|---|---|---|
| **50.10.1.45** | 6 | **4649 ~ 4665 字节（未读）** | **请求已到内核缓冲区，但 worker 没空去读** |
| **50.10.1.35** | 1 | **5415 字节（未读）** | 同上 |
| 50.10.1.68 | 2 | 578 / 594 | 同上 |
| 50.10.1.41 | 8 | 0 | 真实用户浏览器（QuarkPC/Chrome 144），keep-alive 正常，但请求同样读不到 |

**每一环就此钉死**：

1. 50.10.1.45 / 50.10.1.35 发起慢 SQL 查询（请求体 ~4.6KB，对应 `POST /api/v1/sqlquery/execute/`）；
2. **sync worker 一个请求独占一个进程** ⇒ 几个并发慢查询就把 4 个 worker 全占满；
3. 占满期间，**别人新连接的数据堆在 Recv-Q 里没人读** ⇒ 用户看到"网站打不开"；
4. 被占住的 worker 里，30767 / 42705 已从 17:13 / 17:15 等到现在，超过 `--timeout 120` ⇒
   `WORKER TIMEOUT` → `no URI read` → `SIGKILL` → 补新 worker（17:47:00 一次 2 个），
   补上来的又立刻 accept 到同样堆积的连接 ⇒ 再次被占住。

### 9.3 ★ 需要修正 §2.3 的因果表述

§2.3 把触发条件写成「客户端连上但一个字节都不发」。生产现场证明：
**Recv-Q 里堆着 4.6KB 未读数据的连接，其杀伤力完全一样** —— 因为 worker 根本没空去读。
`no URI read` 是**结果**不是原因：worker 被 SIGKILL 的那一刻，它正在等的那个连接还没送来请求行。

**准确的根因表述**：

> **gunicorn sync worker 的并发度只有 4，而每个请求（尤其是慢 SQL 查询）都要独占一个 worker 长达数秒。
> 常态下 4 个 worker 已被占掉约 60%（§8.3），任何一次突发就能打满 4/4 ⇒ 站点对所有请求假死。**
>
> 「连上不发字节」只是这个机制最极端的形态（把单个 worker 的占用时间拉满到 120 秒上限）。

这个表述与 §8.3 的量化、§9.2 的现场证据完全自洽，也直接指向 gthread（32 个并发槽位）这个解法。

### 9.4 止血 vs 治本

| | 手段 | 效果 | 代价 |
|---|---|---|---|
| **止血** | `systemctl restart archery-v114-gunicorn` | **立刻换掉 4 个被钉死的 worker**，站点马上恢复 | 几秒中断；**治标** —— 同样流量下还会复发 |
| **治本** | §4 的 `--worker-class gthread --threads 8` | 并发槽位 4 → 32，慢查询只占一个线程 | 需要一个排期窗口 |

> ⚠️ **重启属于对 110 prod 的状态变更，必须先获明确授权才能执行。**
> 另：重启不会清掉客户端侧的慢查询来源（§8.4 的限并发），不治本的同时仍会再次触发。

---

## 10. 止血：重启 gunicorn（2026-12-29 17:50，已授权执行）

### 10.1 授权与范围

用户当轮明确回复「重启止血」⇒ 只执行**一条**动作：`systemctl restart archery-v114-gunicorn`。

**未改 unit 文件、未改代码、未动 qcluster、未装任何东西、未碰数据库。**
重启前后 unit 指纹一致（`0a5227ece680fdac4da172377ff6b0a1`）⇒ 这一点有据可查。

### 10.2 执行前后对比

| 项 | 重启前 | 重启后 |
|---|---|---|
| master | 109660（自 12-25 10:47） | **128720**（17:50:53 启动） |
| worker | 30767 / 42705 / 105970 / 105976，**全部 `sk_wait_data`** | **128733 / 128736 / 128738 / 128739**，全新 |
| `/login/` 探测 | **000，8.002s 超时** | **连续 6 次 200，0.012 ~ 0.031s** |
| 到 9123 的连接 | 17 条，Recv-Q 堆着 4.6~5.4KB 未读数据 | **空**（堆积随旧 worker 一并消失） |
| 内存 available / swap used | 1768 MB / 6867 MB | 1573 MB / 6443 MB |

- `restart rc=0`，耗时 **53 秒**
  （被钉死的 worker graceful stop 要等超时，systemd `TimeoutStopUSec=1min30s` 兜底）
- 就绪探测在第 4 次尝试（≈4s）返回 200
- **qcluster 未重启**（前后 `systemctl is-active` 均 active）

### 10.3 journal 上 marker 之后那 2 次 WORKER TIMEOUT 是旧实例的收尾

```
17:50:14  WORKER TIMEOUT (pid:105970) / (pid:105976)      ← 旧 master 109660
17:50:14  Error handling request (no URI read) ×2
17:50:15  Worker (pid:105970 / 105976) was sent SIGKILL!
17:50:15  Booting worker with pid: 124953 / 124955        ← 旧 master 补的，随即被 stop
17:50:24  systemd: Stopping Archery v1.14.0 Gunicorn
17:50:54  systemd: Started ...
17:50:54  Starting gunicorn 22.0.0 / Booting worker ×4    ← 新实例
```

⇒ 那 2 次 WORKER TIMEOUT / 2 次 no URI read **全部发生在旧实例停止之前**，
**新实例（17:50:54 起）零超时**。

### 10.4 ⚠️ 这是治标，不是治本

重启只是把被钉死的 4 个 worker 换成新的，**根因一样没动**：

- unit 仍是 `-w 4 ... --timeout 120`（**sync**）⇒ 并发槽位仍然只有 **4**；
- 客户端侧的慢查询来源（50.10.1.45 / 50.10.1.35 / 50.10.1.7）也**没变**。

⇒ **同样的流量下还会复发**，重启只是把计时器清零。

治本仍然是 §4 的 `--worker-class gthread --threads 8`（并发槽位 4 → 32）。
另外 §8.4 的客户端侧「限并发」**不依赖 prod 变更，可以先在客户端侧推进**。

---

## 11. 客户端归因：并发连接数远超 worker 数

### 11.1 访问日志归因（近 2 小时）

| 来源 IP | 请求数 | `POST /api/v1/sqlquery/execute/` 次数 | User-Agent |
|---|---|---|---|
| **50.10.1.68** | **2236** | 0 | Chrome 159 |
| **50.10.1.78** | **1540** | 0 | Edge 159 |
| 50.10.1.45 | 722 | 3 | Chrome 157 |
| 50.10.1.185 | 628 | 0 | Firefox 162 |
| 50.10.1.152 | 448 | **96** | Chrome 159（另 3 次 curl/8.13.0） |
| 50.10.1.14 | 384 | — | — |
| 50.10.1.18 | 377 | — | — |
| 172.20.2.5 | 226 | 0 | Uptime-Kuma 探活 |
| 50.10.1.35 | 174 | **74** | — |
| 50.10.1.109 | 171 | — | — |
| 50.10.1.41 | 167 | 12 | Chrome 144 / QuarkPC |
| 50.10.1.132 | 116 | 12 | — |
| 50.10.1.7 | 88 | **88** | — |
| 50.10.1.30 | 84 | 4 | — |

### 11.2 突发形态：单分钟 1009 个请求

每分钟请求数（近 2 小时）峰值：

| 分钟 | 请求数 |
|---|---|
| **17:17** | **1009** |
| 16:53 | 453 |
| 16:49 | 323 |
| 17:16 | 321 |
| 15:54 | 321 |

17:17 这一分钟的来源分布：**50.10.1.68 占 838 条（83%）**、50.10.1.109 占 164 条。

⇒ 浏览器一次页面加载会连带拉几十个静态资源（§11.4 的 URL TOP 15 全是 `/static/...`），
**单个客户端就能在某分钟打出几百个请求**。

### 11.3 ★ 真正的数量级矛盾：并发连接 17 vs worker 4

§9.2 的现场快照里，**同一时刻到 9123 的已建立连接有 17 条**
（50.10.1.45 六条、50.10.1.41 八条、50.10.1.68 两条、50.10.1.35 一条），
而 **sync worker 只有 4 个**。

**Chrome / Edge 对同一域名默认开 6 条并行连接**（HTTP/1.1 per-host 上限）⇒
**一台客户端机器就可能同时占住 6 个 worker 槽位**，而全场只有 4 个。
于是：4 条在服务，其余 13 条排队，其请求数据堆在 Recv-Q 里没人读 ⇒ 浏览器一直转圈，用户以为"打不开"。

这补完整了 §8.3 / §9.3 的表述：

> **sync worker 的并发槽位只有 4，而客户端侧的并发连接数常态在 10~17 条；
> 一个浏览器标签页就能吃掉 6 条槽位，慢查询再把每条槽位的占用时间拉长到秒级。**

### 11.4 客户端侧「限并发」的具体含义（不依赖 prod 变更，可先做）

| 对象 | 建议 |
|---|---|
| **50.10.1.152 / 50.10.1.7 / 50.10.1.35**（execute/ 调用前三名，合计 258 次 / 2h） | SQL 查询工具**串行执行**，不要多查询并发；长查询走 Archery **异步执行**路径 |
| **50.10.1.68 / 50.10.1.78**（请求量前二，合计 3776 次 / 2h） | 避免同一页面长时间挂着大量标签 / 频繁刷新；`/sqlquery/` 页一次会拉几十个静态资源 |
| 全部客户端 | 缩短 keep-alive 空闲时间，减少服务端「等下一个请求」的连接 |

> ⚠️ 这些只是**缓解**。客户端再怎么收敛，**并发槽位只有 4** 这个事实不变 ——
> **gthread 把槽位提到 32 才是把天花板抬上去。**

---

## 12. 止血后复核 + 一处判据修正（2026-12-29 17:54）

### 12.1 重启后 3.5 分钟的复核结果

| 项 | 结果 |
|---|---|
| `archery-v114-gunicorn` / `qcluster` | active / active（**qcluster 未重启**） |
| 新 master | 128720（17:50:53 启动） |
| 连续 8 次 `/login/` 探测 | **全部 200**：5.243s（worker 刚唤醒）、0.020、0.016、0.018、0.016、0.016、0.014、0.014 |
| 新实例（17:50:54 起）`WORKER TIMEOUT` / `no URI read` / `SIGKILL` | **0 / 0 / 0** |
| 到 9123 的连接 | 空（无堆积） |
| 近 10 分钟被正常服务的请求 | 599 个（50.10.1.45 占 307、50.10.1.41 占 159、50.10.1.68 占 69） |

⇒ **止血生效，站点恢复正常服务。**

### 12.2 ★ 判据修正：`sk_wait_data` 本身不是故障

复核时 4 个 worker **依然全部是 `sk_wait_data`**，但站点 **14ms 就回**。

对比故障时刻（§9.1）：同样是 4 个 worker 全部 `sk_wait_data`，
但那时探测 8s 超时、且有 7 条连接 Recv-Q 堆着 4.6~5.4KB 未读数据。

⇒ **`sk_wait_data` = worker 在已 accept 的连接上等对端数据，是 sync worker 的正常空闲态**，
单独出现不构成故障。

**正确的致命判据是三者同时成立**：

1. 全部 worker 都卡在 `sk_wait_data`；
2. 有已建立连接的 **Recv-Q 堆积未读**（请求到了内核缓冲区但没人读）；
3. 正常请求探测**超时**。

⇒ 以后判断"是不是又假死了"，不要只看 worker 的 wchan，
**必须同时看 `ss -tn state established '( sport = :9123 )'` 的 Recv-Q 列 + 实打一次请求的响应时间**。

---

## 13. 治本上线：110 prod 切 gthread（2026-12-29 18:00，已授权执行）

### 13.1 为什么必须切、不能只重启

只重启的实测边界（17:50 那一轮）：

| 时刻 | worker 状态 | 到 9123 的并发连接 | 探测 |
|---|---|---|---|
| 17:48（故障中） | 4 个全 `sk_wait_data` | 17 条，Recv-Q 堆 4.6~5.4KB | 5 次里 2 次超时 |
| 17:54（重启后 3.5 分钟） | 4 个全 `sk_wait_data` | **0 条** | 8 次全 200（0.014s） |
| **17:58（重启后 7 分钟）** | **4 个全 `sk_wait_data`** | **23 条，堆到 7.2KB** | **8 次全超时** |

⇒ **单纯重启只能撑约 7 分钟**：它清空了积压，但 **sync worker 的并发槽位仍然是 4**，
而常态并发连接是 17~23 条 ⇒ 必然重新堆满。要真正止血只能把槽位从 4 提到 32。

### 13.2 变更内容（只有一行）

```diff
- ExecStart=.../gunicorn archery.wsgi:application -w 4 -b 0.0.0.0:9123 --access-logfile - --error-logfile - --timeout 120
+ ExecStart=.../gunicorn archery.wsgi:application -w 4 --worker-class gthread --threads 8 -b 0.0.0.0:9123 --access-logfile - --error-logfile - --timeout 120
```

`-w 4` / `--timeout 120` / 端口 / 日志参数 **一律不动**。

**安全措施**：

- unit 已备份到 `/etc/systemd/system/archery-v114-gunicorn.service.bak.202612291800`
  （改前 md5 `0a5227ece680fdac4da172377ff6b0a1`）
- `sed` 前校验目标模式**恰好命中 1 次**，否则中止且不做任何修改
- **60 秒内不就绪自动回滚**（恢复备份 + daemon-reload + restart）
- **qcluster 未动**、代码未改、数据库未碰
- 回滚命令：

```bash
cp -a /etc/systemd/system/archery-v114-gunicorn.service.bak.202612291800 \
      /etc/systemd/system/archery-v114-gunicorn.service
systemctl daemon-reload && systemctl restart archery-v114-gunicorn
```

### 13.3 切换结果

| 项 | 切换前 | 切换后 |
|---|---|---|
| `ExecStart` | `-w 4 -b ...`（无 worker-class） | `-w 4 --worker-class gthread --threads 8 -b ...` |
| master | 128720 | **58541**（18:01:18 启动） |
| **worker 主线程 wchan** | `poll_schedule_timeout`（sync） | **`ep_poll`**（gthread）⇒ 机制已切换 |
| worker 线程数 | 9 | 11 ~ 17（gthread 线程池按需增长） |
| `/login/` 探测 | 8 次全超时 | **10 次全 200**，0.014 ~ 0.063s |
| 到 9123 的连接 | 23 条，Recv-Q 堆到 7.2KB | **3 条，Recv-Q 全 0** |
| 切换后 `WORKER TIMEOUT` / `no URI read` / `SIGKILL` | 近 30 分钟 6 次 WORKER TIMEOUT | **0 / 0 / 0** |
| MySQL | Threads_connected 22 | **27**（在 32 个槽位内）/ Max_used 56 / max_connections 2000 ⇒ 吃得下 |
| 内存 available / swap used | 1573 MB / 6867 MB | **1567 MB / 6442 MB** ⇒ **gthread 没多吃内存** |
| restart 耗时 | 53 秒 | 32 秒 |
| 就绪 | — | 第 4 次探测返回 200 |

### 13.4 gthread 之后仍然成立的边界

- **卡住的线程不会被回收**：gthread 的 `--timeout` 变成 worker 心跳语义，
  单条卡连接只占一个线程，不再拖垮整个 worker，但**那条线程会一直占着**。
  ⇒ 客户端侧的「限并发」（§11.4）依然该做。
- **DB 持久连接上限约 32 条**（`CONN_MAX_AGE=50` ⇒ 每线程至多 1 条），
  prod `max_connections=2000`、实测 Threads_connected 27 ⇒ 余量充足。

### 13.5 切换后的 10 分钟观察窗口（18:02:19 ~ 18:12:25）

采样间隔 10 秒，每次记：`/login/` 探测结果 / 到 9123 的连接数 /
**Recv-Q 堆积未读的条数（关键指标）** / 每分钟请求量 / worker 主线程 wchan。

| 时刻 | 探测 | 并发连接 | **Recv-Q 堆积** | 请求/分钟 |
|---|---|---|---|---|
| 18:04:50 | 200 / 0.015s | 14 | **0** | 1054 |
| **18:05:00** | 200 / 0.016s | 14 | **0** | **1317**（峰值） |
| 18:06:31 | 200 / 0.015s | 20 | **0** | 400 |
| 18:08:02 | 200 / 0.027s | 12 | 2 | 175 |
| 18:12:14 | 200 / 0.023s | 1 | **0** | 11 |

**59 个采样点全部 200**，耗时 **0.013 ~ 0.031s**；
`stuck`（Recv-Q 堆积未读）在 **58/59 个采样点为 0**，唯一一次是 18:08:02 的 2 条 —— 当时探测仍为 200/0.027s，
说明即使有短暂堆积也不会拖垮站点。

| 汇总 | 结果 |
|---|---|
| 切换后 `WORKER TIMEOUT` / `no URI read` / `SIGKILL` | **0 / 0 / 0** |
| worker 重启记录 | 只有启动时那 4 条 `Booting worker` ⇒ **11 分钟零重启** |
| worker 主线程 wchan | 4 个全是 `ep_poll` |
| worker 线程数 | 15 / 6 / 13 / 10（gthread 线程池**按需增长**，负载不均是正常的） |
| MySQL `Threads_connected` | **38**（远低于 `max_connections=2000`；含 qcluster 与其他进程） |
| `Max_used_connections` | 56（仍是历史峰值，未被本次突破） |
| 内存 available | 1567 MB → **1084 MB** |
| swap used | 6442 MB → **6437 MB**（**没增长 ⇒ 没有在换页**） |

**关键对照**：观察窗口内的**峰值负载 1317 请求/分钟、并发连接 20 条**，
**都超过切换前打挂站点的那一轮**（1009 请求/分钟、23 条连接），
而整个窗口内 **一次都没有假死**。

### 13.6 遗留观察项：内存 available 下降约 480 MB

切 gthread 后 `available` 从 1567 MB 降到 **1084 MB**（-483 MB），
`swap used` 基本没变（-5 MB）⇒ **不是换页，是真实占用**。
来源是 32 个 gthread 线程的栈与每线程独立的运行时开销。

- prod 总内存 7802 MB，available 1084 MB，**仍够用**；
- 但 §5 已记「prod 内存余量偏紧、swap 已用 6.8 GB」，
  所以**建议单独排一次内存体检**，并在后续一段时间盯 `free -m` 的 available 是否继续下滑。
- 若 available 持续下滑而 swap 开始增长（`vmstat` 的 si/so > 0），
  下一档方案是 `-w 4 --threads 4`（槽位 32 → 16）或 `-w 6 --threads 4`（槽位 24、进程数换内存），
  **不要**直接把 `--timeout` 调小（会误杀慢 SQL 查询，见 §4）。
