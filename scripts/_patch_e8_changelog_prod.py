# -*- coding: utf-8 -*-
"""E8 changelog 回填 —— 二进制精确替换 + 命中数断言。

改的是 docs/changelogs/2026-11-23_ddl-sync-detail-reason-and-table.md (LF 行尾)。
回填内容:
  1. §5.4 补「同一个坑踩了两次」+ 单测改名
  2. 新增 §5.5 —— `set -o pipefail` + `grep -q` = 假阴性 (SIGPIPE)
  3. 原 §5.5 全仓回归 → §5.6, 并修正 §5.3 里的交叉引用
  4. 新增 §6 —— 110 prod 上线记录 (含 22/22 复验 + 真实 HTTP 12/12)
  5. 原 §6 关联文件 → §7, 并补本轮新脚本
"""
import io
import sys

F = "docs/changelogs/2026-11-23_ddl-sync-detail-reason-and-table.md"

data = open(F, "rb").read()
orig_len = len(data)


def sub(old, new, cnt=1):
    """bytes 精确替换, 命中数必须等于 cnt。"""
    global data
    o = old.encode("utf-8")
    n = new.encode("utf-8")
    got = data.count(o)
    if got != cnt:
        raise SystemExit("命中数不对: 期望 %d 实际 %d\n--- old ---\n%s" % (cnt, got, old[:300]))
    data = data.replace(o, n)


# ---------- 1. §5.4 尾部 ----------
sub(
    "修法：注释改写成不含该字面量；并补一条单测\n"
    "`test_template_has_no_wf_none_literal` 锁住 —— **HTML 注释不是隐形的**，\n"
    "写注释时别把断言要查的字符串原样写进去。\n",
    "修法：注释改写成不含该字面量；并补一条单测\n"
    "`test_template_has_no_assertion_literal` 锁住 —— **HTML 注释不是隐形的**，\n"
    "写注释时别把断言要查的字符串原样写进去。\n"
    "\n"
    "**同一个坑当天踩了两次**：修 D2 时注释里写了 `wf#None`，\n"
    "修 D4 时又写了 `(未识别)` —— 第二次让 110 prod 的真实 HTTP 复验**又报一次假阴性**。\n"
    "⇒ 单测从「只查 `wf#None`」扩成「**所有断言要查的字面量都查一遍**」，\n"
    "模板里只要出现断言要查的串就报错。\n",
)

# ---------- 2/3. 新增 §5.5 (SIGPIPE), 原 §5.5 → §5.6 ----------
sub(
    "### 5.5 全仓回归（134 dev）\n",
    "### 5.5 实战踩坑 —— `set -o pipefail` + `grep -q` = **假阴性**\n"
    "\n"
    "写远端 HTTP 断言脚本时用了这个形状：\n"
    "\n"
    "```bash\n"
    "set -uo pipefail\n"
    "printf '%s' \"$BODY\" | grep -qF \"$needle\"\n"
    "```\n"
    "\n"
    "**这行永远判「没找到」**：\n"
    "\n"
    "- `grep -q` 找到第一个匹配就**立刻退出** → 上游 `printf` 收到 **SIGPIPE (141)**\n"
    "- `pipefail` 下 pipeline 的退出码取最右边的非零，于是变成 **141** 而不是 grep 的 0\n"
    "- 「页面里有没有 X」的断言**恒为「没有」**\n"
    "\n"
    "现场表现：本机 locale = `en_US.UTF-8`、页面完全正常，\n"
    "但 6 个「应当出现」的断言全判 MISS。\n"
    "（同一次排查还叠加了「文件名用中文 + `wc -c` 读字节数」两个干扰项，\n"
    "最后靠 `grep -o` 把命中上下文逐个打出来才定位到 —— **先看命中的上下文，再看计数**。）\n"
    "\n"
    "修法：`curl` 已经把 body 落到文件了，**直接 grep 文件**，不用管道：\n"
    "\n"
    "```bash\n"
    "grep -qF \"$needle\" \"$BODY_FILE\"      # ✅\n"
    "```\n"
    "\n"
    "⇒ 断言脚本里凡是「查文件内容」，一律用**文件直查**，不要 `printf | grep`。\n"
    "（另：`grep -cF` 计数时要用 `|| echo 0` 兜住「无匹配返回 1」的退出码。）\n"
    "\n"
    "### 5.6 全仓回归（134 dev）\n",
)

# §5.3 里的交叉引用
sub("- **全仓**：见 §5.5\n", "- **全仓**：见 §5.6\n")

