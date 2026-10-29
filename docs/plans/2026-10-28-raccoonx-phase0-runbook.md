# Phase 0 执行 Runbook · RaccoonX 接入 Archery

- **日期**：2026-10-28（**2026-10-29 授权启动**）
- **状态**：**执行中**（2026-10-28 决策人拍板"先不装，等另行安排"→ **2026-10-29 决策人拍板"先从 134 dev 机器测试"**，Phase 0 解锁）
- **目标机器**：**只动 134 dev**（`root@172.20.2.134`）· **绝不碰 110 prod**
- **本次附带目标**：除生死线验证外，**必须实测 RaccoonX 的常驻 / 峰值 RSS 与磁盘占用** ——
  110 prod 同机方案已拍板但**不做内存腾挪**（available 仅 896 MB），
  能否同机由本阶段的实测值决定，详见
  [`../changelogs/2026-10-29_raccoonx-deployment-decisions.md`](../changelogs/2026-10-29_raccoonx-deployment-decisions.md) §二
- **性质**：**不写一行 Archery 业务代码**，只在 134 dev 装一个开源工具 + 跑一次巡检 + 抄下真实 API 契约
- **关联**：[实施规划](./2026-10-28-raccoonx-integration-plan.md) §3 / §5.3

---

## 0. TL;DR

| 项 | 内容 |
|---|---|
| 干什么 | 在 134 dev 装 RaccoonX → 配数据源 → 跑一次巡检 → **验证能不能给出"建议加索引"** → 抄下真实 API 契约 |
| 产出 1 | `docs/designs/2026-10-28_raccoonx-api-probe.md`（**实测**契约，替换 8/21 设计稿里的假设值）|
| 产出 2 | 一句明确结论：**这个项目做 / 不做** |
| 耗时 | 0.5~1 天（其中装依赖可能占 1~2 小时，取决于网速）|
| 可逆性 | **完全可逆** —— 第 9 节给了卸载步骤，删干净即回到今天的状态 |
| 阻断关系 | **Phase 1 开工前必须跑完**（见规划 §5.3）|

---

## 1. 判定矩阵：生死线的四种结局（**先读这段**）

> ⚠️ **本 runbook 修正了 8/21 设计稿的一个模型错误**，这是开工前必须知道的事：

8/21 定的生死线原话是"拿那条 50 万行全表扫描 SQL 走一遍，看报告里有没有**建议加索引**"。
但 **RaccoonX 是"巡检数据库"的工具，不是"审一条 SQL"的工具** —— 它和 SOAR 的产品形态不一样。
（SOAR 是 SQL 优化器，所以"给一条 SQL 加索引建议"对它是本行；RaccoonX 的产物是**库级风险条目 + Word 报告**。）

所以生死线必须拆成**两问**，四种结局：

| 结局 | 库级能不能发现"缺索引" | 能不能对具体 SQL 给"加索引"建议 | 判定 | 后续 |
|---|---|---|---|---|
| **A** | ✅ 能（表无索引 / 字段无索引 / 索引设计不合理）| ❌ 不能 | **项目成立** | Archery 侧把"表缺索引"转成**可执行的建索引 DDL**（这是 Archery 的强项），交给 DBA 走常规 DDL 工单 |
| **B** | ✅ 能 | ✅ 能 | **完美对齐 8/19 痛点** | 项目成立，且价值最高 —— 规划里的复制 SQL 交互照做 |
| **C** | ❌ 不能（只给字符集/引擎/主键这类通用规则）| ❌ 不能 | **项目价值大打折扣** | **停下来重新评估**，不要硬写 Phase 1 |
| **D** | ❌ | ❌ | **工具没用** | **整个项目停**，改走 v0.4.1 慢 SQL 索引解析路线 |

**8/19 的教训不允许重演**：SQLAdvisor 和 SOAR 都是"装上了、报告能出、业务上没用"被否掉。
所以结局 C 和 D 必须**认账停手**，不能降级标准硬着头皮上。

