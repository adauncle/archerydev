# -*- coding: utf-8 -*-
"""慢查分析 —— 导出器（xlsx / csv / markdown / html）。

## CUSTOM-MODIFIED: 2026-12-24 新增 @ mavis
## 关联设计: docs/designs/2026-12-22_slowquery-analysis-export-design.md §7 / §8
## 关联变更: docs/changelogs/2026-12-24_slowquery-phase4-export.md

## 这个模块解决什么

Phase 1~3 交付后平台能**看**慢日志与报告，但结论**出不来** —— 开发团队拿不到东西，
只能在平台上一页页截图。

用户原话（设计稿 §7.1）："每个 SQL 后面都会有对应优化建议/报告，方便提供给开发整改"。

⇒ 本模块把一个分析批次的结论导成**能直接发给开发**的整改单。

## ★ 红线（本模块绝对不做的事）

* ❌ **不执行任何 DDL**（导出的是建议文本，不是执行）；
* ❌ **不连任何库** —— 纯函数 + 内存渲染，**不 import 任何 django 模块** ⇒ 可脱离 Django 单测；
* ❌ **不改分析结果** —— 导出**只读** ``Item`` 的字段；
* ❌ **不落 SQL 原文到留痕** —— ``export_log`` 只有文件名与计数。

## ★ 脱敏口径（已拍板：默认**不脱敏**）

``CUSTOM_SLOWQUERY_EXPORT_MASK_LITERAL`` 默认 False ⇒ 导出物**默认原样**，
但必须带：① 文件名 ``_unmasked`` 后缀 ② 导出物里的醒目声明 ③ 导出留痕。

开关打开时，**只**对 ``sql_sample``（原始样例）做字面量脱敏：
``sql_fingerprint`` 已归一化（天然安全），表名 / 列名 / 库名**一律保留**
（整改必须知道改哪张表）。

## 长度上限（必须落地，否则 openpyxl 直接抛异常）

Excel 单元格硬上限 32767 字符，慢 SQL 全文可能超：

* xlsx 的 SQL 列 → 截断到 2000 + 省略标记；
* xlsx 建议摘要列 → 截断到 500；
* csv / markdown / html **不截断**（这三种格式没有单元格长度限制）⇒ 给出完整 SQL。
"""

import csv
import io
import re

from . import reporter

#: 支持的导出格式
EXPORT_FORMATS = ("xlsx", "csv", "md", "html")

#: 格式别名（前端/URL 用 md，导出物扩展名用 md）
FORMAT_ALIASES = {
    "xlsx": "xlsx",
    "csv": "csv",
    "md": "md",
    "markdown": "md",
    "html": "html",
}

#: 扩展名
FORMAT_EXT = {"xlsx": "xlsx", "csv": "csv", "md": "md", "html": "html"}

#: Content-Type
FORMAT_CONTENT_TYPE = {
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "csv": "text/csv; charset=utf-8",
    "md": "text/markdown; charset=utf-8",
    "html": "text/html; charset=utf-8",
}

#: xlsx 单元格长度上限（Excel 硬上限 32767）
MAX_CELL_SQL = 2000
#: 建议摘要里「说明」部分的字数预算（语句部分单独算，不占这个预算）
MAX_CELL_SUMMARY = 500
#: 摘要里「说明」部分的兜底长度（语句占掉预算后至少留这么多）
MIN_SUMMARY_DETAIL = 80
#: 摘要里单条语句的长度上限（超出截断并带标记，完整内容在「建议明细」sheet 里）
MAX_SUMMARY_STATEMENT = 600
#: 摘要里最多带几条语句（其余在「建议明细」sheet 里）
MAX_SUMMARY_STATEMENTS = 2

#: SQL 截断后的追加标记
TRUNCATE_SQL_MARK = "…（已截断，完整 SQL 见平台内报告）"

#: 未脱敏导出物的醒目声明（设计稿 §7.3）
UNMASKED_NOTICE = (
    "⚠ 本文件未脱敏，包含生产数据的字面量。请按内部数据管理规范处理，勿外传。"
)
#: 已脱敏导出物的声明
MASKED_NOTICE = (
    "本文件已对 SQL 字面量脱敏（邮箱 / 身份证 / 手机号 / 长十六进制 / "
    "≥7 位连续数字 → ?）；表名、列名、库名保留，便于定位改哪张表。"
)

