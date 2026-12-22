# -*- coding: utf-8 -*-
"""慢查分析 —— L1 指标规则引擎（**纯函数，无 IO**）。

## CUSTOM-MODIFIED: 2026-12-22 新增 @ mavis
## 关联设计: docs/designs/2026-12-22_slowquery-analysis-export-design.md §3.2.2 / §3.2.3
## 关联变更: docs/changelogs/2026-12-22_slowquery-phase1-l1-l2-report.md

规则集按 **Phase 0.5 在 prod 6,670 条真实指纹上的实测结论**落地（设计稿 §3.2.2）：

* 判据**只能**落在慢日志 history 表里**有值**的 31 个指标列上
  （`ts_cnt` / `Query_time_*` / `Lock_time_*` / `Rows_sent_*` / `Rows_examined_*` / `Bytes_*`）。
  原设计里的 ``M01_full_scan`` / ``M03_cartesian`` / ``M04_tmp_disk`` /
  ``M05_filesort_disk`` / ``M11_buffer_miss`` 依赖的列**全表恒为 NULL**
  （native MySQL 慢日志经 pt-query-digest 后不产出 full_scan / tmp_disk_tables / InnoDB_*），
  实现它们等于写永久空转的规则 ⇒ **本文件不实现这 5 条**。
* 阈值**分级**（P0 / P1 / P2）而不是单阈值：慢日志里的 SQL 天然就是慢的
  （平均耗时中位数 2.40s），单阈值在批量场景是噪音。
* L1 的产出全部是 ``evidence_level = measured`` ⇒ 可以进 P0。

本模块不 import 任何 django 模块，可脱离 Django 直接单测。
"""

import re

# ---------------------------------------------------------------- 常量

#: 慢日志表里恒为 NULL 的列（Phase 0.5 实测）—— 规则**禁止**依赖它们
NULL_ONLY_COLUMNS = (
    "Full_scan_cnt",
    "Full_join_cnt",
    "Tmp_table_on_disk_cnt",
    "Filesort_on_disk_cnt",
    "InnoDB_rec_lock_wait_max",
    "InnoDB_pages_distinct_max",
)

#: 文本结构特征的 IN 列表提取（与 Phase 0.5 统计脚本同口径）
IN_BLOCK_RE = re.compile(r"\bin\s*\(([^()]*)\)", re.I | re.S)

#: 指标规则可用的列（白名单；collector 也用它做兜底）
ALLOWED_METRIC_COLUMNS = (
    "ts_cnt",
    "Query_time_sum",
    "Query_time_max",
    "Query_time_pct_95",
    "Query_time_median",
    "Lock_time_sum",
    "Lock_time_max",
    "Lock_time_pct_95",
    "Lock_time_median",
    "Rows_sent_sum",
    "Rows_sent_max",
    "Rows_sent_median",
    "Rows_examined_sum",
    "Rows_examined_max",
    "Rows_examined_median",
    "Bytes_sum",
    "Bytes_max",
    "Bytes_median",
)

LEVELS = ("P0", "P1", "P2")


def _f(value):
    """把可能是 None / 字符串的值转成 float，异常一律当 0"""
    try:
        if value is None or value == "":
            return 0.0
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _i(value):
    return int(_f(value))


def _fmt_int(value):
    return "{:,}".format(int(value))


# ---------------------------------------------------------------- 文本结构特征


def text_features(sql):
    """提取与字面量无关的文本结构特征（纯文本，不连库，秒级）。

    :param sql: 原始 sample
    :return: dict，含 sample_len / comma_cnt / max_in_list
    """
    s = sql or ""
    max_in = 0
    for m in IN_BLOCK_RE.finditer(s):
        blk = m.group(1)
        if "," in blk:
            max_in = max(max_in, blk.count(",") + 1)
    return {
        "sample_len": len(s),
        "comma_cnt": s.count(","),
        "max_in_list": max_in,
    }


# ---------------------------------------------------------------- Suggestion 构造


def _suggestion(rule_code, severity, title, detail, evidence, source="metric_rule"):
    """构造统一 Suggestion 结构（设计稿 §3.7.1）"""
    return {
        "rule_code": rule_code,
        "source": source,
        "evidence_level": "measured",
        "severity": severity,
        "title": title,
        "detail": detail,
        "case": "",
        "evidence": evidence,
        "rewrite_sql": "",
        "rewrite_source": "",
    }