> 附录 A 有一张**待确认清单**（Phase 0 里顺手就能查），列的是"哪些巡检规则跟索引沾边"，
> 以及"巡检 API 能不能接收一条 SQL 进去分析"这两个关键未知。

---

## 2. 前置事实（2026-10-28 在 134 dev 实测，不是猜的）

### 2.1 环境

| 项 | 实测值 | 判定 |
|---|---|---|
| Python | `/usr/local/bin/python3.11` = 3.11.6 | ✅ 满足 RaccoonX 的 3.10+ 要求 |
| venv 模块 | `/usr/local/bin/python3.11 -m venv` 可用 | ✅ |
| pip | 24.0（python 3.11）| ✅ |
| git | 1.8.3.1（CentOS 7 老版本）| ⚠️ 见 §8 坑 1 |
| 磁盘 `/` | 63G 总 / **34G 空闲** | ✅ |
| 内存 | 64G 总 / **41G 可用** | ✅ |
| 5003 端口 | **无监听** | ✅ 可用 |
| `archery` 用户 | 存在（uid=1000, gid=1000）| ✅ 可用作服务账号 |
| MySQL | 8.0.22，`/usr/bin/mysql` 客户端在 | ✅ |
| 编译工具 | make / gcc / tar / unzip / curl / wget 全在 | ✅ |

### 2.2 Archery 里的 MySQL 实例（巡检数据源）

| id | 名称 | host:port | user | 用途 |
|---|---|---|---|---|
| **1** | archery | `172.20.2.134:3306` | `dbops` | ✅ **选这个** —— 和 Archery 同机，能看到 Archery 自己的库（贴近真实场景）|
| 2 | 测试 MySQL 8.0 | `127.0.0.1:3306` | `dbops` | 备选 |

**密码不写在本文件里**（本文件进 git）。取值方法见 §4.2。

### 2.3 `archery_prod` 现有大表（巡检能看出差异的场景）

| 表 | 行数(估) | 大小 |
|---|---|---|
| `django_q_task` | ~15420 | 119.6 MB |
| `query_log` | ~67664 | 60.6 MB |
| `waybill_union_carrier_dba_bug1` | ~118932 | 18.5 MB |
| `audit_log` | ~9564 | 10.5 MB |

### 2.4 外网可达性（**这里有两个坑，见 §8**）

| 目标 | 实测 | 说明 |
|---|---|---|
| `api.github.com` | ✅ 通（慢） | 查 tag / repo 元信息靠它 |
| `codeload.github.com` | ✅ 通 | **tarball 下载走这里** |
| `raw.githubusercontent.com` | ❌ **不通**（20 秒 0 字节）| 不能用它拉 README / requirements.txt |
| `pypi.org` | ⚠️ **极慢**（simple index 47MB，20 秒只下 12MB）| **必须换国内镜像 + 放宽超时** |
| GitHub 默认分支 | **`main`**（不是 master）| `master` 的 tarball 地址 → **404** |
| 最新 tag | **`v26.10.27.1`** | 规划里写的 v26.10.22.2 已不是最新 |

---

## 3. 步骤 0.1 · 装 RaccoonX

### 3.1 拿代码

```bash
# 方式 A（推荐）：tarball —— git 1.8.3.1 太老，clone 可能 TLS 握手失败
cd /opt
curl -fSL --connect-timeout 20 --max-time 600 \
  -o /tmp/raccoonx.tar.gz \
  https://codeload.github.com/fiyo/DBCheck/tar.gz/refs/tags/v26.10.27.1
tar -xzf /tmp/raccoonx.tar.gz -C /opt
ls -d /opt/DBCheck*          # ⚠️ 坑 11：目录名去掉 tag 的 v 前缀 → /opt/DBCheck-26.10.27.1
mv /opt/DBCheck-26.10.27.1 /opt/raccoonx
ls /opt/raccoonx | head -20

# 方式 B（备选）：git clone
git clone --depth 1 --branch v26.10.27.1 https://github.com/fiyo/DBCheck.git /opt/raccoonx
```

