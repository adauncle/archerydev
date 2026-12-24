# -*- coding: utf-8 -*-
"""慢查分析 —— 报告渲染器（**纯函数、无 IO**）。

## CUSTOM-MODIFIED: 2026-12-22 新增 @ mavis
## 关联设计: docs/designs/2026-12-22_slowquery-analysis-export-design.md §3.7.9
## 关联变更: docs/changelogs/2026-12-22_slowquery-phase1-l1-l2-report.md

报告**不是把 soar 的 markdown 粘进来**，而是平台自己渲染 ——
要合并多个来源、排序、去重、标来源、标证据等级、带上真实指标数字。

## 三条硬规则

1. **「没问题」与「没查到问题」必须分开说**（设计稿 §3.7.9）：
   某个来源没覆盖 / 失败时，**不能**写"未发现问题"，必须写清楚
   「已完成的检查：…；未完成的检查：…（原因：…）」。
2. **报告里不出现 soar 的 ★ 评分** —— 实测 soar 给一条全表扫描的 SQL 打 100 分，
   放进报告会直接误导。
3. **P0 只接受 measured** —— inferred 的建议最高 P1，且单独归到"待确认项"。

本模块**不 import 任何 django 模块**，输入固定 → 输出固定 ⇒ 可做快照断言。
"""

import json

#: 每条 SQL 报告正文最多列出的建议条数（Phase 0.5 E12：实测最长拖到 23 条）
MAX_ITEMS = 5

LEVEL_RANK = {"P0": 0, "P1": 1, "P2": 2}

SOURCE_LABEL = {
    "metric_rule": "平台指标规则",
    "soar_static": "soar 静态规则",
    "soar_online": "soar 在线分析",
    "explain_digest": "执行计划诊断",
    # CUSTOM-MODIFIED: 2026-12-23 索引顾问 @ mavis
    # 关联变更: docs/changelogs/2026-12-23_slowquery-index-advisor-ddl.md
    "index_advisor": "索引顾问（只读元数据）",
}


def _sort_key(item):
    """排序键：等级 → 证据等级（measured 在前）→ **索引建议优先** → 规则码"""
    return (
        LEVEL_RANK.get(item.get("severity"), 9),
        0 if item.get("evidence_level") == "measured" else 1,
        # 索引建议是**最可执行**的一条（同级别里排最前）
        0 if item.get("source") == "index_advisor" else 1,
        item.get("rule_code") or "",
    )


#: 供导出模块复用 —— 导出的建议顺序必须与报告正文**一致**（否则两边对不上）
#: CUSTOM-MODIFIED: 2026-12-24 Phase 4 导出 @ mavis
#: 关联变更: docs/changelogs/2026-12-24_slowquery-phase4-export.md
sort_key = _sort_key


def _fmt_num(value):
    try:
        f = float(value)
    except (TypeError, ValueError):
        return str(value)
    if f == int(f):
        return "{:,}".format(int(f))
    return "{:,.2f}".format(f)


def _render_evidence(evidence):
    """证据数字渲染成一行行文本"""
    lines = []
    for key, value in (evidence or {}).items():
        if value is None or value == "":
            continue
        if isinstance(value, bool):
            lines.append("- %s: %s" % (key, "是" if value else "否"))
        elif isinstance(value, (int, float)):
            lines.append("- %s: %s" % (key, _fmt_num(value)))
        elif isinstance(value, (list, tuple)):
            lines.append("- %s: %s" % (key, "、".join(str(v) for v in value) or "（无）"))
        else:
            lines.append("- %s: %s" % (key, value))
    return lines


def _basic_info(ctx):
    lines = ["## 一、基本信息", ""]
    rows = [
        ("实例", ctx.get("instance_name") or "-"),
        ("库", ctx.get("db_name") or "（全部）"),
        ("SQL 指纹", ctx.get("sql_fingerprint") or "-"),
        ("慢日志时间窗", "%s ~ %s" % (ctx.get("start_time") or "-", ctx.get("end_time") or "-")),
        ("引擎档位", ctx.get("engine_level") or "-"),
        ("实际生效引擎", ctx.get("engine_used") or "-"),
        ("分析范围", ctx.get("analysis_scope") or "-"),
        ("分析耗时", "%s ms" % (ctx.get("duration_ms") or 0)),
        ("生成时间", ctx.get("generated_at") or "-"),
    ]
    for name, value in rows:
        lines.append("- **%s**：%s" % (name, value))
    lines.append("")
    return lines


