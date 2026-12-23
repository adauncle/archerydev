# 慢查分析 —— 剔除 soar 自身的 stdout 噪声（报告污染 + 假改写建议）

> 日期：2026-12-23
> 类型：缺陷修复（Phase 2 收尾，承接 `docs/changelogs/2026-12-22_slowquery-phase2-l3-online-explain.md`）
> 关联设计：`docs/designs/2026-12-22_slowquery-analysis-export-design.md` §3.7.4 / §3.7.5
> 验证环境：**134 dev**（唯一真跑场地）；**110 prod 零变更**

---

## 1. 症状

浏览器 E2E 真跑（134 dev，gunicorn 真实进程）出来的报告，第五段「执行计划」里
**混进了一行环境报错**：

```
## 五、执行计划

**EXPLAIN 原始输出：**

| id | select_type | table | ... |
|---|---|---|---|

open /opt/archery/bin/soar.log: permission denied     ← ★ 这行不该出现在报告里
###  Explain信息

| id | select\_type | ... | scalability | Extra |
|---|---|---|---|---|---|
| 1  | SIMPLE | *t\_order* | ... | ☠️ **O(n)** | Using where |
```

同时，落库的 4 条 `REWRITE.*` 建议，`rewrite_sql` 也都以同一行噪声开头：

```
rewrite_sql: "open /opt/archery/bin/soar.log: permission denied\nselect id, `status` from t_order where ..."
```

而且这 4 条建议**全是假的** —— `or2in` / `having` / `orderbynull` / `distinctstar`
对这条 SQL **本来就没有任何改写**（soar 原样返回了输入），
却因为噪声行的存在，「soar 有没有真的改写」这个判断被带偏 ⇒ 产出了 4 条无意义的建议。

> ★ 「假改写建议」这个症状有**两个独立成因**，本 changelog 只记其中一个：
> ① **噪声行**（本文件）；② **纯格式差异**（逗号空格 / 反引号没归一化）——
> 见 `docs/changelogs/2026-12-23_slowquery-rewrite-false-positive.md`。
> 两条都要修，只修一条，假建议只会从 4 条变成 3 条。

---

## 2. 根因

soar 启动时要打开自己的日志文件。134 dev 上：

```
-rw-rw----. 1 root root 989298 /opt/archery/bin/soar.log
drwxr-xr-x. 2 root root     66 /opt/archery/bin
```

而 gunicorn 是以 **`archery`** 用户跑的（`systemctl show archery-prod-gunicorn -p User`），
`archery` 对 `/opt/archery/bin/` **没有任何写权限** ⇒
**soar 打不开自己的日志文件**，于是：

| 流 | 内容 |
|---|---|
| **stdout** | `open /opt/archery/bin/soar.log: permission denied` ← **危险：混在结果里** |
| stderr | `logs.BeeLogger.SetLogger: open /opt/archery/bin/soar.log: permission denied` |

⇒ Phase 2 的三个 soar 调用点**全部**直接吃 stdout，于是噪声分别造成三种后果：

| 调用点 | 后果 |
|---|---|
| `explain_digest` | 解读文本前多一行 ⇒ **报告正文出现环境报错** |
| `run_rewrite_rules` | 「有没有真改写」的比较被噪声带偏 ⇒ **4 条假改写建议** |
| `dml2select` | 转出来的 SELECT 前缀着噪声 ⇒ **坏 SQL 被送进 EXPLAIN** ⇒ 写语句路线在生产上必然降级 |

### ★ 为什么之前没抓出来

**用 root 跑的探针复现不出来** —— root 能写 `/opt/archery/bin/soar.log`，soar 不报错。
本轮前面几轮端到端（20 条夹具 / HTTP 层 27 项）**都是通过 `manage.py shell` 以 root 跑的**
⇒ 全部「干净」，掩盖了这个只在使用应用用户时才出现的问题。

> 教训：**验证必须用与应用进程相同的用户跑**，否则生产路径上的问题复现不出来。

---

## 3. 修法

在 `online.py` 里做**单点收敛**：所有 soar 子进程的输出**统一**在 `_run()` 里过一道噪声过滤，
再交给上层解析。

```python
#: soar 输出里的环境噪声行（soar 打不开自己的日志文件时写的那两行）
NOISE_LINE_RE = re.compile(
    r"^(?:logs\.BeeLogger\.SetLogger:\s*)?"
    r"(?:open|read|write|stat|create)\s+\S+\s*:\s*"
    r"(?:permission denied|no such file or directory)$",
    re.I,
)


def strip_soar_noise(text):
    """剔除 soar 输出里的环境噪声行。

    :return: ``(干净文本, 噪声行列表)``
    """
```

改动点：

| 位置 | 改什么 |
|---|---|
| `online._run()` | stdout / stderr 各过一遍 `strip_soar_noise()`，返回值多带一个**噪声行列表** |
| `online.dml2select()` | 噪声剔除后再判空；噪声行随返回值带出 |
| `online.explain_digest()` | 同上；解读文本不再带噪声行 |
| `online.run_rewrite_rules()` | **比较前**就剔噪声 ⇒ 「没改写就不产出」重新成立 ⇒ 假建议自动消失 |
| `online.run_online()` | 三个调用点的噪声汇总进 `explain["soar_noise"]`（落库留痕，不进报告正文） |
| `engine.analyze()` | 把噪声写成一条**附录异常记录**，让 DBA 看得见环境问题（而不是无声吞掉） |

**匹配规则刻意收得很窄**：必须是「`open|read|write|stat|create` + 路径 + `: permission denied|no such file or directory`」
这一种形态才删。SQL 正文里出现 `open` / `write` 这类词不会被误伤
（判据要求整行以 `permission denied` 之类结尾）。

### 为什么不在宿主机上改权限

把 `/opt/archery/bin/soar.log` 改成应用用户可写，是**环境侧**的修法，
但 110 prod 上同样存在这个目录与用户（**同样要用户点头才能动**），
而且换台机器 / 换个用户又会复现 ⇒ **代码侧必须自己兜住**，宿主机修法只算锦上添花。

---

## 4. 验证（134 dev 真跑）

| 用例 | 结果 |
|---|---|
| 单测：`strip_soar_noise` 剔噪声 / 不误伤 SQL 正文 | ✅ |
| 单测：rewrite 输出带噪声 ⇒ **不再产出假建议** | ✅ |
| 单测：dml2select 输出带噪声 ⇒ 转出的 SELECT 干净 | ✅ |
| 单测：解读文本带噪声 ⇒ 报告正文无噪声行 | ✅ |
| 全量单测（Phase 1 + Phase 2） | ✅ 无回归 |
| 端到端（以 `archery` 用户跑，**不是 root**） | ✅ 报告正文无噪声行 |
| 浏览器 E2E（gunicorn 真实进程） | ✅ 第五段只有执行计划表格与解读 |

> ★ 端到端这次**特意用 `archery` 用户**跑（`su -s /bin/bash archery -c ...`），
> 因为 root 跑出来的结果是「假干净」。

---

## 5. 触碰的文件

| 文件 | 改动 |
|---|---|
| `sql/extensions/slowquery_analyzer/services/online.py` | 噪声过滤（`_run` / `dml2select` / `explain_digest` / `run_rewrite_rules` / `run_online`） |
| `sql/extensions/slowquery_analyzer/services/engine.py` | 噪声写进附录异常记录 |
| `tests/test_slowquery_l3.py` | 新增噪声相关用例 |

**不碰上游文件**。