> **不要用 `master`**，默认分支是 `main`，`master` 的 tarball 直接 404。
>
> **实测（2026-10-29）**：tarball **151 MB**，解包后 `/opt/raccoonx` 占 **173 MB**（`drivers/` 目录含大量 JDBC jar）。
> **坑 11**：tag 是 `v26.10.27.1`，但 GitHub tarball 解压出来的目录名是 `DBCheck-26.10.27.1`（**去掉 v 前缀**）——
> 直接按 `mv /opt/DBCheck-v26.10.27.1` 会报 `mv: cannot stat`。**先 `ls -d /opt/DBCheck*` 确认真实名字再 mv。**

### 3.2 建独立 venv（**不要污染 Archery 的 venv**）

```bash
/usr/local/bin/python3.11 -m venv /opt/raccoonx/venv
/opt/raccoonx/venv/bin/python -m pip install -U pip setuptools wheel \
  -i https://mirrors.aliyun.com/pypi/simple/ --trusted-host mirrors.aliyun.com
```

> **实测（2026-10-29）**：Python **3.11.6**、pip 升到 **26.2.2**，全程约 1 分钟。
> 134 dev 的 `python3.11` 在 `/usr/local/bin/python3.11`。
> ⚠️ **110 prod 情况相反**：那边 `python3` 就是 3.9.10（Archery 的依赖链起点），
> 新装 Python 必须用**带小版本号的目标路径** `/usr/local/bin/python3.11`，
> **绝对不能改 `python3` 软链**，否则 Archery 下次重启即失败。

### 3.3 装依赖（**必须换镜像，否则会卡死**）

```bash
cd /opt/raccoonx
# 国内镜像 + 放宽超时（实测 pypi 官方源极慢）
/opt/raccoonx/venv/bin/pip install -r deploy/requirements-docker.txt \
  -i https://mirrors.aliyun.com/pypi/simple/ \
  --trusted-host mirrors.aliyun.com \
  --timeout 120 --retries 5

# pandas 被 docker 版剔除（"not used at runtime"），但完整版有 → 补装
/opt/raccoonx/venv/bin/pip install "pandas>=1.3.0" \
  -i https://mirrors.aliyun.com/pypi/simple/ \
  --trusted-host mirrors.aliyun.com --timeout 120 --retries 5
```

**判定**：`pip install` 返回 0，且下面能 import：
```bash
/opt/raccoonx/venv/bin/python -c "import flask, pymysql; print('deps OK')"
```

> ⚠️ **坑 12：`requirements.txt` 在 `deploy/` 下，仓库根没有。**
> 本 runbook 早先写的 `pip install -r requirements.txt` 会找不到文件。
>
> ⚠️ **坑 13：完整版 requirements 里有装不上的驱动** ——
> `dmpython`（需 DM8 客户端库）、`gbase8sdb`（需 GBase SDK）、`yasdb`（本地 wheel 文件）。
> 走 `deploy/requirements-docker.txt`（上游 Docker 构建用的精简版）。
> **只巡检 MySQL 时，连 JDBC/ODBC 系列都可以不要** ——
> 省的不只是安装时间，还有常驻 JVM 的 **250~400 MB 内存**。
>
> ⚠️ **requirements.txt 拉不到时的退路**：`raw.githubusercontent.com` 不通（§2.4）。
> 用 api.github.com 的 contents 接口拿 base64 再解：
> ```bash
> curl -sS -m 60 https://api.github.com/repos/fiyo/DBCheck/contents/deploy/requirements-docker.txt \
>   | python3 -c "import sys,json,base64;print(base64.b64decode(json.load(sys.stdin)['content']).decode())" \
>   > /opt/raccoonx/deploy/requirements-docker.txt
> ```

### 3.4 首次启动（前台跑，先看它到底要什么）

```bash
cd /opt/raccoonx
# 首次启动大概率要交互建管理员账号，AI 相关全部选 No
/opt/raccoonx/venv/bin/python web_ui.py 2>&1 | tee /tmp/raccoonx_first_boot.log
```