def _summary(ctx, measured, inferred, folded_count):
    """结论速览：P0/P1/P2 计数（按 evidence_level 分列）+ 一句话结论"""
    lines = ["## 二、结论速览", ""]
    m_count = {"P0": 0, "P1": 0, "P2": 0}
    i_count = {"P0": 0, "P1": 0, "P2": 0}
    for item in measured:
        m_count[item.get("severity")] = m_count.get(item.get("severity"), 0) + 1
    for item in inferred:
        i_count[item.get("severity")] = i_count.get(item.get("severity"), 0) + 1

    lines.append(
        "- **实测结论（measured）**：P0 %d 条 / P1 %d 条 / P2 %d 条"
        % (m_count["P0"], m_count["P1"], m_count["P2"])
    )
    lines.append(
        "- **规则推断（inferred）**：P0 %d 条 / P1 %d 条 / P2 %d 条（推断类最高只能 P1）"
        % (i_count["P0"], i_count["P1"], i_count["P2"])
    )
    if folded_count:
        lines.append("- 另有 **%d** 条同类提示已折叠（见附录）" % folded_count)
    lines.append("")

    if measured:
        top = measured[0]
        lines.append(
            "- **一句话结论**：%s（%s，实测）"
            % (top.get("title") or top.get("rule_code"), top.get("severity"))
        )
    elif inferred:
        top = inferred[0]
        lines.append(
            "- **一句话结论**：未发现带实测数字的确定问题；"
            "规则层面有 %d 条待确认项，最主要的一条是「%s」"
            % (len(inferred), top.get("title") or top.get("rule_code"))
        )
    else:
        lines.append("- **一句话结论**：未发现可自动判定的问题")
    lines.append("")
    return lines


def _sources(ctx):
    """本次分析覆盖了哪些来源、哪些来源未覆盖及原因"""
    lines = ["## 六、附录", "", "### 本次分析覆盖的来源", ""]
    sources = ctx.get("sources") or []
    if not sources:
        lines.append("- （无来源记录）")
    for src in sources:
        name = src.get("name") or ""
        covered = src.get("covered")
        note = src.get("note") or ""
        if covered:
            lines.append("- ✅ **%s**：已覆盖%s" % (name, ("（%s）" % note) if note else ""))
        else:
            lines.append("- ⚠️ **%s**：**未覆盖**%s" % (name, ("（原因：%s）" % note) if note else ""))
    lines.append("")
    return lines


def _metrics_block(ctx):
    metrics = ctx.get("metrics") or {}
    if not metrics:
        return []
    lines = ["### 采集到的慢日志指标", "", "| 指标 | 值 |", "|---|---|"]
    for key in sorted(metrics):
        value = metrics[key]
        if value is None or value == "":
            continue
        lines.append("| %s | %s |" % (key, _fmt_num(value) if isinstance(value, (int, float)) else value))
    lines.append("")
    return lines


def _soar_block(ctx):
    raw = ctx.get("soar_raw") or {}
    if not raw:
        return []
    lines = ["### soar 原始输出（仅供追溯，不作为结论依据）", "", "```json"]
    try:
        lines.append(json.dumps(raw, ensure_ascii=False, indent=2)[:4000])
    except (TypeError, ValueError):  # pragma: no cover
        lines.append(str(raw)[:4000])
    lines.append("```")
    lines.append("")
    return lines


def _demoted_block(ctx):
    demoted = ctx.get("demoted_rules") or []
    if not demoted:
        return []
    lines = [
        "### 被折叠的高频低价值规则",
        "",
        "以下规则码在本次数据集里命中面过广（属于风格类或已知误报），"
        "不在报告正文逐条列出，只在此汇总计数：",
        "",
    ]
    for code in demoted:
        lines.append("- `%s`" % code)
    lines.append("")
    return lines


def _notes_block(ctx):
    notes = ctx.get("notes") or []
    if not notes:
        return []
    lines = ["### 引擎降级 / 异常记录", ""]
    for note in notes:
        lines.append("- %s" % note)
    lines.append("")
    return lines


def _demote_headings(text):
    """把嵌入内容的标题整体下沉一级（``##`` → ``###``）。

    soar 的解读文本自带 ``## Explain信息`` 这类二级标题，直接嵌进报告会**破坏
    报告自己的六段式结构**（出现第二个 ``##``）⇒ 统一下沉一级。
    """
    out = []
    for line in (text or "").splitlines():
        if line.lstrip().startswith("#"):
            line = "#" + line
        out.append(line)
    return "\n".join(out)


