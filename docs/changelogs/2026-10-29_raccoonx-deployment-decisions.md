# 2026-10-29 RaccoonX 部署 · 五项决策落地

## 一句话

决策人就 **RaccoonX 与 Archery 在 110 prod 同机部署** 拍板五项：
**① 同机 ② 不做内存腾挪 ③ AI 功能不做 ④ 允许在 110 prod 装 Python 3.11 但不能影响 Archery 代码
⑤ 先从 134 dev 测试**。

其中 **② 与 ① 相互抵消** —— 同机部署原本的内存前提是"先腾出 ~1.4GB"，不腾挪则这个前提消失，
**同机能否成立必须由 134 dev 的实测数据回答，不能由估算回答**。这正是 ⑤ 的真正价值。

---

## 一、五项决策

| # | 决策 | 判定 | 对现有文档的影响 |
|---|---|---|---|
| 1 | **同机** —— 采纳 RaccoonX 与 Archery 在 110 prod 同机 | ✅ 采纳 | 同机评估文档从"备选方案"升为**采用方案**；v2 §9 部署拓扑由双机改同机 |
| 2 | **不做** —— 不执行 qcluster 8→3 + gunicorn 4→3 的内存腾挪 | ✅ 不做 | **内存前提消失** → 见 §二 |
| 3 | **AI 不做** —— 不装 Ollama 本地模型 | ✅ 不做 | 巡检的 AI 能力关闭；Phase 0 必须验证主流程不受影响 |
| 4 | **允许在 110 prod 装 Python 3.11，但不能影响 Archery 代码** | ✅ 允许 + 附隔离红线 | 见 §三 |
| 5 | **先从 134 dev 测试** | ✅ 执行 | Phase 0 授权启动，目标机器 = 134 dev，**不碰 110 prod** |

---

## 二、决策 ② 的连锁后果：同机方案的内存前提消失（**本文最重要的一节**）

`docs/plans/2026-10-28_raccoonx-110prod-colocation-assessment.md` §5.2 给的腾挪方案里，
**方案 1（qcluster 8→3）+ 方案 2（gunicorn 4→3）可腾出 ~1.4 GB**，
叠加现网 896 MB available → 可用约 2.3 GB → RaccoonX（估算常驻 400~700 MB）跑得开。

**决策 ② = 这两项都不做 → 1.4 GB 的腾挪额度归零 → 可用内存仍只有 896 MB。**

现网客观条件（2026-10-28 实测，未变）：

| 项 | 值 |
|---|---|
| 内存总量 | 7802 MB |
| **available** | **896 MB** |
| swap | 16383 MB，**已用 4889 MB（4.78 GB）** —— 系统已在吃 swap |
| mysqld RSS | 2800 MB |
| java dbscrew RSS | 1582 MB |
| qcluster worker | 8 × ~220 MB = 1770 MB |
| gunicorn | 5 × ~270 MB = 1350 MB |

### 2.1 新的判定标准：改用 134 dev 实测值回答

原评估的"400~700 MB 常驻"是**工程估算**。决策 ② 落地后，这个估算成了唯一的依据 —— 而估算不够格
决定一台生产机的部署形态。所以必须先在 134 dev 实测，再回填判定：

| 134 dev 实测常驻 RSS | 110 prod 同机判定 |
|---|---|
| **< 400 MB** | ✅ 同机可行 —— 896 MB available 有足够余量 |
| **400 ~ 700 MB** | ⚠️ 临界 —— 需同时实测巡检高峰值；**峰值 < 896 MB 才算安全** |
| **700 ~ 900 MB** | ❌ 同机不可行 → 回到双机拓扑（110 prod 不装，或 134 dev + 110 prod 分开） |
| **> 900 MB** | ❌ 同机绝对不可行 → 必须分机 |

> **这就是决策 ⑤ 的真正意义**：不是"先试试看"，而是**用实测数据替代估算，去决定 110 prod 到底同机还是分机**。
> 134 dev 有 64 GB 内存 / 41 GB 可用，是干净的测量场。

### 2.1.1 ✅ 2026-10-29 实测回填：**同机可行**

Phase 0 已在 134 dev 实测完成（详见
[`../designs/2026-10-29_raccoonx-api-probe.md`](../designs/2026-10-29_raccoonx-api-probe.md) §4）：