**判定**：
- 端口 5003 起来 → `ss -lntp | grep :5003`
- 健康检查 → `curl -sS -m 10 http://127.0.0.1:5003/api/v1/health`
- 默认账号 `admin/admin123`（**首次登录后立刻改密码**）

### 3.5 装 systemd 服务（开机自启 + 崩溃自拉起）

```bash
cat > /etc/systemd/system/raccoonx.service <<'EOF'
[Unit]
Description=RaccoonX (DBCheck) Database Inspection Tool
After=network.target

[Service]
Type=simple
User=archery
Group=archery
WorkingDirectory=/opt/raccoonx
ExecStart=/opt/raccoonx/venv/bin/python /opt/raccoonx/web_ui.py
Environment="PYTHONUNBUFFERED=1"
Environment="PYTHONIOENCODING=utf-8"
Restart=always
RestartSec=5
StandardOutput=append:/var/log/raccoonx.log
StandardError=append:/var/log/raccoonx.log

[Install]
WantedBy=multi-user.target
EOF

mkdir -p /var/log
chown -R archery:archery /opt/raccoonx
touch /var/log/raccoonx.log && chown archery:archery /var/log/raccoonx.log

systemctl daemon-reload
systemctl enable raccoonx
systemctl start raccoonx
sleep 5
systemctl is-active raccoonx && echo "SERVICE OK"
systemctl status raccoonx --no-pager -l | head -20
```

**判定**：`systemctl is-active raccoonx` = `active`，且 5003 端口在监听。

> 先用**前台跑通**再装 systemd（§3.4 → §3.5 的顺序别颠倒）。
> 免得 systemd 因为路径/权限问题反复重启，日志里又看不明白。

---

## 4. 步骤 0.2 · 配数据源

### 4.1 取实例密码（**不落盘、不进 git**）

在 134 dev 上：

```bash
cd /opt/archery/prod
PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell -c "
from sql.models import Instance
from common.utils.aes_decryptor import AesDecryptor
i = Instance.objects.get(id=1)
print('host=%s port=%s user=%s' % (i.host, i.port, i.user))
print('password=%s' % AesDecryptor(i.password).decrypt())
"
```

> 打印出来的密码**只在当前终端用**，不要写进任何文件、不要贴进任何文档。
> 如果 Archery 里存的是明文（没加密），跳过 `AesDecryptor` 直接打印 `i.password`。

### 4.2 在 RaccoonX Web UI 里加数据源

- 地址 `http://172.20.2.134:5003`（**只在本机 / 内网访问，不要对公网暴露**）
- 登录 `admin/admin123` → **立刻改密码**
- 新建数据源：`db_type=mysql`，host/port/user/password 按 §4.1 填
- **AI 相关开关全部关掉**（8/19 数据出境教训：不给云端 LLM / 云知识库配任何 API Key）

**判定**：UI 里点"测试连接"通过。

### 4.3 ⚠️ 必须新建一个**独立的探测库**，不要直接巡检 `archery_prod`

`archery_prod` 是 Archery 自己的库，里面有 `django_q_task` 等系统表；
巡检规则可能对它们有噪音告警，而且**巡检本身是只读的**但没必要让生产元库参与实验。

```bash
mysql -h 127.0.0.1 -u dbops -p -e "
CREATE DATABASE IF NOT EXISTS raccoonx_probe DEFAULT CHARSET utf8mb4;
SHOW DATABASES LIKE 'raccoonx_probe';
"
```

---

## 5. 步骤 0.3 · 跑一次全库巡检

### 5.1 造一张"缺索引"的测试表（50 万行，复刻 8/19 场景）