#: 统计口径说明（写进「说明」sheet 与 html/markdown 的说明段）
STAT_NOTES = [
    "执行次数 = 慢日志时间窗内该 SQL 的出现次数（ts_cnt）",
    "平均耗时 = Query_time_sum / ts_cnt（秒）",
    "P95 = 慢日志自带的 Query_time_pct_95（秒）",
    "平均扫描行数 = Rows_examined_sum / ts_cnt",
    "平均返回行数 = Rows_sent_sum / ts_cnt",
    "扫描放大比 = Rows_examined_sum / Rows_sent_sum（扫描行数 ÷ 返回行数）",
]


# ---------------------------------------------------------------- 脱敏

#: 邮箱
_RE_EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
#: 0x 开头的十六进制串
_RE_HEX_0X = re.compile(r"(?<![0-9A-Za-z_])0[xX][0-9A-Fa-f]{8,}")
#: 18 位身份证（17 位数字 + 校验位）
_RE_IDCARD = re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")
#: 11 位手机号
_RE_MOBILE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
#: 长十六进制串（≥16 位；不含数字的不算 —— 免得把英文单词误伤）
_RE_LONG_HEX = re.compile(r"(?<![0-9A-Za-z_])[0-9A-Fa-f]{16,}(?![0-9A-Za-z_])")
#: 连续数字 ≥7 位（订单号 / 卡号等业务单号）
_RE_LONG_NUM = re.compile(r"(?<!\d)\d{7,}(?!\d)")


def _mask_long_hex(match):
    """长十六进制串 → ``?``；纯字母（不含数字）不算，保留原样"""
    text = match.group(0)
    return "?" if any(ch.isdigit() for ch in text) else text


def mask_sql_literals(text):
    """把 SQL 里的敏感字面量替换成 ``?``（**只处理字面量，不动表名/列名**）。

    ★ 规则按"长的优先"排序，否则 18 位身份证会被"连续数字 ≥7"先吃掉、
    邮箱里的数字也会被单独替换成半截。

    :param text: SQL 文本
    :return: 脱敏后的文本
    """
    if not text:
        return text or ""
    out = _RE_EMAIL.sub("?", text)
    out = _RE_HEX_0X.sub("?", out)
    out = _RE_IDCARD.sub("?", out)
    out = _RE_MOBILE.sub("?", out)
    out = _RE_LONG_HEX.sub(_mask_long_hex, out)
    out = _RE_LONG_NUM.sub("?", out)
    return out


# ---------------------------------------------------------------- 通用小工具


def truncate(text, limit, mark="…"):
    """截断文本（超长时追加标记）"""
    text = text or ""
    if len(text) <= limit:
        return text
    return text[:limit] + mark


def _num(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _fmt_num(value, digits=2):
    """数字格式化（整数不带小数点）"""
    value = _num(value)
    if value == int(value):
        return "{:,}".format(int(value))
    return "{:,.{}f}".format(value, digits)


def _escape_html(text):
    """HTML 转义"""
    if text is None:
        return ""
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&#39;")
    )


def normalize_format(fmt):
    """把用户给的格式名归一（未知格式返回 None）"""
    if not fmt:
        return None
    return FORMAT_ALIASES.get(str(fmt).strip().lower())


def _time_window(meta):
    """时间窗文本（没指定时给个明确说法，不要显示成 ' ~ '）"""
    start = (meta or {}).get("start_time") or ""
    end = (meta or {}).get("end_time") or ""
    if not start and not end:
        return "（未指定）"
    return "%s ~ %s" % (start or "?", end or "?")


def _row_title(row):
    """章节标题：序号 + 等级 + SQL 指纹前若干字（光一个等级看不出是哪条 SQL）"""
    fingerprint = (row.get("sql_fingerprint") or "").strip().replace("\n", " ")
    title = "%d. %s" % (row.get("no"), row.get("level") or "-")
    if fingerprint:
        title += " %s" % (fingerprint[:60] + ("…" if len(fingerprint) > 60 else ""))
    return title


# ---------------------------------------------------------------- 数据组装


