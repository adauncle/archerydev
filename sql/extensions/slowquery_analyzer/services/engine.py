# -*- coding: utf-8 -*-
"""慢查分析 —— 引擎编排。

## CUSTOM-MODIFIED: 2026-12-22 新增 @ mavis
## 关联设计: docs/designs/2026-12-22_slowquery-analysis-export-design.md §3.7.10 / §3.7.7
## 关联变更: docs/changelogs/2026-12-22_slowquery-phase1-l1-l2-report.md

一条 SQL 的完整旅程（Phase 1 = 只做 L1 + L2，**全程不连库**）：

    慢日志表 fingerprint + sample + 指标
      ↓ collector.collect_single   （复刻列表页口径，触发时冻结指标快照）
      ↓ classifier.classify        （sqlparse 六分类 + 危险构造扫描）
      ↓ engine
         ├─ L1 metrics_rules.evaluate   （纯函数）→ measured 建议
         └─ L2 soar_parser.run_static   （json 输出）→ inferred 建议
      ↓ 归一化 + 去重 + 等级映射
      ↓ reporter.render                 （纯函数）→ report_md

**Phase 1 不做 L3（在线 EXPLAIN）**：默认档是 ``online``，但本阶段只交付到 L2，
因此请求 ``online`` 时**显式降级**并在报告里写明"执行计划层未覆盖"，
**不能**让用户以为整条链路都跑完了。
"""

import datetime
import time

from . import classifier, collector, metrics_rules, reporter, soar_parser

#: 支持的引擎档位
ENGINE_LEVELS = ("static", "online", "full")

#: Phase 1 实际能跑的引擎（Phase 2 才有 L3）
AVAILABLE_ENGINE = "static"

#: 跨来源合并映射：L1 规则码 → soar 规则码。
#: 只有**确认指向同一个问题**的规则码才配对 —— 宁可不合，也不要把两条不同的建议
#: 硬凑成一条（那会让"实测 + 规则双命中"的标注变成假信息）。
#: 目前没有可确证的配对，故留空并在此说明。
CROSS_SOURCE_MERGE = {}


def _dedupe(suggestions):
    """去重：同一 (source, rule_code) 只保留一条（后者覆盖前者）。"""
    seen = {}
    for item in suggestions:
        key = (item.get("source"), item.get("rule_code"))
        seen[key] = item
    return list(seen.values())


def _merge_cross_source(suggestions):
    """跨来源合并：一条 measured 与一条 inferred 指向同一问题时合并成一条。

    见 :data:`CROSS_SOURCE_MERGE` 的说明 —— 目前无可确证的配对，逻辑保留待用。
    """
    if not CROSS_SOURCE_MERGE:
        return suggestions
    by_code = {}
    for item in suggestions:
        by_code.setdefault(item.get("rule_code"), []).append(item)
    merged = []
    consumed = set()
    for l1_code, soar_codes in CROSS_SOURCE_MERGE.items():
        for soar_code in soar_codes:
            for a in by_code.get(l1_code, []):
                for b in by_code.get(soar_code, []):
                    if id(a) in consumed or id(b) in consumed:
                        continue
                    if a.get("evidence_level") == "measured" and b.get("evidence_level") == "inferred":
                        a["evidence"] = dict(a.get("evidence") or {})
                        a["evidence"]["also_matched_rule"] = soar_code
                        a["title"] = "%s（实测 + 规则双命中）" % a.get("title")
                        consumed.add(id(b))
    for item in suggestions:
        if id(item) not in consumed:
            merged.append(item)
    return merged