```bash
mysql -h 127.0.0.1 -u dbops -p raccoonx_probe <<'SQL'
SET SESSION cte_max_recursion_depth = 1000000;
DROP TABLE IF EXISTS big_scan;
CREATE TABLE big_scan (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  create_time DATETIME NOT NULL,
  biz_type VARCHAR(32) NOT NULL,
  payload VARCHAR(200) NOT NULL,
  PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
-- 关键: create_time 上**故意不建索引**, 复刻 8/19 的全表扫描场景
INSERT INTO big_scan (create_time, biz_type, payload)
SELECT NOW() - INTERVAL (n % 365) DAY,
       ELT(1 + (n % 5), 'a','b','c','d','e'),
       REPEAT('x', 100)
FROM (
  WITH RECURSIVE seq AS (
    SELECT 1 AS n UNION ALL SELECT n + 1 FROM seq WHERE n < 500000
  ) SELECT n FROM seq
) t;
SQL

# 核对: 50 万行 + create_time 无索引
mysql -h 127.0.0.1 -u dbops -p raccoonx_probe -e "
SELECT COUNT(*) AS rows_total FROM big_scan;
SHOW INDEX FROM big_scan;   -- 期望: 只有 PRIMARY
"
```

### 5.2 造一条会全表扫描的 SQL（8/19 原始痛点的复刻）

```sql
-- 放在本地文件里备查, 不要往生产库跑
SELECT id, biz_type, payload
FROM raccoonx_probe.big_scan
WHERE create_time >= '2026-01-01 00:00:00';
```

**在 134 dev 上实测这条 SQL 确实是全表扫描**（存档用）：

```bash
mysql -h 127.0.0.1 -u dbops -p raccoonx_probe -e "
EXPLAIN SELECT id, biz_type, payload FROM big_scan
WHERE create_time >= '2026-01-01 00:00:00'\G"
```

**判定**：`type=ALL` + `key=NULL` = 全表扫描成立。

### 5.3 跑巡检

- Web UI 里对 `raccoonx_probe` 跑一次巡检，**AI 模式保持关闭**
- 等它出 **Word 报告**

**判定**：拿到 Word 报告文件。

### 5.4 ⭐ 同步实测资源占用（**2026-10-29 新增，与生死线同等重要**）

110 prod 已拍板**同机部署但不做内存腾挪**（available 仅 896 MB），
**同机能否成立由本阶段的实测值决定，不由估算决定**。所以跑巡检时必须同步采三组 RSS：

```bash
# 另开一个终端，在跑巡检期间执行
# ① 空载常驻（巡检前）
ps -o pid,rss,args -C python | grep raccoonx
# 或按 systemd unit 精确取
systemctl show raccoonx -p MainPID
ps -o rss= -p $(systemctl show raccoonx -p MainPID --value) | awk '{printf "RSS = %.1f MB\n", $1/1024}'

# ② 巡检进行中的峰值（每 2 秒采一次，写文件，跑完再算峰值）
for i in $(seq 1 300); do
  T=$(date +%H:%M:%S)
  R=$(ps -o rss= -p $(systemctl show raccoonx -p MainPID --value) 2>/dev/null | tr -d ' ')
  [ -n "$R" ] && echo "$T $R" >> /tmp/rx_rss.log
  sleep 2
done

# ③ 巡检结束后回落值 + 磁盘
ps -o rss= -p $(systemctl show raccoonx -p MainPID --value) | awk '{printf "RSS_after = %.1f MB\n", $1/1024}'
du -sh /opt/raccoonx /opt/raccoonx/data
awk '{if($2>m)m=$2}END{printf "peak = %.1f MB\n", m/1024}' /tmp/rx_rss.log
```

**判定表**（回填到决策 changelog §2.1）：

| 实测空载常驻 | 实测峰值 | 110 prod 同机判定 |
|---|---|---|
| < 400 MB | < 896 MB | ✅ **同机可行** |
| 400~700 MB | < 896 MB | ⚠️ **临界**，需评估是否给 RaccoonX 单独划一段内存 |
| 700~900 MB | — | ❌ **同机不可行** → 回到双机拓扑 |
| > 900 MB | — | ❌ **同机绝对不可行** → 必须分机 |

> **注意**：110 prod 的 available 是 **896 MB**，而上表用的是**峰值**口径 ——
> 巡检高峰一旦把系统推进 swap（现网 swap 已用 4.78 GB），会拖慢 Archery 的 9123 工单入口和 MySQL。
> **峰值比常驻值更重要。**

---

## 6. 步骤 0.4 · 生死线验证（**决定这个项目做不做**）