| 指标 | 原估算 | **实测** |
|---|---|---|
| 空载常驻 RSS | 400~700 MB | **120.1 MB** |
| 巡检峰值 RSS | 1.0~1.5 GB | **253.0 MB** |
| 磁盘占用 | ~1.1~1.7 GB | **947 MB** |

→ **落点在判定表第一行：✅ 同机可行，余量约 643 MB（3.5 倍）。**

> **决策 ②「不做内存腾挪」不影响同机结论** —— 原估算把需求夸大了 **4~6 倍**。
> 这条正好印证「用实测替代估算」的价值：**按估算做决策会误判为不可行**。
>
> ⚠️ 前提：110 prod 装的必须是**同一套依赖**（本次已锁 22 个包的精确版本，见 api-probe §8.1）。

### 2.2 实测必须记录的四组数

Phase 0 在 134 dev 跑巡检时，同步采集：

| # | 指标 | 采集方式 |
|---|---|---|
| 1 | 启动后空载常驻 RSS | `ps -o rss` 取 web 进程 |
| 2 | 巡检进行中的峰值 RSS | 巡检任务运行期间轮询采样 |
| 3 | 巡检结束回落后的 RSS | 验证有无内存泄漏 |
| 4 | 磁盘实际占用 | `du -sh /opt/raccoonx` + `du -sh /opt/raccoonx/data` |

> 实测值回填后，本文档 §2.1 的判定表直接出结论，不再需要"估算"这个中间物。

---

## 三、决策 ④ 的隔离红线（110 prod 装 Python 3.11）

决策人原话：**「允许，但是不能影响 archery 代码」**。展开成可执行、可检查的红线：

| # | 红线 | 具体要求 | 验证方式 |
|---|---|---|---|
| 1 | **不改 Archery 任何文件** | 不动 `/dbdata/archery_v114_c9236a0/` 下**任何**文件（settings.py / .env / manage.py / urls.py / venv / 模板 / 静态文件）| 部署前后 `find /dbdata/archery_v114_c9236a0 -newer <时间戳>` 应为空 |
| 2 | **不动 Archery 的 venv** | 现有 venv 基于 Python 3.9.10，`venv/bin/python` 软链到 `/usr/local/bin/python3.9` —— **一个字节都不碰** | `readlink -f venv/bin/python` 部署前后一致 |
| 3 | **⚠️ 绝对不改 `/usr/local/bin/python3`** | 110 prod 的 `python3` = **3.9.10**，是 Archery 整条依赖链的起点。新 Python 必须装成 **`/usr/local/bin/python3.11`**（带小版本号），**改 `python3` 软链会让 Archery 立刻挂** | 部署前后 `python3 --version` 仍为 3.9.10；`python3.11 --version` 为 3.11.x |
| 4 | 独立目录 | `/dbdata/raccoonx/`（与 `archery_v114_c9236a0/` 平级，同一分区）| `ls -ld /dbdata/raccoonx` |
| 5 | 独立 venv | `/dbdata/raccoonx/venv`（Python 3.11），**不复用 Archery venv** | `venv/bin/python --version` = 3.11.x |
| 6 | 独立 systemd unit | `raccoonx.service`，独立 `Restart` / `LimitNOFILE` | `systemctl cat raccoonx.service` |
| 7 | 独立运行用户 | `raccoonx`（**不复用 archery**，权限面更小）| `id raccoonx` |
| 8 | 独立端口 | 5003 | `ss -lntp \| grep :5003` |
| 9 | **不共用 MySQL 库** | RaccoonX 的 SQLite 落 `/dbdata/raccoonx/data/`，**不写 Archery 元库一个字节** | Archery 元库表数/行数部署前后不变 |
| 10 | 资源限额 | `MemoryMax=` / `CPUQuota=` / `Nice=` —— **防止巡检高峰把生产机拖垮** | `systemctl show raccoonx -p MemoryMax` |
| **11** | **⚠️ Python 3.11 必须带 `_sqlite3`** | **RaccoonX 全靠 SQLite 存储**（7 个 `.db` 文件）。Python 没编出 `_sqlite3` → `import sqlite3` 直接 ModuleNotFoundError → **服务根本起不来**。必须：装 `sqlite-devel` → `pkg-config --exists "sqlite3 >= 3.7.15"` 返回 0 → configure 后确认 `config.status` 里 `MODULE__SQLITE3_STATE=enabled` → 装完 `python3.11 -c "import sqlite3"` 验证 | 见下方"红线 11 的实测背景" |