# ---------------------------------------------------------------- 派生量


def derive(metrics, features=None):
    """从指标快照派生各条规则要用的量（纯函数）。"""
    m = metrics or {}
    cnt = max(_f(m.get("ts_cnt")), 1)
    sent = _f(m.get("Rows_sent_sum"))
    exam = _f(m.get("Rows_examined_sum"))
    qt = _f(m.get("Query_time_sum"))
    lt = _f(m.get("Lock_time_sum"))
    bsum = _f(m.get("Bytes_sum"))
    feats = features if features is not None else {}
    d = {
        "ts_cnt": cnt,
        "rows_sent_sum": sent,
        "rows_examined_sum": exam,
        "query_time_sum": qt,
        "lock_time_sum": lt,
        "scan_ratio": exam / (sent if sent > 0 else 1),
        "exam_per_exec": exam / cnt,
        "avg_qtime": qt / cnt,
        "p95_qtime": _f(m.get("Query_time_pct_95")),
        "max_qtime": _f(m.get("Query_time_max")),
        "lock_share": (lt / qt) if qt > 0 else 0.0,
        "lock_p95": _f(m.get("Lock_time_pct_95")),
        "lock_max": _f(m.get("Lock_time_max")),
        "bytes_per_exec": bsum / cnt,
        "sample_len": _i(feats.get("sample_len")),
        "max_in_list": _i(feats.get("max_in_list")),
    }
    return d


# ---------------------------------------------------------------- 各条规则


def _m02(d):
    """扫描放大：扫的行数远多于返回的行数"""
    hits = []
    ratio = d["scan_ratio"]
    if ratio <= 100:
        return hits
    if ratio > 1000000:
        severity = "P0"
    elif ratio > 10000:
        severity = "P1"
    else:
        severity = "P2"
    hits.append(
        _suggestion(
            "M02_scan_amplify",
            severity,
            "扫描放大比 %s —— 扫描行数远多于返回行数" % _fmt_int(ratio),
            "该 SQL 平均每次扫描 {exam} 行、只返回 {sent} 行，"
            "扫描放大比 {ratio}。通常是过滤条件没走索引、"
            "或索引选择性差导致大量回表；建议按 WHERE 条件建/调整索引，"
            "并用覆盖索引减少回表。".format(
                exam=_fmt_int(d["rows_examined_sum"]),
                sent=_fmt_int(d["rows_sent_sum"]),
                ratio=_fmt_int(ratio),
            ),
            {
                "scan_ratio": round(ratio, 2),
                "rows_examined_sum": d["rows_examined_sum"],
                "rows_sent_sum": d["rows_sent_sum"],
                "ts_cnt": d["ts_cnt"],
            },
        )
    )
    return hits


def _m02b(d):
    """扫了很多行却一行没返回"""
    if d["rows_sent_sum"] > 0 or d["exam_per_exec"] <= 1000:
        return []
    return [
        _suggestion(
            "M02b_zero_return",
            "P1",
            "平均每次扫描 %s 行却一行未返回" % _fmt_int(d["exam_per_exec"]),
            "该 SQL 累计扫描 {exam} 行、累计返回 0 行，平均每次扫描 {per} 行。"
            "若这是 SELECT，说明过滤条件没走索引、扫了全表仍没命中数据；"
            "若是写语句，说明 WHERE 条件选择性差、更新范围远超实际需要。".format(
                exam=_fmt_int(d["rows_examined_sum"]),
                per=_fmt_int(d["exam_per_exec"]),
            ),
            {
                "exam_per_exec": round(d["exam_per_exec"], 2),
                "rows_examined_sum": d["rows_examined_sum"],
                "rows_sent_sum": d["rows_sent_sum"],
                "ts_cnt": d["ts_cnt"],
            },
        )
    ]


