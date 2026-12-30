# 慢查采集 —— 真跑后计数解析失效（指纹/事件显示 0）

> **日期**：2026-12-30
> **发现于**：110 prod 第一次真跑采集（任务 #1，13:50:22 提交 / 14:10:57 完成）
> **现象**：任务 `status=success`，但页面上的「指纹」「事件」两列都是 **0**
> **归属**：`sql/extensions/slowquery_analyzer/services/collect.py`（`parse_analyze_output`）
> **关联**：`docs/changelogs/2026-12-30_slowquery-collect-now.md`、
> `docs/changelogs/2026-12-30_slowquery-collect-now-deploy-110prod.md`

---

## 1. 结论先说

**采集本身是成功的，数据也是对的。** 坏的只有「计数解析」这一环。

| 项 | 采集前 | 采集后 | 判定 |
|---|---|---|---|
| `mysql_slow_query_review_history` 行数 | 37,193 | **38,634** | +1,441 行 |
| `mysql_slow_query_review_history` distinct 指纹 | 5,362 | **5,420** | +58 个新指纹 |
| `mysql_slow_query_review` 行数 | 9,836 | **9,892** | +56 |
| 本次窗口落库指纹（`ts_min >= 今天 01:00`） | — | **1,446** | 与 pt 自己报的 `1.44k unique` **完全对上** |
| 已处理清单 `.analyzed_slowlogs.list` | 17 行 | **18 行** | 末尾新增本次归档 |
| 活动慢日志 `slow.log` | — | 持续增长（79 MB @14:15） | 慢日志开关**已恢复**，没静默失效 |
| 残留进程 | — | 无 | 干净 |

事件数也对得上：日志侧 **5,007,768** 条 ≈ pt 报的 `5.01M total`。

⇒ **pt-query-digest 3.5.2 写库是成功的，Archery 侧看到的是 0 —— 是解析坏了，不是采集坏了。**

---

## 2. 症状

任务 #1 终态：

```
status=success  files=1  fingerprints=0  events=0  skipped=8  failed_files=0  degraded=0
```

`files=1` / `skipped=8` 对（一条汇总行解析成功），但 `fingerprints=0` / `events=0` 错。

---

## 3. 根因

### 3.1 直接原因：远端脚本把一整行文本塞进了「指纹=」后面

205 上 `analyze_slowlog.sh` 第 318 行的实际输出：

```
[2026-12-30 14:10:57] INFO: 完成 slow-2026-12-30_135026.log  事件=5007768  指纹=# Overall: 5.01M total, 1.44k unique, 108.34 QPS, 2.89x concurrency ______  截断=0
```

`指纹=` 后面**不是数字**，是 pt-query-digest 报告的 `# Overall:` 整行。

而我们原来的解析是一条正则同时匹配事件与指纹：

```python
_FILE_RE = re.compile(
    r"完成\s+(?P<name>\S+)\s+事件=(?P<events>\d+)\s+指纹=(?P<fingerprints>\d+)\s+截断=(?P<truncated>\d+)"
)
```

⇒ **整条失配** ⇒ `events` 与 `fingerprints` 两个捕获组一起拿不到 ⇒ 双 0。

### 3.2 远端为什么坏：pt-query-digest 3.5.2 的紧凑计数格式

`analyze_slowlog.sh` 的两个解析函数：

```bash
parse_total() {
    awk '/^# Overall: /{ for(i=1;i<=NF;i++){ t=$i; gsub(/,/,"",t);
        if(t=="total"){ v=$(i-1); gsub(/,/,"",v);
            if (v ~ /k$/) { ... v*1000 }
            else if (v ~ /m$/) { ... v*1000000 }   # ← 只认小写 m
            else printf "%d", v;                   # ← "5.01M" 被截成 5
            exit } } }' "$1"
}
parse_unique() {
    grep -E '^# Overall: ' "$1" | head -1 | sed -E 's/.*, ([0-9]+) unique.*/\1/'
}
```