def _round_time(value):
    """秒级耗时的**自适应精度**。

    ★ 为什么不能用固定 3 位小数（2026-12-24 上 110 prod 真跑一批时发现）:
        ``round(0.000491, 3)`` = **0.0** ⇒ 高频快查询的「平均耗时(s)」在整改单里
        全是 0，收件人会以为取数错了。而同一个数在列表页是 ``round(avg, 6)``
        （``sql/slowlog.py``）⇒ **导出与列表页口径不一致**。

    判据: ``|v| < 1``（秒级以下，亚毫秒容易出现）保留 **6 位**；
          否则保留 **3 位**（不要给大数引入微秒噪声）。

    :param value: 秒
    :return: float
    """
    v = _num(value)
    return round(v, 6) if abs(v) < 1 else round(v, 3)


def _metric_row(metrics):
    """从指标快照算出导出用的几个派生值"""
    metrics = metrics or {}
    cnt = max(_num(metrics.get("ts_cnt")), 1)
    exam_sum = _num(metrics.get("Rows_examined_sum"))
    sent_sum = _num(metrics.get("Rows_sent_sum"))
    return {
        "exec_count": int(_num(metrics.get("ts_cnt"))),
        "avg_query_time": _round_time(_num(metrics.get("Query_time_sum")) / cnt),
        "p95_query_time": _round_time(metrics.get("Query_time_pct_95")),
        "avg_rows_examined": int(exam_sum / cnt),
        "avg_rows_sent": int(sent_sum / cnt),
        "scan_ratio": int(exam_sum / sent_sum) if sent_sum > 0 else 0,
    }


def _one_line(text):
    """把多行文本压成一行（摘要要在单元格里一行读完）。

    ★ **只折叠引号外的空白**（换行 / 制表符 / 连续空格）——
      引号里的内容一个字都不动：字面量里的空格与换行有语义，
      压掉就等于改了 SQL（复制去执行会得到另一种结果）。
    ★ MySQL 的两种转义都认：反斜杠 ``\\'`` 与双写 ``''``。
    """
    out = []
    quote = None
    space = False
    s = text or ""
    i = 0
    while i < len(s):
        ch = s[i]
        if quote:
            out.append(ch)
            if ch == "\\" and i + 1 < len(s):
                out.append(s[i + 1])
                i += 2
                continue
            if ch == quote:
                if i + 1 < len(s) and s[i + 1] == quote:  # '' / "" 转义
                    out.append(s[i + 1])
                    i += 2
                    continue
                quote = None
            i += 1
            continue
        if ch in ("'", '"', "`"):
            quote = ch
            out.append(ch)
            space = False
            i += 1
            continue
        if ch.isspace():
            if not space:
                out.append(" ")
                space = True
            i += 1
            continue
        space = False
        out.append(ch)
        i += 1
    return "".join(out).strip()


def _statements_of(suggestions):
    """收集各条建议里带的**可执行语句**（索引 DDL 优先，其次改写 SQL）。

    ★ 不能只看最靠前那条建议：索引顾问的建议是 P1/inferred，
      排在 measured 的 P0 后面，但它带的「索引建议（DDL）」才是能直接执行的那条。
    ★ 一条建议最多取一条语句（DDL 与改写 SQL 同时存在时取 DDL）。
    """
    out = []
    for sug in suggestions or []:
        ddl = (sug.get("ddl_sql") or "").strip()
        if ddl:
            out.append(("索引DDL", ddl))
            continue
        rewrite = (sug.get("rewrite_sql") or "").strip()
        if rewrite:
            out.append(("改写SQL", rewrite))
    return out


def _summary_of(suggestions, error_message=""):
    """建议摘要：等级 + 标题 + 可执行语句（索引 DDL / 改写 SQL）+ 说明（截断）。

    ★ 语句必须**完整**出现在摘要里 —— 整改单是要直接交给开发去执行的，
      只写"该建索引"而不给出语句，等于还得回平台再查一遍。
    ★ 顺序固定「等级+标题 ｜ 语句 ｜ 说明」；预算不够时**先截说明**，
      语句只在自己超长时才截（带截断标记，完整内容在「建议明细」sheet 里）。
    ★ 一条建议都没有（通常是分析失败的条目）时，用失败原因兜底 ——
      否则导出的整改单里会出现一行"什么都没有"的空条目。
    """
    if not suggestions:
        if error_message:
            return truncate("【分析失败】%s" % error_message, MAX_CELL_SUMMARY)
        return ""
    top = suggestions[0]
    parts = ["【%s】%s" % (top.get("severity") or "-", top.get("title") or "")]
    for label, stmt in _statements_of(suggestions)[:MAX_SUMMARY_STATEMENTS]:
        parts.append(
            "%s：%s"
            % (
                label,
                truncate(_one_line(stmt), MAX_SUMMARY_STATEMENT, TRUNCATE_SQL_MARK),
            )
        )
    text = " ｜ ".join(parts)
    detail = (top.get("detail") or "").strip()
    if detail:
        budget = max(
            MAX_CELL_SUMMARY - len(text) - len(" ｜ 说明："), MIN_SUMMARY_DETAIL
        )
        text = "%s ｜ 说明：%s" % (text, truncate(detail, budget))
    return text