> **红线 3 是最容易踩且后果最严重的一条**：110 prod 的 Archery venv 是 3.9 建的，
> 新装 Python 时若图省事动了 `python3` 这个不带版本号的软链，
> Archery 下次重启就会因为解释器版本变化而失败。**必须用带小版本号的目标路径。**
>
> **红线 11 是 134 dev 实测踩出来的**（详见 §六 坑 15~17）：
> 134 dev 上那个"现成的 Python 3.11.6"**就是没有 `_sqlite3` 的** —— 当年源码编译时
> `pkg-config` 找不到 `sqlite3.pc`，configure 判定 `MODULE__SQLITE3_STATE=disabled`，
> 于是 `Setup` 里被写成 `# _sqlite3`。RaccoonX 一 import 就挂。
> **所以 110 prod 新装 Python 3.11 时，不能假设"装完就有 sqlite3"，必须显式验证。**
> 本次 134 dev 的解法：用机器上现成的 `/root/Python-3.11.10` 源码，装 `sqlite-devel` 后
> **重新 configure**（`PKG_CONFIG_PATH=/usr/lib64/pkgconfig`）→ `make` → `make install` 到
> **独立 prefix `/opt/raccoonx/python3.11`** → 验证 `import sqlite3` 通过。

---

## 四、决策 ③（AI 不做）的连带影响

| 项 | 内容 |
|---|---|
| 不装 | `qwen3:30b`（约 18 GB 磁盘）、`nomic-embed-text`（嵌入模型）|
| 省下的资源 | 磁盘 ~18 GB + 内存 ~3~4 GB（本地模型常驻）|
| **必须验证** | RaccoonX 的 AI 模块（`modules/intelligence/ai_helper.py` 等）在无 Ollama 时是否有**干净降级路径** —— 若巡检主流程因 AI 缺失而报错，则"AI 不做"不等于"巡检不受影响" |
| 数据出境 | 与 8/19 教训一致：**不配任何云端 LLM / 云知识库 API Key** |

> Phase 0 阶段 E（跑巡检）时，**必须确认巡检在 AI 完全关闭的状态下能跑完并出报告**。

---

## 五、执行顺序（决策 ① + ⑤ 落地）

```
Phase 0（134 dev，只读探路）
  ├─ 装 RaccoonX v26.10.27.1（独立 venv / 独立 systemd / 不碰 Archery）
  ├─ 造 raccoonx_probe 库 + 50 万行无索引表 big_scan
  ├─ 跑一次巡检 → 生死线判定（A/B/C/D）
  ├─ 实测 RSS（空载 / 峰值 / 回落）+ 磁盘占用  ← 决定 110 prod 同机还是分机
  └─ 抄 4 个 API 端点的真实契约
        │
        ├─ 结局 C/D → 认账停手（整个项目停）
        ├─ 结局 A/B + 实测 RSS ≤ 700MB → 110 prod 同机部署（按 §三 十条红线）
        └─ 结局 A/B + 实测 RSS > 700MB → 回到双机拓扑（v2 原方案）
```

**Phase 0 跑完前，110 prod 一个字节都不动。**

---

## 六、本轮新踩的坑（Phase 0 实测补充）