报告行是 `# Overall: 5.01M total, 1.44k unique, ...`：

- `parse_total`：`v="5.01M"`，`/m$/` 匹配不上（**是大写 M**）⇒ 落到 `printf "%d", "5.01M"` ⇒ **得到 5**（应为 5,010,000）；
- `parse_unique`：`sed` 要求 `([0-9]+) unique`（数字后直接跟空格），实际是 `1.44k unique` ⇒ **不匹配** ⇒ sed 原样输出整行 ⇒ `$unique` = 整行文本。

⇒ 两处都源于**没考虑 pt-query-digest 3.5.2 的 `M`/`k` 紧凑计数写法**。

### 3.3 连带后果（两个）

1. **对账 a 误报**：`counted=5` ⇒ `diff = 5007768 - 5 = 5,007,763` > 容差 ⇒ 打出
   `WARN: 对账不平 ... pt计入=5` 并**发了一条钉钉告警**「慢日志采集对账不平」
   ⇒ **每次采集都会误报警**（运维群已收到一条）。
2. **对账 b 整段没跑**：第 305 行 `[[ "$unique" -gt 0 && -n "$t0" ]]`，`$unique` 是文本 ⇒
   bash 报 `行305: [[: # Overall: ... 语法错误: 期待操作数` ⇒ 这一段直接异常中断
   ⇒ 「指纹落库数」的对账**没有真正执行**，「降级」判定因此不可信。

> 这两个问题都在 **205 上的运维脚本**里（不在本仓库），修法见 §6。

---

## 4. 修法（本仓库这一侧）

`services/collect.py::parse_analyze_output`：

1. **把「事件」与「指纹」拆成两条独立正则** —— 一个坏掉不再连累另一个
   （原来是一条正则同时匹配，坏一个就双双拿不到）；
2. **指纹值容错**：
   - 先试 `指纹=(\d+)`（远端修好后的正常形态）；
   - 拿不到就从坏值里反解 `([\d.]+)\s*([kKmM]?)\s*unique`，按 `k`→×1000、`M`→×1,000,000 换算
   —— 这样**即使远端脚本还没修**，页面也能显示正确的指纹数。

### 4.1 为什么值得在 Archery 侧也做容错

修远端脚本要动生产 DB 主机上的文件（另行授权、可能排不进维护窗口）；
而 Archery 侧的容错**立刻**能让计数显示正确 —— 坏值里带着 `1.44k unique`，足以还原出 1,440。

### 4.2 边界

- 解析不出 ⇒ 一律置 0，**不猜、不抛异常**（保持原有约定）；
- `skipped` / `files_analyzed` / `degraded` / `failed_files` 的解析**不变**（本来就对）。

---

## 5. 验证

- 新增单测覆盖：坏值形态、正常形态、多文件累加、无待分析文件、垃圾输出；
- 134 dev 跑 `tests/test_slowquery_collect.py` 全量；
- 用 **prod 任务 #1 的真实输出**做回归（把原始输出喂进解析函数，断言 events=5007768、fingerprints=1440）。

---

## 6. 遗留：远端脚本的修法（不在本仓库）

205 上 `/dbdata/scripts/analyze_slowlog.sh` 需要改两处：

```bash
# parse_total：单位大小写都要认，且先乘后取整
if (v ~ /[kK]$/) { sub(/[kK]$/,"",v); printf "%.0f", v*1000 }
else if (v ~ /[mM]$/) { sub(/[mM]$/,"",v); printf "%.0f", v*1000000 }
else printf "%.0f", v

# parse_unique：数字后可能带 k/M 后缀
sed -E 's/.*, ([0-9.]+)([kKmM]?) unique.*/\1 \2/'
# 之后按单位换算
```

改完还需要把「对账 b」那段（因 `$unique` 是文本而崩掉的）重新验证一遍。

**这一步要改生产 DB 主机上的运维脚本，需单独授权。**