def build_rows(items, mask_literal=False):
    """把分析条目组装成导出用的行数据。

    :param items: list of dict（键见下）
    :param mask_literal: 是否对 SQL 字面量脱敏
    :return: list of dict
    """
    rows = []
    for no, item in enumerate(items or [], 1):
        item = item or {}
        sample = item.get("sql_sample") or ""
        if mask_literal:
            sample = mask_sql_literals(sample)

        # 建议顺序必须与报告正文一致（否则报告与导出物对不上）
        suggestions = sorted(
            list(item.get("suggestions") or []), key=reporter.sort_key
        )
        detail_rows = []
        for sno, sug in enumerate(suggestions, 1):
            detail_rows.append(
                {
                    "no": sno,
                    "sql_no": no,
                    "rule_code": sug.get("rule_code") or "",
                    "source": sug.get("source") or "",
                    "source_label": reporter.SOURCE_LABEL.get(
                        sug.get("source") or "", sug.get("source") or ""
                    ),
                    "severity": sug.get("severity") or "",
                    "title": sug.get("title") or "",
                    "detail": sug.get("detail") or "",
                    "rewrite_sql": sug.get("rewrite_sql") or "",
                    "ddl_sql": sug.get("ddl_sql") or "",
                }
            )

        row = {
            "no": no,
            "checksum": item.get("checksum") or "",
            "instance_name": item.get("instance_name") or "",
            "db_name": item.get("db_name") or "",
            "level": item.get("level") or "",
            "status": item.get("status") or "",
            "analysis_scope": item.get("analysis_scope") or "",
            "engine_used": item.get("engine_used") or "",
            "duration_ms": item.get("duration_ms") or 0,
            "sql_fingerprint": item.get("sql_fingerprint") or "",
            "sql_sample": sample,
            "error_message": item.get("error_message") or "",
            "suggestions": detail_rows,
            "suggestion_count": len(detail_rows),
            "report_md": item.get("report_md") or "",
        }
        row.update(_metric_row(item.get("metrics")))
        row["summary"] = _summary_of(detail_rows, row["error_message"])
        rows.append(row)
    return rows


def build_meta(batch_info, mask_literal=False, generated_at=""):
    """批次元信息（写进「说明」sheet / md / html 的说明段）"""
    batch_info = batch_info or {}
    return {
        "batch_id": batch_info.get("batch_id") or 0,
        "instance_name": batch_info.get("instance_name") or "",
        "db_name": batch_info.get("db_name") or "",
        "start_time": batch_info.get("start_time") or "",
        "end_time": batch_info.get("end_time") or "",
        "engine_level": batch_info.get("engine_level") or "",
        "trigger_type": batch_info.get("trigger_type") or "",
        "created_by": batch_info.get("created_by") or "",
        "create_time": batch_info.get("create_time") or "",
        "status": batch_info.get("status") or "",
        "total": batch_info.get("total") or 0,
        "success": batch_info.get("success") or 0,
        "failed": batch_info.get("failed") or 0,
        "masked": bool(mask_literal),
        "generated_at": generated_at or "",
    }


def build_data(batch_info, items, mask_literal=False, generated_at=""):
    """组装完整导出数据（所有渲染函数的唯一输入）"""
    return {
        "meta": build_meta(batch_info, mask_literal, generated_at),
        "rows": build_rows(items, mask_literal),
    }


# ---------------------------------------------------------------- 渲染：xlsx

#: 「整改清单」列（顺序即列序）
FIXED_COLUMNS = [
    ("no", "序号"),
    ("instance_name", "实例"),
    ("db_name", "库"),
    ("level", "等级"),
    ("status", "状态"),
    ("sql_fingerprint", "SQL 指纹"),
    ("sql_sample", "SQL"),
    ("exec_count", "执行次数"),
    ("avg_query_time", "平均耗时(s)"),
    ("p95_query_time", "P95(s)"),
    ("avg_rows_examined", "平均扫描行数"),
    ("avg_rows_sent", "平均返回行数"),
    ("scan_ratio", "扫描放大比"),
    ("summary", "建议摘要"),
    ("suggestion_count", "建议条数"),
]