def _m06(d):
    """锁等待占总耗时的比例"""
    share = d["lock_share"]
    if share <= 0.1:
        return []
    severity = "P0" if share > 0.5 else "P1"
    return [
        _suggestion(
            "M06_lock_wait",
            severity,
            "锁等待占总耗时 %s" % ("%.0f%%" % (share * 100)),
            "累计耗时 {qt}s 中有 {lt}s 花在等锁上（占 {pct}%）。"
            "说明瓶颈在并发争用而不是 SQL 本身：建议减少热点行争用"
            "（拆分事务/分批更新）、或错峰执行。".format(
                qt=round(d["query_time_sum"], 2),
                lt=round(d["lock_time_sum"], 2),
                pct="%.0f" % (share * 100),
            ),
            {
                "lock_share": round(share, 4),
                "lock_time_sum": d["lock_time_sum"],
                "query_time_sum": d["query_time_sum"],
                "ts_cnt": d["ts_cnt"],
            },
        )
    ]


def _m07(d):
    """行锁等待 P95"""
    p95 = d["lock_p95"]
    if p95 <= 0.5:
        return []
    severity = "P1" if p95 > 1.0 else "P2"
    return [
        _suggestion(
            "M07_row_lock",
            severity,
            "锁等待 P95 %s 秒" % ("%.2f" % p95),
            "该 SQL 的锁等待 P95 达到 {p95}s（最大 {mx}s），"
            "存在热点行/热点事务。建议缩小单次事务的扫描与锁定范围、"
            "或对热点行做分片/排队处理。".format(p95="%.2f" % p95, mx="%.2f" % d["lock_max"]),
            {
                "lock_time_pct_95": p95,
                "lock_time_max": d["lock_max"],
                "ts_cnt": d["ts_cnt"],
            },
        )
    ]


def _m08(d):
    """平均耗时"""
    avg = d["avg_qtime"]
    if avg <= 1:
        return []
    if avg > 10:
        severity = "P0"
    elif avg > 3:
        severity = "P1"
    else:
        severity = "P2"
    return [
        _suggestion(
            "M08_slow_avg",
            severity,
            "平均耗时 %s 秒" % ("%.2f" % avg),
            "该 SQL 执行 {cnt} 次、累计耗时 {total}s，平均每次 {avg}s。"
            "建议结合执行计划确认扫描行数，优先补索引或裁剪返回列。".format(
                cnt=_fmt_int(d["ts_cnt"]),
                total=round(d["query_time_sum"], 2),
                avg="%.2f" % avg,
            ),
            {
                "avg_query_time": round(avg, 3),
                "query_time_sum": d["query_time_sum"],
                "ts_cnt": d["ts_cnt"],
            },
        )
    ]


def _m09(d):
    """P95 长尾"""
    p95 = d["p95_qtime"]
    if p95 <= 10:
        return []
    severity = "P1" if p95 > 30 else "P2"
    return [
        _suggestion(
            "M09_p95_slow",
            severity,
            "P95 耗时 %s 秒，存在长尾" % ("%.1f" % p95),
            "该 SQL 的 P95 耗时 {p95}s（最大 {mx}s），"
            "说明多数时候不慢、偶尔极慢 —— 常见原因是数据倾斜、"
            "参数不同走了不同的执行计划、或偶发锁等待。".format(
                p95="%.1f" % p95, mx="%.1f" % d["max_qtime"]
            ),
            {
                "query_time_pct_95": p95,
                "query_time_max": d["max_qtime"],
                "ts_cnt": d["ts_cnt"],
            },
        )
    ]


def _m10(d):
    """高频"""
    cnt = d["ts_cnt"]
    if cnt <= 10000:
        return []
    severity = "P1" if cnt > 100000 else "P2"
    return [
        _suggestion(
            "M10_heavy_freq",
            severity,
            "执行 %s 次，累计占用 %s 秒" % (_fmt_int(cnt), _fmt_int(d["query_time_sum"])),
            "该 SQL 累计执行 {cnt} 次、累计耗时 {total}s。"
            "高频 SQL 的单次优化收益会被放大，优先处理。".format(
                cnt=_fmt_int(cnt), total=round(d["query_time_sum"], 2)
            ),
            {
                "ts_cnt": cnt,
                "query_time_sum": d["query_time_sum"],
            },
        )
    ]


def _m14(d):
    """累计占用"""
    qt = d["query_time_sum"]
    if qt <= 3600:
        return []
    severity = "P0" if qt > 86400 else "P1"
    return [
        _suggestion(
            "M14_total_burn",
            severity,
            "累计占用 %s 秒（超过一天 CPU 时间）" % _fmt_int(qt)
            if qt > 86400
            else "累计占用 %s 秒" % _fmt_int(qt),
            "该 SQL 累计耗时 {total}s（{days} 天 CPU 时间），"
            "在慢日志聚合口径下属于需要优先整改的对象。".format(
                total=round(qt, 2), days="%.1f" % (qt / 86400.0)
            ),
            {
                "query_time_sum": qt,
                "ts_cnt": d["ts_cnt"],
            },
        )
    ]