| # | 坑 | 现象 | 解法 |
|---|---|---|---|
| 11 | **GitHub tag tarball 的解压目录名去掉 `v` 前缀** | tag 是 `v26.10.27.1`，解出来是 `/opt/DBCheck-26.10.27.1`；按 runbook 写的 `mv /opt/DBCheck-v26.10.27.1` 直接 `mv: cannot stat` | 解压后先 `ls -d /opt/DBCheck*` 确认实际目录名再 mv |
| 12 | **`requirements.txt` 在 `deploy/` 下，仓库根没有** | runbook §3.3 写的 `pip install -r requirements.txt` 找不到文件 | 用 `deploy/requirements-docker.txt`（Docker 构建用的精简版）|
| 13 | **完整 requirements 里有装不上的驱动** | `dmpython`（需 DM8 客户端库）、`gbase8sdb`（需 GBase SDK）、`yasdb`（本地 wheel 文件）| 走 docker 版清单；**只巡检 MySQL 时连 JDBC/ODBC 系列都可以不要** —— 省的不只是安装时间，还有常驻 JVM 的 250~400 MB |
| 14 | **134 dev 已有的 python3.11 在 `/usr/local/bin/`** | 与 110 prod 情况相反（那边 `python3` 就是 3.9.10）| 134 dev 用 `/usr/local/bin/python3.11`；**110 prod 必须新编译且用带版本号的目标路径**（红线 3）|
| 15 | **⚠️ 134 dev 的 Python 3.11.6 没有 `_sqlite3`** | 当年源码编译时 `pkg-config` 找不到 `sqlite3.pc` → configure 判定 `MODULE__SQLITE3_STATE=disabled` → `Setup` 里写成 `# _sqlite3 _tkinter _curses pyexpat` → **`import sqlite3` 直接 ModuleNotFoundError** → RaccoonX 起不来 | 用机器上现成的 `/root/Python-3.11.10` 源码，装 `sqlite-devel` → **重新 configure**（`PKG_CONFIG_PATH=/usr/lib64/pkgconfig`）→ `make` → `make install` 到**独立 prefix** → 验证 `import sqlite3` |
| 16 | **CentOS 7 上 pkg-config 找不到 sqlite3** | `sqlite-devel` 已装，但 `/usr/lib64/pkgconfig/sqlite3.pc` 不在 pkg-config 默认搜索路径 → configure 静默 disable sqlite3 | `export PKG_CONFIG_PATH=/usr/lib64/pkgconfig:/usr/share/pkgconfig`；**configure 后必须查 `config.status` 里 `MODULE__SQLITE3_STATE` 是否 `enabled`** |
| 17 | **pip 在 CentOS 7 上会选需要 glibc 2.28 的新版本** | pip 解析到最新版（如 numpy 2.x / pandas 2.3）→ 其 wheel 只发 `manylinux_2_28` → CentOS 7（glibc 2.17）不匹配 → **回退源码编译** → 撞上坑 18 → **21 个包全军覆没** | 锁版本到有 `manylinux_2_17` wheel 的版本 + `--only-binary=:all:`（禁止 sdist 回退）。实测：`numpy==1.26.4` / `pandas==2.2.3` / `gevent==24.2.1` / `cryptography==42.0.8` 全部命中 wheel |
| 18 | **全局 `CC`/`CXX` 指向已卸载的 devtoolset-9** | `/etc/profile.d/devtoolset-9.sh` 写着 `export CC=/opt/rh/devtoolset-9/root/usr/bin/gcc`，但机器上**只有 devtoolset-8** → 任何源码编译立刻 `error: [Errno 2] No such file or directory` | **只在本次命令内覆写** `CC=/opt/rh/devtoolset-8/root/usr/bin/gcc`（gcc 8.3.1）。**不改 `/etc/profile.d/`** —— 那是机器级配置，影响面大，不属于本次授权范围 |

---

## 七、本轮已完成的实际动作

| # | 动作 | 状态 |
|---|---|---|
| 1 | 134 dev 下载 RaccoonX v26.10.27.1 tarball | ✅ 151 MB |
| 2 | 134 dev 解包到 `/opt/raccoonx` | ✅ 173 MB（drivers/ 目录含大量 JDBC jar）|
| 3 | 134 dev 建独立 venv（Python 3.11.6）| ✅ pip 26.2.2 |

**边界**：Phase 0 全程**只动 134 dev**，未碰 110 prod，未碰 Archery 代码，
未修改 Archery 的 venv / settings / .env。

---

## 八、关联文档

- `docs/plans/2026-10-28_raccoonx-110prod-colocation-assessment.md` —— 存储后端 + 资源评估（本决策的依据）
- `docs/plans/2026-10-28-raccoonx-phase0-runbook.md` —— Phase 0 执行步骤
- `docs/designs/2026-10-28_raccoonx-integration-design-v2.md` —— 详细设计（部署章节待按同机方案修订）