### 6.1 查报告里有没有"索引"类结论

```bash
# Word 是 docx(zip)，先转纯文本再搜
cd /tmp && rm -rf rx_report && mkdir rx_report && cd rx_report
cp <报告.docx> ./r.docx && unzip -o -q r.docx
python3 - <<'PY'
import re
xml = open('word/document.xml', encoding='utf-8').read()
text = re.sub(r'<[^>]+>', '', xml)
open('/tmp/rx_report/report.txt','w',encoding='utf-8').write(text)
hits = [l for l in text.splitlines() if re.search(r'索引|index|INDEX|Index', l)]
print('\n'.join(hits[:60]) or 'NO INDEX-RELATED LINES FOUND')
PY
```

### 6.2 判定（对照 §1 矩阵）

| 看到什么 | 结论 |
|---|---|
| 报告点名 `big_scan.create_time` / `big_scan` 缺索引，且给了建索引 DDL | **结局 B** —— 完美，继续 |
| 报告只说"表 big_scan 索引数量为 1，未建索引字段: create_time / biz_type"这类**表级**结论 | **结局 A** —— 项目成立，由 Archery 侧补 DDL 生成 |
| 报告里**完全没有**索引相关字样 | **结局 C 或 D** —— **停下来**，按 §1 处置，不要硬上 Phase 1 |

### 6.3 额外必查：巡检 API 能不能直接吃一条 SQL

这条决定结局是 A 还是 B —— 如果 RaccoonX 的 API 能接受"传一条 SQL 进去让它分析"，
那就直接复刻 8/19 的用法，价值最高。

```bash
# 探测: 给 inspect 的 payload 里加 sql 字段试试（报错也算信息）
curl -sS -m 60 -X POST http://127.0.0.1:5003/api/v1/inspect \
  -H "X-API-Key: $KEY" -H "Content-Type: application/json" \
  -d '{
    "db_type":"mysql","host":"127.0.0.1","port":3306,
    "user":"dbops","password":"<§4.1 取到的>",
    "db_name":"raccoonx_probe",
    "sql":"SELECT id,biz_type,payload FROM big_scan WHERE create_time >= '"'"'2026-01-01'"'"'"
  }' | head -60
```

**判定**：返回里有 `sql` 相关字段/告警 → 支持；报"unknown field" → 不支持（属结局 A）。

### 6.4 顺带查"附录 A 待确认清单"

在 Web UI 的巡检规则/章节列表里过一遍，标记哪些规则跟索引沾边（"表索引"、"字段索引"、
"冗余索引"、"索引缺失"之类），截图存档。**这决定了 Phase 1 详情页怎么分类展示 finding。**

---

## 7. 步骤 0.5 · 实测 4 个 API 端点（抄下真实契约）

用仓库里现成的探测脚本：

```bash
# 传 API Key 和 host
bash scripts/raccoonx_api_probe.sh <api_key> <raccoonx_host:port>
```

脚本会把 4 个端点的**原始响应**落到 `/tmp/raccoonx_api_probe/` 下，每个端点一个 `.json`。

**判定**：

| 端点 | 要抄下来的东西 |
|---|---|
| `GET /api/v1/health` | 健康检查的返回结构 |
| `POST /api/v1/inspect` | **触发巡检的完整 payload**（含 `mode:async` 时的返回 `task_id` 字段名）|
| `GET /api/v1/inspect/{task_id}` | **任务结果结构** —— 尤其 finding 条目的字段名（severity / category / title / description / 修复 SQL 的**真实字段名**）|
| `GET /api/v1/inspects` | 列表返回结构 |

> ⚠️ **这一步会填掉规划里的 3 个假设**：
> ① `datasource_id` vs 直连凭据 ② `health_score` 是否存在 ③ `db_name` 字段到底叫什么。
> **实测到的结构一律覆盖 README 和 8/21 设计稿里的说法。**

---

## 8. 步骤 0.6 · 三个待确认结论

