# -*- coding: utf-8 -*-
"""E9 changelog —— 回填 §8 110 prod 上线记录 (原 §8 关联文件顺延为 §9)。"""
F = "docs/changelogs/2026-11-23_ddl-sync-detail-only-mirror-workflows.md"
data = open(F, "rb").read()


def sub(old, new, cnt=1):
    global data
    o = old.encode("utf-8")
    n = new.encode("utf-8")
    got = data.count(o)
    if got != cnt:
        raise SystemExit("命中数不对: 期望 %d 实际 %d\n--- old ---\n%s" % (cnt, got, old[:400]))
    data = data.replace(o, n)


PROD = """## 8. 110 prod 上线记录（2026-11-23）

| 项 | 内容 |
|---|---|
| 授权 | 产品负责人当轮明确点头「确认推 110 prod 并复验」 |
| 改动文件 | `sql/views.py` / `sql/templates/detail.html`（**2 个**） |
| 数据库迁移 | 无（本次不改 model） |
| 上线前 md5 | `views.py bed52fc0e637…` / `detail.html 89816972de7f…` |
| 上线后 md5 | `views.py 81340117e79e…` / `detail.html edbaab88b90c…`（== 仓库一致） |
| 备份锚点 | `_bak_doris_sync_e9_20261123/`（上线前原文件，md5 == 上线前基线） |
| 权限 | `archery:archery` 664（与现网原有保持一致） |
| 服务重启 | `archery-v114-gunicorn` + `archery-v114-qcluster` **两个都重启** → 均 active |
| 回滚方式 | 从 `_bak_doris_sync_e9_20261123/` 覆盖回 2 个文件 → 重启两个服务 |

### 8.1 上线后复验（20/20）

对照**上线前落盘的基线** `/tmp/_e9_baseline.json`（不是现读现比）：

| 断言 | 结果 |
|---|---|
| 文件 md5 已变化（2 个文件逐个） | ✅ |
| DB 计数：库对 21 / Doris 库对 2 / 清单 1666 / history 54 / 审计日志 13 / 镜像工单 34 / 工单 5106 / Doris 镜像工单 0 | ✅ 全部逐项相等 |
| **逐库对明细**（名 / 白 / 黑 / history，21 个库对逐项） | ✅ 全部相等 |
| E9: 一条镜像工单都没有的源工单 → **整块不出现**（wf#4789） | ✅ 上线前块在 → 上线后块不在 |
| E9: 混合工单 → 块出现 + 计数是镜像工单数 1（wf#4886） | ✅ |
| E9: failed 镜像工单 → 显示且徽标「异常」（wf#4966） | ✅ |
| E9: 多镜像工单 → 计数 4（wf#4821） | ✅ |
| E9: 4 个代表性工单整页不出现 `wf#None` / 「未生成镜像工单」/「(未识别)」 | ✅ 各 0 命中 |

> 复验脚本 `scripts/_doris_p2_e9_prod_verify.py` **全程只读**：只做 SELECT + 渲染页面。
> 代表性工单由脚本**自动挑**（按「全 skipped / 混合 / failed / 多镜像」四类特征），
> 不写死工单号。

### 8.2 真实 HTTP（打运行中的 gunicorn，12/12）

不是 Django test client，是**真的打** `http://127.0.0.1:9123/detail/<id>/`：

| 断言 | 结果 |
|---|---|
| wf#5113（4 条全 skipped）→ **整块不出现** | ✅ 0 命中（页面 98954 字节） |
| wf#4886 → 文案「共触发 **1** 个镜像工单」+ 镜像工单链接 `wf#4894` + 徽标「联动中」 | ✅（页面 105766 字节） |
| wf#4821 → 文案「共触发 **4** 个镜像工单」 | ✅（页面 104467 字节） |
| wf#5113 / wf#4886 整页不出现「未生成镜像工单」/ `wf#None` | ✅ 各 0 命中 |
| 抽查 /detail/5104/ 5103/ 5102/ 未被改坏 | ✅ 三个都 HTTP 200 |

> 验证脚本 `scripts/_e9_http_final.py`：**不往 110 prod 传任何文件**，
> 远端命令整条内联（curl 落 /tmp 临时文件 → grep 文件直查 → 用完即删）。

### 8.3 服务健康

| 检查 | 结果 |
|---|---|
| `systemctl is-active` gunicorn / qcluster | ✅ active / active |
| gunicorn 启动时刻 vs 文件落地时刻 | ✅ 13:45:32 > 13:45:21（**重启在文件落地之后**） |
| 重启后 gunicorn 日志 | ✅ 无 Traceback（唯一 3 条 ERROR 是重启时的 SIGTERM，属正常） |
| 现网 2 个文件 md5 vs 仓库 | ✅ 逐个一致 |

### 8.4 清理

110 prod `/tmp` 下本轮的 3 个临时脚本 + session cookie + 基线 JSON 已删除
（只删自己产生的非数据残留）；回滚锚点 `_bak_doris_sync_e9_20261123/` **保留**。

## 9. 关联文件
"""

sub("## 8. 关联文件\n", PROD)

# 关联文件列表补本轮新脚本
sub(
    "- `scripts/_doris_p2_e9_impact.py` —— 110 prod 只读影响面量化\n",
    "- `scripts/_doris_p2_e9_impact.py` —— 110 prod 只读影响面量化\n"
    "- `scripts/_doris_p2_e9_prod_verify.py` —— 110 prod 只读复验（20/20，对照上线前基线）\n"
    "- `scripts/_e9_http_final.py` —— 110 prod 真实 HTTP 验证（12/12，远端命令内联不传文件）\n"
    "- `scripts/_doris_p2_e9_drill.py` —— 134 dev 端到端真跑演练（30/30，5 个场景）\n"
    "- `scripts/_patch_e9_detail.py` —— 二进制精确替换补丁（命中数断言 + 行尾复核）\n",
)

open(F, "wb").write(data)
print("OK  E9 changelog §8 已回填")