# ---------- 4/5. 新增 §6 上线记录, 原 §6 关联文件 → §7 ----------
prod_record = """## 6. 110 prod 上线记录（2026-11-23）

| 项 | 内容 |
|---|---|
| 授权 | 产品负责人当轮明确点头「推 110 prod 并复验」 |
| 改动文件 | `sql/templates/detail.html` / `sql/views.py` / `sql/extensions/ddl_sync/services/sync_trigger.py`（**3 个**） |
| 数据库迁移 | 无（本次不改 model） |
| 备份锚点 | `_bak_doris_sync_e8_20261123/sql/`（上线前原文件，md5 == 上线前基线） |
| 权限 | `archery:archery` 664（与现网原有保持一致） |
| 服务重启 | `archery-v114-gunicorn` + `archery-v114-qcluster` **两个都重启** → 均 active |
| 回滚方式 | 从 `_bak_doris_sync_e8_20261123/` 覆盖回 3 个文件 → 重启两个服务 |

### 6.1 文件 md5 前后对照

| 文件 | 上线前 | 上线后 | == 仓库 |
|---|---|---|---|
| `sql/views.py` | `fee7762c0669…` | `bed52fc0e637…` | ✅ |
| `sql/templates/detail.html` | `88690862d54d…` | `89816972de7f…` | ✅ |
| `sync_trigger.py` | `15394ecbab58…` | `dad44b10fb88…` | ✅ |

> 上线前 3 个文件的 md5 与现网**逐个一致** ⇒ 整 file 覆盖安全（不是部分覆盖）。
> 上线后现网 3 个文件 md5 与仓库**逐个一致**（2026-11-23 收尾时复核）。

### 6.2 上线后复验（22/22）

对照**上线前落盘的基线** `/tmp/_e8_baseline.json`（不是现读现比）：

| 断言 | 结果 |
|---|---|
| 文件 md5 已变化（3 个文件逐个） | ✅ |
| DB 计数：库对 21 / Doris 库对 2 / 清单 1666 / history 54 / 审计日志 13 / 镜像工单 34 / 工单 5106 / Doris 镜像工单 0 | ✅ 全部逐项相等 |
| **逐库对明细**（名 / 白 / 黑 / history，21 个库对逐项） | ✅ 全部相等 |
| 渲染层 9 项（D1~D4 + 新文案 + 真实表名 + 旧文案消失） | ✅ 全过 |

> 复验脚本 `scripts/_doris_p2_e8_prod_verify.py` **全程只读**：只做 SELECT + 渲染页面 + 调纯函数，不写库。
> 收尾时**再次重跑**，仍是 22/22。

### 6.3 真实 HTTP（打运行中的 gunicorn，12/12）

不是 Django test client，是**真的打** `http://127.0.0.1:9123/detail/5113/`：

| 断言 | 结果 |
|---|---|
| HTTP 状态 / 页面字节数 | ✅ 200 / 102065 字节 |
| 新文案「条同步判定」「条已生成镜像工单」 | ✅ |
| 显示「未生成镜像工单」(D2) | ✅ |
| 显示真实跳过原因 (D1) | ✅ |
| 显示真实表名 accesscard_cardaccount / accesscard_obuinfo (D4) | ✅ |
| 整页不再出现 `wf#None` (D2) | ✅ 0 次 |
| 旧文案「共触发」已消失 (D3) | ✅ 0 次 |
| 不再显示「(未识别)」(D4) | ✅ 0 次 |
| 抽查 /detail/5104/ /5103/ /5102/ 未被改坏 | ✅ 三个都 HTTP 200 |

> 验证脚本 `scripts/_e8_http_final.py`：**不往 110 prod 传任何文件**，
> 远端命令整条内联（curl 落 /tmp 临时文件 → grep 文件直查 → 用完即删）。

### 6.4 服务健康

| 检查 | 结果 |
|---|---|
| `systemctl is-active` gunicorn / qcluster | ✅ active / active |
| gunicorn 启动时刻 vs 模板文件落地时刻 | ✅ 11:27:16 > 11:27:13（**重启在文件落地之后**，运行中的进程服务的就是新版模板） |
| 现网 3 个文件 md5 vs 仓库 | ✅ 逐个一致 |

### 6.5 清理

110 prod `/tmp` 下本轮的临时脚本与 session cookie 已删除（只删自己产生的非数据残留）；
回滚锚点目录 `_bak_doris_sync_e8_20261123/` **保留**。

## 7. 关联文件
"""

sub("## 6. 关联文件\n", prod_record)

# 关联文件列表补本轮新脚本
sub(
    "- `scripts/_patch_e8_detail.py` —— 补丁脚本（二进制精确替换 + 命中数断言 + 编译校验）\n",
    "- `scripts/_patch_e8_detail.py` —— 补丁脚本（二进制精确替换 + 命中数断言 + 编译校验）\n"
    "- `scripts/_doris_p2_e8_prod_verify.py` —— 110 prod 只读复验（22/22，对照上线前基线）\n"
    "- `scripts/_e8_http_final.py` —— 110 prod 真实 HTTP 验证（12/12，远端命令内联不传文件）\n"
    "- `scripts/_e8_changelog_bytes.py` —— changelog 行字节级排查脚本（Edit 匹配失败时用）\n",
)

open(F, "wb").write(data)
print("OK  %d -> %d bytes (+%d)" % (orig_len, len(data), len(data) - orig_len))
