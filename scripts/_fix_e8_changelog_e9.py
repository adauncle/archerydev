# -*- coding: utf-8 -*-
"""E8 changelog 校准 —— §5.1 的用例名同步到 E9 之后的真实函数名。

(E9 把 3 个与新语义冲突的断言改了名, E8 的表格得跟上, 否则两份文档打架。)
"""
F = "docs/changelogs/2026-11-23_ddl-sync-detail-reason-and-table.md"
data = open(F, "rb").read()


def sub(old, new, cnt=1):
    global data
    o = old.encode("utf-8")
    n = new.encode("utf-8")
    got = data.count(o)
    if got != cnt:
        raise SystemExit("命中数不对: 期望 %d 实际 %d\n--- old ---\n%s" % (cnt, got, old[:300]))
    data = data.replace(o, n)


OLD = """| `test_template_branches_on_target_workflow` | ★ D2：必须按 target_workflow 有无分支 |
| `test_template_counts_mirror_workflows_separately` | ★ D3：文案区分两种计数 |
| `test_template_has_no_assertion_literal` | ★ 模板里不许留 `wf#None` / `(未识别)` 字面量（见 §5.4 踩坑） |
| `test_view_provides_mirror_count_and_table_fallback` | view 要给计数 + 做渲染前兜底 |
"""

NEW = """| `test_template_no_longer_branches_on_target_workflow` | ★ D2：模板不再按 target_workflow 分支（**E9 改**） |
| `test_template_counts_mirror_workflows_only` | ★ D3：文案是「共触发 N 个镜像工单」（**E9 改**） |
| `test_template_has_no_assertion_literal` | ★ 模板里不许留 `wf#None` / `(未识别)` 字面量（见 §5.4 踩坑） |
| `test_view_filters_mirror_workflows_and_falls_back_table_name` | view 要过滤 + 做渲染前兜底（**E9 改**） |

> **E9 修订说明（2026-11-23）**：上表里标「E9 改」的 3 个用例被改名并改了断言 ——
> E9 把跨库同步块改成**只展示真的生成了镜像工单的条目**，过滤在 view 层做，
> 模板里每行必有镜像工单 ⇒ D2 的「按 target_workflow 分支」和
> D3 的「区分两种计数」都不再成立（详见
> `docs/changelogs/2026-11-23_ddl-sync-detail-only-mirror-workflows.md` §6）。
> **E8 的 D1（渲染真实原因）/ D4（表名兜底）/ 同步判定零变化 三部分全部保留有效**。
"""

sub(OLD, NEW)
open(F, "wb").write(data)
print("OK  E8 changelog §5.1 已校准")