def analyze(data, engine_level="static", generated_at=None):
    """跑一次分析。

    :param data: collector.collect_single 的返回值
    :param engine_level: 请求的引擎档位
    :param generated_at: 报告生成时间（由调用方传入，渲染器不取系统时间）
    :return: dict::

        {
            "suggestions": [...],
            "report_md": "...",
            "analysis_scope": "full" | "static_only" | "rejected",
            "engine_used": "static",
            "level": "P0" | "P1" | "P2" | "",
            "sources": [...],
            "notes": [...],
            "demoted_rules": [...],
            "soar_raw": {...},
            "duration_ms": n,
            "rejected_reason": "",
        }
    """
    t0 = time.time()
    sql = data.get("sample") or ""
    metrics = data.get("metrics") or {}
    notes = []
    sources = []

    # ---- 档位
    requested = (engine_level or "static").lower()
    if requested not in ENGINE_LEVELS:
        requested = "static"
    engine_used = AVAILABLE_ENGINE
    if requested != AVAILABLE_ENGINE:
        notes.append(
            "请求的引擎档位是 `%s`，本阶段只交付到 `%s`（在线 EXPLAIN 在 Phase 2），已降级。"
            % (requested, AVAILABLE_ENGINE)
        )

    # ---- 语句分类（红线前置）
    cls = classifier.classify(sql)
    scope = classifier.analysis_scope(cls["category"])

    # ---- L2 soar 静态（先跑：M12b 的措辞要看 soar 是否被长度闸门拦下）
    soar_result = {
        "status": "not_run",
        "suggestions": [],
        "raw": {},
        "demoted": [],
        "dropped_fp": [],
        "pseudo": [],
        "message": "",
        "elapsed_ms": 0,
    }
    if scope == "rejected":
        notes.append("语句未做 soar 静态分析：%s" % cls["reason"])
    else:
        soar_result = soar_parser.run_static(sql)

    # ---- L1 指标规则（纯函数）
    features = metrics_rules.text_features(sql)
    l1_suggestions = metrics_rules.evaluate(
        metrics,
        sql=sql,
        features=features,
        soar_skipped=(soar_result.get("status") == "skipped_length"),
    )

    suggestions = list(l1_suggestions)
    suggestions.extend(soar_result.get("suggestions") or [])
    suggestions = _dedupe(suggestions)
    suggestions = _merge_cross_source(suggestions)

    # ---- 来源覆盖情况（决定报告怎么写"有没有问题"）
    sources.append({"name": "平台指标规则（L1）", "covered": True, "note": ""})

    soar_status = soar_result.get("status")
    if scope == "rejected":
        sources.append(
            {
                "name": "soar 静态规则（L2）",
                "covered": False,
                "note": cls["reason"] or "语句未通过分类检查",
            }
        )
    elif soar_status in ("ok", "no_hit", "pseudo_only"):
        note = ""
        if soar_status == "no_hit":
            note = "soar 静态层未命中文本反模式（不等于整条 SQL 健康）"
        elif soar_status == "pseudo_only":
            note = "soar 静态层未给出有效建议"
        sources.append({"name": "soar 静态规则（L2）", "covered": True, "note": note})
    else:
        sources.append(
            {
                "name": "soar 静态规则（L2）",
                "covered": False,
                "note": soar_result.get("message") or soar_status,
            }
        )

    sources.append(
        {
            "name": "执行计划诊断（L3 在线 EXPLAIN）",
            "covered": False,
            "note": "本阶段未交付在线 EXPLAIN（Phase 2）",
        }
    )

    if scope == "static_only":
        notes.append(
            "该语句是写语句/DDL/其他类型（%s），本次只做静态分析，**未连接任何实例**。"
            % cls["category"]
        )
    if soar_result.get("dropped_fp"):
        for code, reason in soar_result["dropped_fp"]:
            notes.append("已丢弃 soar 已知误报 `%s`：%s" % (code, reason))
    if "ERR.000" in (soar_result.get("pseudo") or []):
        notes.append(
            "soar 静态层**未能解析该 SQL**（soar 内置解析器返回 ERR.000），"
            "这不代表该 SQL 没问题，只代表 soar 静态层给不出结论。"
        )

    # ---- 报告
    ctx = {
        "instance_name": data.get("instance_name") or "",
        "db_name": data.get("db_name") or "",
        "sql_fingerprint": data.get("fingerprint") or "",
        "start_time": _fmt_dt(data.get("start_time")),
        "end_time": _fmt_dt(data.get("end_time")),
        "engine_level": requested,
        "engine_used": engine_used,
        "analysis_scope": scope,
        "duration_ms": 0,
        "generated_at": generated_at or _fmt_dt(datetime.datetime.now()),
        "metrics": data.get("metrics") or {},
        "suggestions": suggestions,
        "sources": sources,
        "notes": notes,
        "demoted_rules": soar_result.get("demoted") or [],
        "soar_raw": soar_result.get("raw") or {},
        "explain": None,
    }
    duration_ms = int((time.time() - t0) * 1000)
    ctx["duration_ms"] = duration_ms
    report_md = reporter.render(ctx)

    level = ""
    rank = {"P0": 0, "P1": 1, "P2": 2}
    for item in suggestions:
        sev = item.get("severity")
        if sev in rank and (not level or rank[sev] < rank[level]):
            level = sev

    return {
        "suggestions": suggestions,
        "report_md": report_md,
        "analysis_scope": scope,
        "engine_used": engine_used,
        "level": level,
        "sources": sources,
        "notes": notes,
        "demoted_rules": soar_result.get("demoted") or [],
        "soar_raw": soar_result.get("raw") or {},
        "duration_ms": duration_ms,
        "rejected_reason": cls["reason"] if scope == "rejected" else "",
    }


def _fmt_dt(value):
    if not value:
        return ""
    if isinstance(value, datetime.datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    return str(value)