#: 「建议明细」列
SUGGESTION_COLUMNS = [
    ("no", "序号"),
    ("sql_no", "SQL序号"),
    ("rule_code", "规则码"),
    ("source_label", "来源"),
    ("severity", "等级"),
    ("title", "标题"),
    ("detail", "说明"),
    ("rewrite_sql", "改写建议SQL"),
    ("ddl_sql", "索引DDL"),
]


def render_xlsx(data):
    """渲染 xlsx（3 个 sheet）。

    :return: bytes
    """
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font
    from openpyxl.utils import get_column_letter

    meta = data.get("meta") or {}
    rows = data.get("rows") or []

    wb = Workbook()

    # ---- sheet 1：整改清单
    ws = wb.active
    ws.title = "整改清单"
    ws.append([label for _, label in FIXED_COLUMNS])
    for cell in ws[1]:
        cell.font = Font(bold=True)
        cell.alignment = Alignment(horizontal="center", vertical="center")
    for row in rows:
        values = []
        for key, _label in FIXED_COLUMNS:
            value = row.get(key)
            if key == "sql_sample":
                value = truncate(value, MAX_CELL_SQL, TRUNCATE_SQL_MARK)
            # ★ summary 不在这里二次截断 —— 长度预算统一在 ``_summary_of`` 里做
            #   （渲染器二次格式化会让四种格式口径分叉，且会把语句截掉）
            values.append(value)
        ws.append(values)
    ws.freeze_panes = "A2"
    widths = [6, 14, 14, 8, 10, 50, 80, 10, 12, 10, 14, 14, 12, 60, 10]
    for idx, width in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(idx)].width = width

    # ---- sheet 2：建议明细
    ws2 = wb.create_sheet("建议明细")
    ws2.append([label for _, label in SUGGESTION_COLUMNS])
    for cell in ws2[1]:
        cell.font = Font(bold=True)
        cell.alignment = Alignment(horizontal="center", vertical="center")
    for row in rows:
        for sug in row.get("suggestions") or []:
            ws2.append([sug.get(key) for key, _label in SUGGESTION_COLUMNS])
    ws2.freeze_panes = "A2"
    for idx, width in enumerate([6, 10, 22, 20, 8, 40, 70, 60, 60], 1):
        ws2.column_dimensions[get_column_letter(idx)].width = width

    # ---- sheet 3：说明
    ws3 = wb.create_sheet("说明")
    notice = MASKED_NOTICE if meta.get("masked") else UNMASKED_NOTICE
    ws3.append(["项", "值"])
    for cell in ws3[1]:
        cell.font = Font(bold=True)
        cell.alignment = Alignment(horizontal="center", vertical="center")
    explain = [
        ("导出物", "慢查分析整改单"),
        ("批次号", meta.get("batch_id")),
        ("实例", meta.get("instance_name")),
        ("库", meta.get("db_name") or "(全部)"),
        ("慢日志时间窗", _time_window(meta)),
        ("引擎档位", meta.get("engine_level")),
        ("触发方式", meta.get("trigger_type")),
        ("触发人", meta.get("created_by")),
        ("批次创建时间", meta.get("create_time")),
        ("批次状态", meta.get("status")),
        ("条目数", "%s（成功 %s / 失败 %s）" % (meta.get("total"), meta.get("success"), meta.get("failed"))),
        ("导出生成时间", meta.get("generated_at")),
        ("脱敏状态", "已脱敏（SQL 字面量 → ?）" if meta.get("masked") else "未脱敏"),
        ("⚠ 脱敏声明", notice),
        ("", ""),
        ("统计口径", "以下为各列的计算方式"),
    ]
    for label, value in explain:
        ws3.append([label, value])
    for label, note in enumerate(STAT_NOTES, 1):
        ws3.append(["口径 %d" % label, note])
    ws3.append(["", ""])
    ws3.append(["注意", "本文件只是**建议**，平台未执行任何 DDL；执行前请评估写放大、磁盘余量与索引选择性。"])
    ws3.column_dimensions["A"].width = 18
    ws3.column_dimensions["B"].width = 90

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ---------------------------------------------------------------- 渲染：csv