| # | 问题 | 怎么看 | 影响 |
|---|---|---|---|
| 1 | **健康分存在吗？** | 看 `GET /api/v1/inspect/{id}` 返回里有没有 0-100 的分数字段 | 没有 → Archery 侧自算（`services/health_score.py`，severity 加权：high×10 + medium×3 + low×1 后归一化），口径写进 changelog |
| 2 | **巡检怎么指定库？** | 看触发 payload 里有没有 `db_name` / `database` / `schema` | 设计稿的"库选择"下拉框依赖它 |
| 3 | **API Key 怎么拿/怎么配？** | RaccoonX Web UI 里有 API Key 管理页吗？还是只能从配置文件读 | 决定 Archery 侧用 `SysConfig()` 存什么 |

**产出**：把这三条 + §7 的 4 个端点契约，写进
`docs/designs/2026-10-28_raccoonx-api-probe.md`（新建文件，用 §9 的模板）。

---

## 9. 产出文档模板（`docs/designs/2026-10-28_raccoonx-api-probe.md`）

```markdown
# RaccoonX API 契约实测（Phase 0 产出）

- **实测日期**：____
- **实测机器**：134 dev · RaccoonX v____ · MySQL 8.0.22
- **结论**：**做 / 不做**（对应 §1 矩阵的结局 ____）

## 1. 四个端点的真实契约
（贴 /tmp/raccoonx_api_probe/ 下的原始 json，每个端点一节）

## 2. 三个待确认结论
| 问题 | 结论 | 对 Phase 1 的影响 |
|---|---|---|
| 健康分存在吗 | | |
| 怎么指定库 | | |
| API Key 怎么配 | | |

## 3. 生死线验证结果
- 造的表：raccoonx_probe.big_scan（50 万行，create_time 无索引）
- 巡检报告里跟索引有关的原文：____
- 能不能对具体 SQL 给加索引建议：____
- **结局判定**：A / B / C / D → ____

## 4. 对 8/21 设计稿的修正
（逐条列"设计稿写的 vs 实测的"）

## 5. 给 Phase 1 的结论
（能开工 / 要改设计 / 不做）
```

---

## 10. 回滚（完全可逆）

**整个 Phase 0 对 Archery 零改动**，回滚就是把 RaccoonX 删干净：

```bash
systemctl stop raccoonx && systemctl disable raccoonx
rm -f /etc/systemd/system/raccoonx.service && systemctl daemon-reload
rm -rf /opt/raccoonx /tmp/raccoonx.tar.gz /tmp/raccoonx_api_probe /tmp/rx_report
# 探测库（确认没有别的数据后再删）
mysql -h 127.0.0.1 -u dbops -p -e "DROP DATABASE IF EXISTS raccoonx_probe;"
```

**回滚后自检**：

```bash
systemctl is-active raccoonx 2>&1     # 期望: inactive / not found
ss -lntp | grep 5003                   # 期望: 无输出
ls /opt/raccoonx 2>&1                 # 期望: No such file or directory
mysql -h 127.0.0.1 -u dbops -p -e "SHOW DATABASES LIKE 'raccoonx_probe';"  # 期望: 空
```

> ⚠️ **删 `raccoonx_probe` 库前一定确认里面只有测试表**（本 runbook 只建了 `big_scan`）。
> 这条库是新建的、名字带 `raccoonx_probe` 前缀，不碰任何既有库。

---

## 11. 已知坑（都是实测踩出来的，不是抄来的）

