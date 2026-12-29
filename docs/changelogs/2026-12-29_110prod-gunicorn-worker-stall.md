# 110 prod —— 「网站打不开」诊断：gunicorn sync worker 被半开连接钉死

> **日期**：2026-12-29
> **事件**：钉钉告警「DBA·数据库审核平台 · 服务异常 · timeout of 16000ms exceeded」，
> 监控地址 `http://prodarchery.ahggwl.com:9123/`，告警时间 2026-12-29 17:11:00
> **处置**：**110 prod 零改动**（只读排查 + 方案留档，等排期）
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
   关掉多余的 keep-alive 或降低并发，可显著减少半开连接。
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