def render_csv(data):
    """渲染 csv（单表，同「整改清单」的列，**含完整 SQL**）。

    ★ 用 ``utf-8-sig``（带 BOM）—— Excel 打开中文 CSV 不会乱码。
    """
    meta = data.get("meta") or {}
    rows = data.get("rows") or []
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([label for _, label in FIXED_COLUMNS])
    for row in rows:
        writer.writerow([row.get(key) for key, _label in FIXED_COLUMNS])
    # 尾部声明行（CSV 是单表，声明放在最后）
    notice = MASKED_NOTICE if meta.get("masked") else UNMASKED_NOTICE
    writer.writerow([])
    writer.writerow(["批次号", meta.get("batch_id")])
    writer.writerow(["实例", meta.get("instance_name")])
    writer.writerow(["库", meta.get("db_name") or "(全部)"])
    writer.writerow(["慢日志时间窗", _time_window(meta)])
    writer.writerow(["引擎档位", meta.get("engine_level")])
    writer.writerow(["脱敏状态", "已脱敏" if meta.get("masked") else "未脱敏"])
    writer.writerow(["⚠ 脱敏声明", notice])
    return buf.getvalue().encode("utf-8-sig")


# ---------------------------------------------------------------- 渲染：markdown


def render_markdown(data):
    """渲染 markdown 整改单（一条 SQL 一节）。"""
    meta = data.get("meta") or {}
    rows = data.get("rows") or []
    notice = MASKED_NOTICE if meta.get("masked") else UNMASKED_NOTICE

    lines = ["# 慢 SQL 整改单", ""]
    lines.append("> **%s**" % notice)
    lines.append("")
    lines.append("| 项 | 值 |")
    lines.append("|---|---|")
    lines.append("| 批次号 | %s |" % meta.get("batch_id"))
    lines.append("| 实例 | %s |" % meta.get("instance_name"))
    lines.append("| 库 | %s |" % (meta.get("db_name") or "(全部)"))
    lines.append(
        "| 慢日志时间窗 | %s |" % _time_window(meta)
    )
    lines.append("| 引擎档位 | %s |" % meta.get("engine_level"))
    lines.append("| 触发人 | %s |" % meta.get("created_by"))
    lines.append(
        "| 条目数 | %s（成功 %s / 失败 %s） |"
        % (meta.get("total"), meta.get("success"), meta.get("failed"))
    )
    lines.append("| 导出时间 | %s |" % meta.get("generated_at"))
    lines.append("")

    if not rows:
        lines.append("（本批次没有可导出的条目）")
        return "\n".join(lines)

    for row in rows:
        lines.append("---")
        lines.append("")
        lines.append("## %s" % _row_title(row))
        lines.append("")
        lines.append(
            "- **实例 / 库**：%s / %s" % (row.get("instance_name"), row.get("db_name") or "-")
        )
        lines.append(
            "- **指标**：执行 %s 次 · 平均 %ss · P95 %ss · 平均扫描 %s 行 · "
            "平均返回 %s 行 · 扫描放大比 %s"
            % (
                row.get("exec_count"),
                # ★ 这里**不能**再写死 %.3f（2026-12-24 prod 真跑时发现）：
                #   耗时精度已由 _round_time 统一算好（亚毫秒保留 6 位），
                #   md 再压成 3 位 ⇒ 同一个数在 xlsx/csv/html 与 md 里精度不同。
                row.get("avg_query_time"),
                row.get("p95_query_time"),
                row.get("avg_rows_examined"),
                row.get("avg_rows_sent"),
                row.get("scan_ratio"),
            )
        )
        lines.append("- **分析范围**：%s（引擎 %s）" % (row.get("analysis_scope"), row.get("engine_used")))
        lines.append("")
        lines.append("### 原始 SQL")
        lines.append("")
        lines.append("```sql")
        lines.append(row.get("sql_sample") or "")
        lines.append("```")
        lines.append("")

        suggestions = row.get("suggestions") or []
        if not suggestions:
            lines.append("### 建议")
            lines.append("")
            lines.append("（本条没有给出建议）")
            lines.append("")
            continue

        lines.append("### 建议（%d 条）" % len(suggestions))
        lines.append("")
        for sug in suggestions:
            lines.append(
                "#### [%s] %s" % (sug.get("severity") or "-", sug.get("title") or "")
            )
            lines.append("")
            lines.append(
                "- **来源**：%s　**规则码**：`%s`"
                % (sug.get("source_label") or sug.get("source"), sug.get("rule_code"))
            )
            lines.append("")
            if sug.get("detail"):
                lines.append(sug["detail"])
                lines.append("")
            if sug.get("rewrite_sql"):
                lines.append("**改写建议**：")
                lines.append("")
                lines.append("```sql")
                lines.append(sug["rewrite_sql"])
                lines.append("```")
                lines.append("")
            if sug.get("ddl_sql"):
                lines.append("**索引建议（DDL，平台未执行）**：")
                lines.append("")
                lines.append("```sql")
                lines.append(sug["ddl_sql"])
                lines.append("```")
                lines.append("")
        lines.append("")

    lines.append("---")
    lines.append("")
    lines.append("## 统计口径")
    lines.append("")
    for note in STAT_NOTES:
        lines.append("- %s" % note)
    lines.append("")
    lines.append(
        "> 本文件只是**建议**，平台未执行任何 DDL；执行前请评估写放大、磁盘余量与索引选择性。"
    )
    return "\n".join(lines)