def _strip_raw_plan_section(text):
    """去掉 soar 解读里重复的「原始执行计划」块。

    我们已经把 EXPLAIN 的原始行**原样**渲染成表格了，soar 输出里那份纵向重复
    只会让报告变长 ⇒ 去掉，但**不改任何解读内容**。
    """
    lines = []
    skipping = False
    for line in (text or "").splitlines():
        stripped = line.lstrip()
        if stripped.startswith("#"):
            skipping = stripped.lstrip("#").strip() == "原始执行计划"
        if not skipping:
            lines.append(line)
    return "\n".join(lines).rstrip()


def _ddl_block(item):
    """索引建议的 DDL 代码块（没有 ddl_sql 就不渲染）。

    CUSTOM-MODIFIED: 2026-12-23 @ mavis
    关联变更: docs/changelogs/2026-12-23_slowquery-index-advisor-ddl.md
    """
    ddl = item.get("ddl_sql") or ""
    if not ddl:
        return []
    return [
        "",
        "**索引建议（DDL）**：",
        "",
        "```sql",
        ddl,
        "```",
        "",
        "> ⚠️ 这条 DDL **只是建议、平台未执行任何 DDL**。执行前请先评估"
        "写入频率、磁盘余量与该列的选择性。",
    ]


def _rewrite_reject_note(item):
    """改写产物被守卫拦下时的醒目提示（没有就不渲染）。

    CUSTOM-MODIFIED: 2026-12-23 @ mavis
    关联变更: docs/changelogs/2026-12-23_slowquery-rewrite-guard.md
    """
    evidence = item.get("evidence") or {}
    if not evidence.get("rewrite_rejected"):
        return []
    reason = evidence.get("rewrite_reject_reason") or "未说明原因"
    return [
        "",
        "> ⚠️ 该改写产物未通过校验（%s），**已不给出可直接执行的改写 SQL**，"
        "仅保留文字建议。" % reason,
    ]


def _evidence_label(item):
    """「待确认项」条目的证据等级标签（按来源区分措辞）。

    CUSTOM-MODIFIED: 2026-12-23 @ mavis
    关联变更: docs/changelogs/2026-12-23_slowquery-index-advisor-ddl.md
    """
    if item.get("source") == "index_advisor":
        # 索引顾问的依据是实测 EXPLAIN + 表结构元数据，不是静态规则文本
        return "实测支撑 + 推断"
    return "规则推断"


def _inferred_footer(item):
    """「待确认项」每条末尾的免责说明（按来源区分措辞）。

    CUSTOM-MODIFIED: 2026-12-23 @ mavis
    关联变更: docs/changelogs/2026-12-23_slowquery-index-advisor-ddl.md
    """
    if item.get("source") == "index_advisor":
        # 索引顾问**不是**静态规则匹配：它读的是实测 EXPLAIN + 表结构元数据
        return (
            "> 本条依据**实测执行计划（EXPLAIN）+ 表结构元数据**得出，"
            "不是静态规则匹配：「表上没有可用索引」是实测事实，"
            "「该建哪个索引」是推断 ⇒ 请先确认该列的选择性、"
            "复合索引的列序、写入放大与磁盘余量再动手。"
        )
    return "> 本条由静态规则匹配得出，**未经实测验证**，请人工确认后再改。"