def _m12(d):
    """巨型 IN 列表"""
    n = d["max_in_list"]
    if n <= 100:
        return []
    severity = "P1" if n > 1000 else "P2"
    return [
        _suggestion(
            "M12_huge_in_list",
            severity,
            "IN 列表约 %s 个值" % _fmt_int(n),
            "该 SQL 的 IN 列表里约有 {n} 个值（整条语句 {len} 字符）。"
            "这是典型的应用层批量查询反模式：SQL 文本本身就会很大，"
            "解析与传输开销高，且很容易超出 max_allowed_packet。"
            "建议改成每批 500~1000 个值分批查询，或用临时表/ JOIN 替代。".format(
                n=_fmt_int(n), len=_fmt_int(d["sample_len"])
            ),
            {
                "max_in_list": n,
                "sample_len": d["sample_len"],
            },
        )
    ]


def _m12b(d, soar_skipped=False):
    """超长语句（也是 soar 的长度闸门命中项）"""
    ln = d["sample_len"]
    if ln <= 10000:
        return []
    severity = "P1" if ln > 30000 else "P2"
    detail = (
        "该 SQL 语句长度 {len} 字符，属于超长语句。"
        "超长 SQL 会被静态分析的长度闸门拦下（阈值 30,000 字符），"
        "本次未做 soar 静态分析。建议拆分语句或改用临时表分批处理。".format(
            len=_fmt_int(ln)
        )
    )
    if not soar_skipped:
        detail += "（长度在静态分析上限内，soar 已完成分析）"
    return [
        _suggestion(
            "M12b_long_stmt",
            severity,
            "语句长度 %s 字符" % _fmt_int(ln),
            detail,
            {
                "sample_len": ln,
                "soar_skipped_by_gate": bool(soar_skipped),
            },
        )
    ]


def _m13(d):
    """大载荷"""
    bpe = d["bytes_per_exec"]
    if bpe <= 102400:
        return []
    return [
        _suggestion(
            "M13_big_payload",
            "P2",
            "平均每次返回 %s 字节" % _fmt_int(bpe),
            "该 SQL 平均每次返回 {b} 字节，慢日志统计的字节量偏大。"
            "常见原因是 SELECT 了用不到的宽列、或没有分页/限制返回行数。"
            "建议裁剪返回列、加上合理的 LIMIT。".format(b=_fmt_int(bpe)),
            {
                "bytes_per_exec": round(bpe, 2),
                "bytes_sum": d.get("bytes_sum", 0),
            },
        )
    ]


# ---------------------------------------------------------------- 注册表

#: 规则注册表（顺序即执行顺序）
RULES = (
    ("M02_scan_amplify", _m02),
    ("M02b_zero_return", _m02b),
    ("M06_lock_wait", _m06),
    ("M07_row_lock", _m07),
    ("M08_slow_avg", _m08),
    ("M09_p95_slow", _m09),
    ("M10_heavy_freq", _m10),
    ("M14_total_burn", _m14),
    ("M12_huge_in_list", _m12),
    ("M12b_long_stmt", _m12b),
    ("M13_big_payload", _m13),
)


def evaluate(metrics, sql="", features=None, soar_skipped=False):
    """跑一遍 L1 指标规则。

    :param metrics: 慢日志指标快照 dict
    :param sql: 原始 sample（用于提取文本结构特征）
    :param features: 已算好的文本结构特征（可选，给了就不重复算）
    :param soar_skipped: 该 SQL 是否被 soar 长度闸门拦下（影响 M12b 的措辞）
    :return: List[Suggestion]
    """
    feats = features if features is not None else text_features(sql)
    d = derive(metrics, feats)
    d["bytes_sum"] = _f((metrics or {}).get("Bytes_sum"))
    out = []
    for _code, func in RULES:
        if func is _m12b:
            out.extend(func(d, soar_skipped=soar_skipped))
        else:
            out.extend(func(d))
    return out