# ---------------------------------------------------------------- 渲染：html

_HTML_CSS = """
body{font-family:-apple-system,"Segoe UI","Microsoft YaHei",sans-serif;margin:24px;color:#222;line-height:1.6}
h1{border-bottom:2px solid #d9534f;padding-bottom:8px}
h2{margin-top:32px;border-bottom:1px solid #ddd;padding-bottom:4px}
.notice{background:#fff3cd;border:1px solid #ffc107;padding:10px 14px;border-radius:4px;font-weight:600}
table{border-collapse:collapse;width:100%;margin:12px 0;font-size:13px}
th,td{border:1px solid #ddd;padding:6px 8px;text-align:left;vertical-align:top}
th{background:#f5f5f5}
pre{background:#f7f7f7;border:1px solid #e3e3e3;padding:10px;border-radius:4px;overflow-x:auto;font-size:12px;white-space:pre-wrap;word-break:break-word}
.meta{color:#666;font-size:13px}
.tag{display:inline-block;padding:1px 6px;border-radius:3px;background:#eee;font-size:12px}
@media print{body{margin:8px}.noprint{display:none}h2{page-break-after:avoid}pre{page-break-inside:avoid}}
""".strip()


def render_html(data):
    """渲染 html（汇总表 + 每条 SQL 一节 + 可折叠的原始报告）。"""
    meta = data.get("meta") or {}
    rows = data.get("rows") or []
    notice = MASKED_NOTICE if meta.get("masked") else UNMASKED_NOTICE

    parts = [
        "<!DOCTYPE html>",
        '<html lang="zh-CN"><head><meta charset="utf-8">',
        "<title>慢 SQL 整改单 · 批次 %s</title>" % _escape_html(meta.get("batch_id")),
        "<style>%s</style></head><body>" % _HTML_CSS,
        "<h1>慢 SQL 整改单</h1>",
        '<div class="notice">%s</div>' % _escape_html(notice),
        '<p class="meta">批次 <b>#%s</b> · 实例 <b>%s</b> · 库 <b>%s</b> · 时间窗 %s · '
        "引擎 %s · 条目 %s（成功 %s / 失败 %s） · 导出时间 %s</p>"
        % (
            _escape_html(meta.get("batch_id")),
            _escape_html(meta.get("instance_name")),
            _escape_html(meta.get("db_name") or "(全部)"),
            _escape_html(_time_window(meta)),
            _escape_html(meta.get("engine_level")),
            _escape_html(meta.get("total")),
            _escape_html(meta.get("success")),
            _escape_html(meta.get("failed")),
            _escape_html(meta.get("generated_at")),
        ),
        "<h2>汇总</h2>",
        "<table><tr><th>序号</th><th>等级</th><th>SQL 指纹</th><th>执行次数</th>"
        "<th>平均耗时(s)</th><th>平均扫描行数</th><th>扫描放大比</th><th>建议条数</th></tr>",
    ]
    for row in rows:
        parts.append(
            "<tr><td>%s</td><td>%s</td><td><code>%s</code></td><td>%s</td><td>%s</td>"
            "<td>%s</td><td>%s</td><td>%s</td></tr>"
            % (
                row.get("no"),
                _escape_html(row.get("level")),
                _escape_html((row.get("sql_fingerprint") or "")[:120]),
                row.get("exec_count"),
                row.get("avg_query_time"),
                row.get("avg_rows_examined"),
                row.get("scan_ratio"),
                row.get("suggestion_count"),
            )
        )
    parts.append("</table>")

    for row in rows:
        parts.append("<h2>%s</h2>" % _escape_html(_row_title(row)))
        parts.append(
            '<p class="meta">实例 %s / 库 %s · 执行 %s 次 · 平均 %.3fs · P95 %.3fs · '
            "平均扫描 %s 行 · 平均返回 %s 行 · 扫描放大比 %s · 范围 %s（引擎 %s）</p>"
            % (
                _escape_html(row.get("instance_name")),
                _escape_html(row.get("db_name") or "-"),
                row.get("exec_count"),
                row.get("avg_query_time"),
                row.get("p95_query_time"),
                row.get("avg_rows_examined"),
                row.get("avg_rows_sent"),
                row.get("scan_ratio"),
                _escape_html(row.get("analysis_scope")),
                _escape_html(row.get("engine_used")),
            )
        )
        parts.append("<h3>原始 SQL</h3>")
        parts.append("<pre>%s</pre>" % _escape_html(row.get("sql_sample") or ""))

        suggestions = row.get("suggestions") or []
        parts.append("<h3>建议（%d 条）</h3>" % len(suggestions))
        if not suggestions:
            parts.append("<p>（本条没有给出建议）</p>")
        for sug in suggestions:
            parts.append(
                "<h4>[%s] %s <span class=\"tag\">%s</span> <code>%s</code></h4>"
                % (
                    _escape_html(sug.get("severity") or "-"),
                    _escape_html(sug.get("title") or ""),
                    _escape_html(sug.get("source_label") or sug.get("source")),
                    _escape_html(sug.get("rule_code") or ""),
                )
            )
            if sug.get("detail"):
                parts.append("<p>%s</p>" % _escape_html(sug["detail"]))
            if sug.get("rewrite_sql"):
                parts.append("<h4>改写建议</h4>")
                parts.append("<pre>%s</pre>" % _escape_html(sug["rewrite_sql"]))
            if sug.get("ddl_sql"):
                parts.append("<h4>索引建议（DDL，平台未执行）</h4>")
                parts.append("<pre>%s</pre>" % _escape_html(sug["ddl_sql"]))

        if row.get("report_md"):
            parts.append(
                "<details><summary>原始分析报告（Markdown）</summary><pre>%s</pre></details>"
                % _escape_html(row["report_md"])
            )

    parts.append("<h2>统计口径</h2><ul>")
    for note in STAT_NOTES:
        parts.append("<li>%s</li>" % _escape_html(note))
    parts.append("</ul>")
    parts.append(
        '<p class="notice">本文件只是<strong>建议</strong>，平台未执行任何 DDL；'
        "执行前请评估写放大、磁盘余量与索引选择性。</p>"
    )
    parts.append("</body></html>")
    return "\n".join(parts).encode("utf-8")