| # | 坑 | 现象 | 解法 |
|---|---|---|---|
| 1 | **git 1.8.3.1 太老** | `git clone` 可能 TLS 握手失败 / 协议不识别 | 用 `codeload.github.com` 的 tarball |
| 2 | **默认分支是 `main` 不是 `master`** | `.../tar.gz/refs/heads/master` → **404** | 用 `refs/tags/v26.10.27.1` 或 `refs/heads/main` |
| 3 | **`raw.githubusercontent.com` 不通** | curl 20 秒 0 字节 | README / requirements.txt 走 api.github.com 的 contents 接口 |
| 4 | **pypi 极慢** | simple index 47MB，20 秒只下 12MB | 换 `mirrors.aliyun.com/pypi/simple/` + `--timeout 120 --retries 5` |
| 5 | **别污染 Archery 的 venv** | 依赖版本打架会把 Archery 搞挂 | 独立 venv `/opt/raccoonx/venv` |
| 6 | **别用 `archery_prod` 巡检** | 系统表产生噪音告警 | 新建 `raccoonx_probe` 独立库 |
| 7 | **AI 开关默认关** | 8/19 数据出境教训 | 不配任何云端 LLM / 云知识库 API Key |
| 8 | **Word 报告要转纯文本才好搜** | docx 是 zip，直接 grep 搜不到 | `unzip` + 去 XML 标签（§6.1 已给脚本）|
| 9 | **`cte_max_recursion_depth` 默认 1000** | 递归 CTE 灌 50 万行直接报错 | 灌数据前 `SET SESSION cte_max_recursion_depth = 1000000;` |
| 10 | **密码不落文件** | 本 runbook 进 git | 运行时从 Archery 的 `Instance` 记录解密取（§4.1），只进终端不进文件 |
| 11 | **GitHub tag tarball 的解压目录名去掉 `v` 前缀** | tag 是 `v26.10.27.1`，解出来是 `/opt/DBCheck-26.10.27.1`；按原文 `mv /opt/DBCheck-v26.10.27.1` 直接 `mv: cannot stat` | 解压后先 `ls -d /opt/DBCheck*` 确认真实名字再 mv |
| 12 | **`requirements.txt` 在 `deploy/` 下，仓库根没有** | `pip install -r requirements.txt` 找不到文件 | 用 `deploy/requirements-docker.txt` |
| 13 | **完整 requirements 里有装不上的驱动** | `dmpython`（需 DM8 客户端库）、`gbase8sdb`（需 GBase SDK）、`yasdb`（本地 wheel） | 走 docker 版清单；**只巡检 MySQL 时连 JDBC/ODBC 系列都可以不要** —— 省的不只是安装时间，还有常驻 JVM 的 250~400 MB |
| 14 | **134 dev 与 110 prod 的 Python 布局相反** | 134 dev 的 `python3.11` 已在 `/usr/local/bin/`；110 prod 的 `python3` 就是 **3.9.10**（Archery 依赖链起点）| 134 dev 直接用现成的；**110 prod 必须新编译且装成 `/usr/local/bin/python3.11`，绝对不能改 `python3` 软链** |

---

## 12. 附录 A · 待确认清单（Phase 0 里顺手查）

| # | 待查 | 在哪查 | 影响 Phase 1 的什么 |
|---|---|---|---|
| 1 | 巡检规则里**跟索引沾边的**有哪些（表索引/字段索引/冗余索引/索引缺失）| Web UI 规则列表 | 详情页 finding 分类 |
| 2 | 巡检 API **能不能传一条 SQL** 进去分析 | §6.3 | 结局 A 还是 B |
| 3 | finding 的 **severity 有哪几档**、字段名叫什么 | §7 的 inspect 响应 | 健康分算法权重 |
| 4 | 巡检**耗时**（50 万行的库要跑多久）| §5.3 计时 | qcluster 轮询间隔 + 超时兜底阈值 |
| 5 | 报告里的**修复 SQL** 是不是真的可执行（还是只有文字描述）| §6.1 报告原文 | "复制 SQL"交互到底复制的是 SQL 还是描述 |
| 6 | 一次巡检**能不能覆盖多个库** | §7 触发 payload | "一键巡检"是单库还是批量 |

---

## 13. 关联

- 实施规划：[2026-10-28-raccoonx-integration-plan.md](./2026-10-28-raccoonx-integration-plan.md)
- 详细设计稿：[2026-08-21_raccoonx-integration-design.md](../designs/2026-08-21_raccoonx-integration-design.md)
- 8/19 业务痛点原文：[2026-08-19_110prod-soar-install.md](../changelogs/2026-08-19_110prod-soar-install.md)
- RaccoonX：<http://dbcheck.top/> · <https://github.com/fiyo/DBCheck>