def render(ctx):
    """渲染报告 Markdown（**纯函数**）。

    :param ctx: dict，见模块说明；必须包含 ``suggestions`` / ``sources``，
                ``generated_at`` 由调用方传入（渲染器不取系统时间）
    :return: markdown 文本
    """
    ctx = ctx or {}
    suggestions = list(ctx.get("suggestions") or [])

    measured = sorted(
        [s for s in suggestions if s.get("evidence_level") == "measured"], key=_sort_key
    )
    inferred = sorted(
        [s for s in suggestions if s.get("evidence_level") != "measured"], key=_sort_key
    )

    lines = ["# 慢 SQL 优化报告", ""]
    lines += _basic_info(ctx)
    lines += _summary(ctx, measured, inferred, 0)

    # ---- 三、待整改项（measured）
    lines.append("## 三、待整改项（实测支撑，按 P0 → P1 → P2 排序）")
    lines.append("")
    if not measured:
        lines.append("**本次未发现带实测数字支撑的待整改项。**")
        lines.append("")
    else:
        shown = measured[:MAX_ITEMS]
        folded = len(measured) - len(shown)
        for item in shown:
            lines.append("### [%s] %s" % (item.get("severity"), item.get("title") or item.get("rule_code")))
            lines.append("")
            lines.append("- **来源**：%s（实测）" % SOURCE_LABEL.get(item.get("source"), item.get("source")))
            lines.append("- **规则码**：`%s`" % item.get("rule_code"))
            if item.get("detail"):
                lines.append("")
                lines.append(item["detail"])
            ev = _render_evidence(item.get("evidence"))
            if ev:
                lines.append("")
                lines.append("**证据**：")
                lines += ev
            if item.get("rewrite_sql"):
                lines.append("")
                lines.append("**改写建议**：")
                lines.append("")
                lines.append("```sql")
                lines.append(item["rewrite_sql"])
                lines.append("```")
            else:
                lines += _rewrite_reject_note(item)
            lines += _ddl_block(item)
            lines.append("")
        if folded:
            lines.append("> 另有 **%d** 条实测类建议已折叠（见附录）。" % folded)
            lines.append("")

    # ---- 四、待确认项（inferred）
    lines.append("## 四、待确认项（规则推断，不直接算 P0）")
    lines.append("")
    if not inferred:
        lines.append("**无规则推断类建议。**")
        lines.append("")
    else:
        shown = inferred[:MAX_ITEMS]
        folded = len(inferred) - len(shown)
        for item in shown:
            lines.append("### [待确认] %s" % (item.get("title") or item.get("rule_code")))
            lines.append("")
            lines.append(
                "- **来源**：%s（%s）" % (
                    SOURCE_LABEL.get(item.get("source"), item.get("source")),
                    _evidence_label(item),
                )
            )
            lines.append("- **规则码**：`%s`" % item.get("rule_code"))
            if item.get("detail"):
                lines.append("")
                lines.append(item["detail"])
            if item.get("case"):
                lines.append("")
                lines.append("**示例**：")
                lines.append("")
                lines.append("```sql")
                lines.append(item["case"])
                lines.append("```")
            if item.get("rewrite_sql"):
                lines.append("")
                lines.append("**改写建议**：")
                lines.append("")
                lines.append("```sql")
                lines.append(item["rewrite_sql"])
                lines.append("```")
            else:
                lines += _rewrite_reject_note(item)
            lines += _ddl_block(item)
            lines.append("")
            lines.append(_inferred_footer(item))
            lines.append("")
        if folded:
            lines.append("> 另有 **%d** 条同类规则提示已折叠（见附录）。" % folded)
            lines.append("")

    # ---- 五、执行计划（L3 在线 EXPLAIN；Phase 2 才产出）
    explain = ctx.get("explain")
    lines.append("## 五、执行计划")
    lines.append("")
    if not explain:
        msg = ctx.get("online_message") or ""
        if msg:
            lines.append("**本次未产出执行计划。**（%s）" % msg)
        else:
            lines.append("**本次未产出执行计划。**")
        lines.append("")
    else:
        if explain.get("dml_to_select"):
            lines.append(
                "> 该语句是**写语句**，已转成等价 SELECT 后分析，**原语句未被执行**；"
                "执行计划反映 WHERE 条件，**不反映 SET 列的宽度代价**。"
            )
            lines.append("")
        columns = explain.get("columns") or []
        rows = explain.get("rows") or []
        if columns and rows:
            lines.append("**EXPLAIN 原始输出：**")
            lines.append("")
            lines.append("| " + " | ".join(str(c) for c in columns) + " |")
            lines.append("|" + "|".join(["---"] * len(columns)) + "|")
            for row in rows:
                cells = ["" if c is None else str(c) for c in row]
                lines.append("| " + " | ".join(cells) + " |")
            lines.append("")
        digest = explain.get("digest") or ""
        if digest:
            lines.append(_demote_headings(_strip_raw_plan_section(digest)))
            lines.append("")
        if explain.get("digest_message"):
            lines.append("> 执行计划解读未产出：%s" % explain["digest_message"])
            lines.append("")

    # ---- 六、附录
    lines += _sources(ctx)
    lines += _notes_block(ctx)
    lines += _demoted_block(ctx)
    lines += _metrics_block(ctx)
    lines += _soar_block(ctx)

    return "\n".join(lines).rstrip() + "\n"


def fold_count(suggestions):
    """计算被折叠的建议条数（正文最多列 MAX_ITEMS 条）"""
    measured = [s for s in suggestions if s.get("evidence_level") == "measured"]
    inferred = [s for s in suggestions if s.get("evidence_level") != "measured"]
    return max(0, len(measured) - MAX_ITEMS) + max(0, len(inferred) - MAX_ITEMS)