# ---------------------------------------------------------------- 对外主入口


def build_filename(instance_name, batch_id, fmt, masked, when):
    """生成导出文件名（ASCII，避免中文文件名在 GBK 终端的编码问题）。

    未脱敏时带 ``_unmasked`` 后缀 —— 收到文件的人一眼可辨（设计稿 §7.3）。
    """
    safe_instance = re.sub(r"[^0-9A-Za-z_]", "_", instance_name or "unknown")[:40]
    stamp = when.strftime("%Y%m%d%H%M%S")
    suffix = "" if masked else "_unmasked"
    return "slowquery_analysis_%s_%s_%s%s.%s" % (
        safe_instance,
        batch_id,
        stamp,
        suffix,
        FORMAT_EXT.get(fmt, "txt"),
    )


def render(data, fmt):
    """按格式渲染。

    :return: ``(content_bytes, content_type)``
    """
    fmt = normalize_format(fmt)
    if fmt == "xlsx":
        return render_xlsx(data), FORMAT_CONTENT_TYPE["xlsx"]
    if fmt == "csv":
        return render_csv(data), FORMAT_CONTENT_TYPE["csv"]
    if fmt == "md":
        return render_markdown(data).encode("utf-8"), FORMAT_CONTENT_TYPE["md"]
    if fmt == "html":
        return render_html(data), FORMAT_CONTENT_TYPE["html"]
    raise ValueError("不支持的导出格式：%s" % fmt)
